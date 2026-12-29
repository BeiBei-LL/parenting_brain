from langchain_core.messages import HumanMessage
from langchain_core.output_parsers import StrOutputParser

from common.constants.query_constants import (
    RERANK_FALLBACK_TOPK,
    RERANK_GAP_ABS,
    RERANK_GAP_RATIO,
    RERANK_MAX_INPUT_TOKENS,
    RERANK_MAX_TOPK,
    RERANK_MIN_SUMMARY_CHARS,
    RERANK_MIN_TOPK,
    RERANK_SUMMARY_CHAR_RATIO,
)
from common.logging.logger import logger, node_log, step_log
from processor.query_processor.state import QueryGraphState
from utils.lm.lm_utils import get_llm_client
from utils.lm.reranker_utils import compute_token_number, get_reranker_model
from utils.load_prompt import load_prompt
from utils.task_utils import add_done_task, add_running_task


@step_log("rerank.validate_and_get_data")
def validate_and_get_data(state):
    rewritten_query = state.get("rewritten_query")
    if not rewritten_query:
        raise ValueError("rewritten_query 为空，无法重排")
    rrf_chunks = state.get("rrf_chunks") or []
    web_docs = state.get("web_search_docs") or []
    return rrf_chunks, web_docs, rewritten_query


@step_log("rerank.merge_items")
def merge_items(rrf_chunks, web_docs):
    merged_list = []
    for chunk in rrf_chunks:
        item = dict(chunk)
        item["text"] = chunk.get("content") or ""
        item["type"] = "milvus"
        item["url"] = chunk.get("source_url") or ""
        item["title"] = (
            chunk.get("title") or chunk.get("article_title") or ""
        )
        merged_list.append(item)

    for doc in web_docs:
        item = dict(doc)
        snippet = doc.get("snippet") or ""
        item.update(
            {
                "title": doc.get("title") or "",
                "text": snippet,
                "content": snippet,
                "type": "web",
                "url": doc.get("url") or "",
                "score": 0.0,
                "__rrf_score__": 0.0,
                "source_url": doc.get("url") or "",
            }
        )
        merged_list.append(item)
    return merged_list


@step_log("rerank.create_question_answer_pair")
def create_question_answer_pair(merged_list, rewritten_query):
    pairs = []
    question_token_len = compute_token_number(rewritten_query)
    available_tokens = RERANK_MAX_INPUT_TOKENS - 4 - question_token_len

    for item in merged_list:
        answer = item.get("text") or ""
        answer_token_len = compute_token_number(answer)
        if answer_token_len > available_tokens:
            char_length = max(
                int(available_tokens / RERANK_SUMMARY_CHAR_RATIO),
                RERANK_MIN_SUMMARY_CHARS,
            )
            try:
                llm = get_llm_client()
                prompt_text = load_prompt(
                    "rerank_text_refine",
                    question=rewritten_query,
                    answer=answer,
                    limit=char_length,
                )
                chain = llm | StrOutputParser()
                refined = chain.invoke([HumanMessage(content=prompt_text)])
                refined_text = str(refined or "").strip()
                answer = refined_text or answer[:char_length]
            except Exception as exc:
                logger.opt(exception=True).warning(
                    f"重排文本精简失败，使用截断兜底：{exc}"
                )
                answer = answer[:char_length]
            item["text"] = answer
        pairs.append([rewritten_query, answer])
    return pairs


@step_log("rerank.score_and_sort")
def score_and_sort(merged_list, pairs):
    reranker = get_reranker_model()
    scores = reranker.compute_score(pairs, normalize=True)
    if not hasattr(scores, "__len__"):
        scores = [scores]
    score_list = list(scores)
    if len(score_list) != len(merged_list):
        raise ValueError(
            f"重排分数数量 {len(score_list)} 与候选数量 {len(merged_list)} 不一致"
        )

    for score, item in zip(score_list, merged_list):
        score_value = float(score)
        item["score"] = score_value
        item["__rerank_score__"] = score_value
    merged_list.sort(key=lambda item: item.get("__rerank_score__", 0.0), reverse=True)


@step_log("rerank.dynamic_topk")
def dynamic_topk(items):
    if not items:
        return []
    max_topk = min(RERANK_MAX_TOPK, len(items))
    topk = max_topk
    if max_topk > RERANK_MIN_TOPK:
        for index in range(RERANK_MIN_TOPK - 1, max_topk - 1):
            current = items[index].get("__rerank_score__", 0.0)
            nxt = items[index + 1].get("__rerank_score__", 0.0)
            gap = current - nxt
            ratio = gap / current if current > 0 else 0.0
            if gap > RERANK_GAP_ABS or ratio > RERANK_GAP_RATIO:
                topk = index + 1
                break
    return items[:topk]


@node_log("node_rerank")
def node_rerank(state: QueryGraphState) -> QueryGraphState:
    # TODO 1. 登记运行中任务
    session_id = state.get("session_id", "")
    is_stream = bool(state.get("is_stream"))
    add_running_task(session_id, "node_rerank", is_stream)

    # TODO 2. 校验重写问题与候选结果
    rrf_chunks, web_docs, rewritten_query = validate_and_get_data(state)

    # TODO 3. 无可重排内容时直接返回空列表
    if not rrf_chunks and not web_docs:
        logger.warning("无可重排内容，reranked_docs 输出空列表")
        state["reranked_docs"] = []
        add_done_task(session_id, "node_rerank", is_stream)
        return state

    # TODO 4. 合并候选并对齐字段
    merged_list = merge_items(rrf_chunks, web_docs)

    # TODO 5. 精简超长文本、打分并执行断崖动态 TopK（失败降级）
    try:
        pairs = create_question_answer_pair(merged_list, rewritten_query)
        score_and_sort(merged_list, pairs)
        reranked_docs = dynamic_topk(merged_list)
        degraded = False
    except Exception as exc:
        logger.opt(exception=True).error(
            f"[{session_id}] 重排失败，降级保留前 {RERANK_FALLBACK_TOPK} 条：{exc}"
        )
        reranked_docs = merged_list[:RERANK_FALLBACK_TOPK]
        for item in reranked_docs:
            item["__rerank_score__"] = 0.0
        degraded = True

    # TODO 6. 写回 state
    state["reranked_docs"] = reranked_docs

    # TODO 7. 登记完成并返回
    add_done_task(session_id, "node_rerank", is_stream)
    logger.info(
        f"[{session_id}] 重排完成，输出 {len(reranked_docs)} 条，降级={degraded}"
    )
    return state
