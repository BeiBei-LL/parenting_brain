from common.constants.query_constants import (
    RRF_K,
    RRF_LIMIT,
    RRF_WEIGHTS_WITH_WEB,
)
from common.logging.logger import logger, node_log, step_log
from processor.query_processor.state import QueryGraphState
from utils.task_utils import add_done_task, add_running_task


@step_log("rrf.validate_and_get_data")
def validate_and_get_data(state):
    embedding_chunks = state.get("embedding_chunks") or []
    hyde_chunks = state.get("hyde_embedding_chunks") or []
    web_docs = state.get("web_search_docs") or []
    return embedding_chunks, hyde_chunks, web_docs


@step_log("rrf.use_rrf_rank")
def use_rrf_rank(data_list, k=RRF_K, limit=RRF_LIMIT):
    score_dict: dict[str, float] = {}
    chunk_dict: dict[str, dict] = {}
    sources_map: dict[str, list[str]] = {}

    for weight, chunks in data_list:
        for rank, chunk in enumerate(chunks, start=1):
            chunk_id = chunk.get("chunk_id")
            if not chunk_id:
                logger.warning("RRF 跳过缺少 chunk_id 的结果")
                continue
            score_dict[chunk_id] = score_dict.get(chunk_id, 0.0) + weight * (
                1.0 / (k + rank)
            )
            if chunk_id not in chunk_dict:
                chunk_dict[chunk_id] = chunk
            source = chunk.get("retrieval_source") or chunk.get("type") or ""
            if source:
                sources_map.setdefault(chunk_id, [])
                if source not in sources_map[chunk_id]:
                    sources_map[chunk_id].append(source)

    rrf_chunks = []
    for chunk_id, chunk in chunk_dict.items():
        item = dict(chunk)
        item["score"] = score_dict[chunk_id]
        item["__rrf_score__"] = score_dict[chunk_id]
        item["retrieval_sources"] = sources_map.get(chunk_id, [])
        rrf_chunks.append(item)

    rrf_chunks.sort(key=lambda item: item["__rrf_score__"], reverse=True)
    return rrf_chunks[:limit]


@node_log("node_rrf")
def node_rrf(state: QueryGraphState) -> QueryGraphState:
    # TODO 1. 登记运行中任务
    session_id = state.get("session_id", "")
    is_stream = bool(state.get("is_stream"))
    add_running_task(session_id, "node_rrf", is_stream)

    # TODO 2. 校验三路检索结果
    embedding_chunks, hyde_chunks, web_docs = validate_and_get_data(state)

    # TODO 3. 三路全空时返回空列表，不抛异常
    if not (embedding_chunks or hyde_chunks or web_docs):
        logger.warning("三路检索结果均为空，RRF 输出空列表")
        state["rrf_chunks"] = []
        add_done_task(session_id, "node_rrf", is_stream)
        return state

    # TODO 4. 组装权重并执行加权 RRF
    if web_docs:
        w_emb, w_hyde, w_web = RRF_WEIGHTS_WITH_WEB
        data_list = [
            (weight, chunks)
            for weight, chunks in (
                (w_emb, embedding_chunks),
                (w_hyde, hyde_chunks),
                (w_web, web_docs),
            )
            if chunks
        ]
    else:
        available = [chunks for chunks in (embedding_chunks, hyde_chunks) if chunks]
        weight = 1.0 / len(available)
        data_list = [(weight, chunks) for chunks in available]

    rrf_chunks = use_rrf_rank(data_list)

    # TODO 5. 写回 state
    state["rrf_chunks"] = rrf_chunks

    # TODO 6. 登记已完成任务
    add_done_task(session_id, "node_rrf", is_stream)
    logger.info(f"[{session_id}] RRF 融合完成，输出 {len(rrf_chunks)} 条")

    # TODO 7. 返回 state
    return state
