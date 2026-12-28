import json
import re

from langchain_core.messages import HumanMessage
from langchain_core.output_parsers import StrOutputParser

from common.constants.enums import (
    normalize_age_group,
    normalize_content_type,
    normalize_problem_type,
)
from common.logging.logger import logger, node_log, step_log
from processor.import_processor.state import ImportGraphState
from utils.lm.lm_utils import get_llm_client
from utils.load_prompt import load_prompt
from utils.task_utils import add_done_task, add_running_task

METADATA_CONTEXT_K = 5
METADATA_CONTEXT_MAX_CHARS = 3000


@step_log("metadata_extract.step_1_validate_and_get_data")
def step_1_validate_and_get_data(state):
    chunks = state.get("chunks")
    if not chunks:
        raise ValueError("chunks 为空，无法抽取元数据")

    file_title = str(state.get("file_title") or "").strip()
    if not file_title:
        file_title = str((state.get("doc_metadata") or {}).get("file_title") or "").strip()
    if not file_title:
        raise ValueError("file_title 为空，无法抽取元数据")
    return chunks, file_title


@step_log("metadata_extract.build_context")
def build_context(chunks) -> str:
    context = ""
    for chunk in chunks[:METADATA_CONTEXT_K]:
        title = chunk.get("parent_title") or chunk.get("title") or ""
        content = chunk.get("content") or ""
        context += f"标题:{title}\n内容:{content}\n"
        if len(context) >= METADATA_CONTEXT_MAX_CHARS:
            break
    return context[:METADATA_CONTEXT_MAX_CHARS]


@step_log("metadata_extract.parse_metadata_json")
def parse_metadata_json(raw):
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end < start:
        return None
    try:
        parsed = json.loads(text[start:end + 1])
    except Exception:
        return None
    return parsed if isinstance(parsed, dict) else None


@step_log("metadata_extract.call_llm_extract_metadata")
def call_llm_extract_metadata(context: str, file_title: str):
    prompt_text = load_prompt(
        "metadata_extract", file_title=file_title, context=context
    )
    try:
        llm = get_llm_client()
        chain = llm | StrOutputParser()
        raw = chain.invoke([HumanMessage(content=prompt_text)])
        parsed = parse_metadata_json(raw)
        if parsed is not None:
            return parsed

        retry_prompt = (
            prompt_text
            + "\n注意：只输出 JSON 对象，不要输出 Markdown 代码块或解释文字。"
        )
        raw = chain.invoke([HumanMessage(content=retry_prompt)])
        return parse_metadata_json(raw)
    except Exception as exc:
        logger.opt(exception=True).warning(f"元数据抽取 LLM 调用失败，使用兜底：{exc}")
        return None


@step_log("metadata_extract.normalize_metadata")
def normalize_metadata(raw, file_title: str, base_metadata: dict) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    base_metadata = base_metadata if isinstance(base_metadata, dict) else {}

    article_title = (str(raw.get("article_title") or "").strip() or file_title)[:512]
    author = (str(raw.get("author") or "").strip() or "未知")[:256]
    content_type = normalize_content_type(raw.get("content_type"))
    age_group = normalize_age_group(raw.get("age_group"))
    problem_type = normalize_problem_type(raw.get("problem_type"))
    scenario = str(raw.get("scenario") or "").strip()[:2048]

    return {
        "file_title": file_title,
        "article_title": article_title,
        "author": author,
        "content_type": content_type,
        "age_group": age_group,
        "problem_type": problem_type,
        "scenario": scenario,
        "source_file": str(base_metadata.get("source_file") or ""),
        "source_path": str(base_metadata.get("source_path") or ""),
        "source_url": str(base_metadata.get("source_url") or ""),
    }


@step_log("metadata_extract.backfill_metadata_to_chunks")
def backfill_metadata_to_chunks(chunks, metadata: dict) -> None:
    fields = (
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
    for chunk in chunks:
        for field in fields:
            chunk[field] = metadata.get(field, "")


@node_log("node_metadata_extract")
def node_metadata_extract(state: ImportGraphState) -> ImportGraphState:
    # TODO 1. 登记运行中任务
    task_id = state.get("task_id", "")
    add_running_task(task_id, "node_metadata_extract")

    # TODO 2. 校验 chunks 与 file_title
    chunks, file_title = step_1_validate_and_get_data(state)

    # TODO 3. 组装上下文并调用 LLM 抽取 JSON
    context = build_context(chunks)
    raw_metadata = call_llm_extract_metadata(context, file_title)
    if raw_metadata is None:
        logger.warning("元数据抽取未获得有效 JSON，使用兜底元数据")

    # TODO 4. 归一化元数据并保留来源字段
    metadata = normalize_metadata(
        raw_metadata, file_title, state.get("doc_metadata") or {}
    )

    # TODO 5. 将元数据回填到所有 chunks
    backfill_metadata_to_chunks(chunks, metadata)

    # TODO 6. 写回 state
    state["doc_metadata"] = metadata
    state["chunks"] = chunks

    # TODO 7. 登记已完成任务并返回
    add_done_task(task_id, "node_metadata_extract")
    logger.info(
        f"[{task_id}] 元数据抽取完成：content_type={metadata['content_type']}，"
        f"age_group={metadata['age_group']}，problem_type={metadata['problem_type']}"
    )
    return state
