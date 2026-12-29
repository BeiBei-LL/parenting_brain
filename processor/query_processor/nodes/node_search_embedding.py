from common.config.milvus_config import milvus_config
from common.constants.query_constants import (
    CHUNK_OUTPUT_FIELDS,
    HYBRID_WEIGHTS,
    RETRIEVAL_TOP_K,
)
from common.logging.logger import logger, node_log, step_log
from processor.query_processor.state import QueryGraphState
from utils.clients.milvus_utils import (
    build_filter_expr,
    create_hybrid_search_requests,
    get_milvus_client,
    hybrid_search,
)
from utils.lm.embedding_utils import generate_embeddings
from utils.task_utils import add_done_task, add_running_task


@step_log("search_embedding.validate_and_get_data")
def validate_and_get_data(state):
    rewritten_query = state.get("rewritten_query")
    if not rewritten_query:
        raise ValueError("rewritten_query 为空，无法检索")
    filters = state.get("filters") or {}
    return rewritten_query, filters


@step_log("search_embedding.select_chunks_in_milvus")
def select_chunks_in_milvus(rewritten_query, filters):
    embedding = generate_embeddings([rewritten_query])
    dense = embedding["dense"][0]
    sparse = embedding["sparse"][0]
    expr = build_filter_expr(filters)
    reqs = create_hybrid_search_requests(
        dense_vector=dense,
        sparse_vector=sparse,
        expr=expr,
        limit=RETRIEVAL_TOP_K,
    )
    response = hybrid_search(
        client=get_milvus_client(),
        collection_name=milvus_config.chunks_collection,
        reqs=reqs,
        ranker_weights=HYBRID_WEIGHTS,
        norm_score=True,
        limit=RETRIEVAL_TOP_K,
        output_fields=list(CHUNK_OUTPUT_FIELDS),
    )
    if not response or not response[0]:
        logger.warning(f"普通混合检索无结果：expr={expr}")
        return []

    hits = []
    for item in response[0]:
        entity = dict(item.get("entity") or {})
        chunk_id = entity.get("chunk_id") or str(item.get("id", ""))
        if not chunk_id:
            continue
        entity["chunk_id"] = chunk_id
        entity["score"] = float(item.get("distance", 0.0) or 0.0)
        entity["retrieval_source"] = "hybrid"
        if "part" in entity:
            try:
                entity["part"] = int(entity["part"])
            except (TypeError, ValueError):
                entity["part"] = 1
        hits.append(entity)
    logger.info(f"普通混合检索命中 {len(hits)} 条")
    return hits


@node_log("node_search_embedding")
def node_search_embedding(state: QueryGraphState) -> QueryGraphState:
    # TODO 1. 登记运行中任务
    session_id = state.get("session_id", "")
    is_stream = bool(state.get("is_stream"))
    add_running_task(session_id, "node_search_embedding", is_stream)

    # TODO 2. 校验重写问题与过滤条件
    rewritten_query, filters = validate_and_get_data(state)

    # TODO 3. 向量化并进行混合检索
    chunks = select_chunks_in_milvus(rewritten_query, filters)

    # TODO 4. 写回 state
    state["embedding_chunks"] = chunks

    # TODO 5. 记录检索结果
    logger.info(f"[{session_id}] 普通混合检索完成，命中 {len(chunks)} 条")

    # TODO 6. 登记已完成任务
    add_done_task(session_id, "node_search_embedding", is_stream)

    # TODO 7. 返回本路更新（并行分支只返回自己的字段）
    return {"embedding_chunks": chunks}
