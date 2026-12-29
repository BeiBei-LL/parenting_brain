import re

from langchain_core.messages import HumanMessage

from common.constants.query_constants import MAX_SOURCES
from common.logging.logger import logger, node_log, step_log
from processor.query_processor.state import QueryGraphState
from utils.clients.mongo_history_utils import save_chat_message
from utils.lm.lm_utils import get_llm_client
from utils.load_prompt import load_prompt
from utils.sse_utils import SSEEvent, push_to_session
from utils.task_utils import add_done_task, add_running_task

IMAGE_MARKDOWN_PATTERN = re.compile(
    r"!\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)"
)
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".gif", ".svg", ".webp")
SOURCE_FIELDS = (
    "chunk_id",
    "file_title",
    "article_title",
    "author",
    "content_type",
    "age_group",
    "problem_type",
    "scenario",
    "source_file",
    "source_path",
    "source_url",
)


@step_log("answer_output.validate_and_get_data")
def validate_and_get_data(state):
    session_id = state.get("session_id")
    rewritten_query = state.get("rewritten_query")
    if not session_id or not rewritten_query:
        raise ValueError("session_id 或 rewritten_query 为空，无法生成答案")
    reranked_docs = state.get("reranked_docs") or []
    return session_id, rewritten_query, reranked_docs


@step_log("answer_output.format_history_text")
def format_history_text(records):
    if not records:
        return "没有历史对话记录"
    lines = []
    for index, record in enumerate(records, start=1):
        role = record.get("role")
        text = record.get("text") or ""
        if role == "user":
            lines.append(f"编号:{index},用户提问:{text}")
        else:
            lines.append(f"编号:{index},助手回答:{text[:100]}")
    return "\n".join(lines)


@step_log("answer_output.build_context")
def build_context(reranked_docs):
    context = ""
    for doc in reranked_docs:
        source_type = "联网搜索" if doc.get("type") == "web" else "向量数据库"
        score = doc.get("__rerank_score__", doc.get("score", 0.0))
        try:
            score = float(score)
        except (TypeError, ValueError):
            score = 0.0
        context += (
            f"标题:{doc.get('title', '')},来源类型:{source_type},"
            f"置信度:{score:.4f},文章标题:{doc.get('article_title', '')},"
            f"内容类型:{doc.get('content_type', '')},"
            f"年龄段:{doc.get('age_group', '')},"
            f"问题类型:{doc.get('problem_type', '')},"
            f"场景:{doc.get('scenario', '')},内容:{doc.get('text', '')}\n"
        )
    return context


@step_log("answer_output.build_sources")
def build_sources(reranked_docs):
    sources = []
    seen = set()
    for doc in reranked_docs:
        chunk_id = doc.get("chunk_id")
        if not chunk_id or chunk_id in seen:
            continue
        seen.add(chunk_id)
        source = {field: doc.get(field, "") or "" for field in SOURCE_FIELDS}
        source["chunk_id"] = str(chunk_id)
        sources.append(source)
        if len(sources) >= MAX_SOURCES:
            break
    return sources


@step_log("answer_output.extract_image_urls")
def extract_image_urls(reranked_docs):
    image_urls = []
    seen = set()

    def _append(url: str):
        if url and url not in seen:
            seen.add(url)
            image_urls.append(url)

    for doc in reranked_docs:
        text = doc.get("text") or ""
        for url in IMAGE_MARKDOWN_PATTERN.findall(text):
            _append(url)

        url = doc.get("url") or ""
        if url:
            clean_url = url.split("?", 1)[0].split("#", 1)[0].lower()
            if clean_url.endswith(IMAGE_EXTENSIONS):
                _append(url)
    return image_urls


@step_log("answer_output.call_llm_create_answer")
def call_llm_create_answer(prompt_text, is_stream, session_id):
    llm = get_llm_client()
    if not is_stream:
        response = llm.invoke([HumanMessage(content=prompt_text)])
        return str(response.content or "")

    answer_parts = []
    for chunk in llm.stream([HumanMessage(content=prompt_text)]):
        delta = chunk.content or ""
        if not isinstance(delta, str):
            delta = str(delta)
        if delta:
            push_to_session(session_id, SSEEvent.DELTA, {"delta": delta})
            answer_parts.append(delta)
    return "".join(answer_parts)


@step_log("answer_output.save_assistant_message")
def save_assistant_message(state):
    try:
        save_chat_message(
            session_id=state.get("session_id", ""),
            role="assistant",
            text=state.get("answer", ""),
            rewritten_query=state.get("rewritten_query", ""),
            intent=state.get("intent", "parenting_qa"),
            filters=state.get("filters"),
            sources=state.get("sources", []),
            image_urls=state.get("image_urls", []),
        )
    except Exception as exc:
        logger.opt(exception=True).error(
            f"[{state.get('session_id')}] 保存 assistant 历史失败：{exc}"
        )


@node_log("node_answer_output")
def node_answer_output(state: QueryGraphState) -> QueryGraphState:
    # TODO 1. 登记运行中任务
    session_id = state.get("session_id", "")
    is_stream = bool(state.get("is_stream"))
    add_running_task(session_id, "node_answer_output", is_stream)

    # TODO 2. 分支 A：已有固定兜底 answer，直接推送并写历史
    if state.get("answer"):
        if is_stream:
            push_to_session(
                session_id, SSEEvent.DELTA, {"delta": state["answer"]}
            )
        state["sources"] = []
        state["image_urls"] = []
        state.setdefault("prompt", "")
        save_assistant_message(state)
        add_done_task(session_id, "node_answer_output", is_stream)
        logger.info(f"[{session_id}] 固定兜底话术输出完成：intent={state.get('intent')}")
        return state

    # TODO 3. 校验正常生成所需字段
    session_id, rewritten_query, reranked_docs = validate_and_get_data(state)

    # TODO 4. 分支 B1：空检索结果固定兜底，不调用 LLM
    if not reranked_docs:
        state["answer"] = load_prompt("no_result_fallback")
        state["sources"] = []
        state["image_urls"] = []
        state["prompt"] = ""
        if is_stream:
            push_to_session(
                session_id, SSEEvent.DELTA, {"delta": state["answer"]}
            )
        save_assistant_message(state)
        add_done_task(session_id, "node_answer_output", is_stream)
        logger.info(f"[{session_id}] 空检索结果兜底回答完成")
        return state

    # TODO 5. 分支 B2：组装 prompt 并生成答案
    history_text = format_history_text(state.get("history") or [])
    context = build_context(reranked_docs)
    prompt_text = load_prompt(
        "answer_out",
        context=context,
        history=history_text,
        question=rewritten_query,
    )
    state["prompt"] = prompt_text
    answer = call_llm_create_answer(prompt_text, is_stream, session_id)

    # TODO 6. 写回答案、来源与图片
    state["answer"] = answer
    state["sources"] = build_sources(reranked_docs)
    state["image_urls"] = extract_image_urls(reranked_docs)

    # TODO 7. 写 assistant 历史、登记完成并返回
    save_assistant_message(state)
    add_done_task(session_id, "node_answer_output", is_stream)
    logger.info(
        f"[{session_id}] 答案生成完成：answer_len={len(answer)}，"
        f"sources={len(state['sources'])}，images={len(state['image_urls'])}"
    )
    return state
