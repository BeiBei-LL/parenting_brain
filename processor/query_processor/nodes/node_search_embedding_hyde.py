from langchain_core.messages import HumanMessage
from langchain_core.output_parsers import StrOutputParser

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
from utils.lm.lm_utils import get_llm_client
from utils.load_prompt import load_prompt
from utils.task_utils import add_done_task, add_running_task


@step_log("search_hyde.validate_and_get_data")
def validate_and_get_data(state):
    rewritten_query = state.get("rewritten_query")
    if not rewritten_query:
        raise ValueError("rewritten_query 为空，无法进行 HyDE 检索")
    filters = state.get("filters") or {}
    return rewritten_query, filters


@step_log("search_hyde.call_llm_hyde")
def call_llm_hyde(rewritten_query):
    try:
        llm = get_llm_client()
        prompt_text = load_prompt("hyde_prompt", rewritten_query=rewritten_query)
        chain = llm | StrOutputParser()
        hyde_answer = chain.invoke([HumanMessage(content=prompt_text)])
        hyde_answer = str(hyde_answer or "").strip()
        return hyde_answer or None
    except Exception as exc:
        logger.opt(exception=True).error(f"HyDE LLM 生成失败：{exc}")
        return None


@step_log("search_hyde.select_chunks_in_milvus")
def select_chunks_in_milvus(rewritten_query, hyde_answer, filters):
    text_to_embed = f"问题:{rewritten_query}\n假设性回答:{hyde_answer}"
    embedding = generate_embeddings([text_to_embed])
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
        logger.warning(f"HyDE 混合检索无结果：expr={expr}")
        return []

    hits = []
    for item in response[0]:
        entity = dict(item.get("entity") or {})
        chunk_id = entity.get("chunk_id") or str(item.get("id", ""))
        if not chunk_id:
            continue
        entity["chunk_id"] = chunk_id
        entity["score"] = float(item.get("distance", 0.0) or 0.0)
        entity["retrieval_source"] = "hyde"
        if "part" in entity:
            try:
                entity["part"] = int(entity["part"])
            except (TypeError, ValueError):
                entity["part"] = 1
        hits.append(entity)
    logger.info(f"HyDE 混合检索命中 {len(hits)} 条")
    return hits


@node_log("node_search_embedding_hyde")
def node_search_embedding_hyde(state: QueryGraphState) -> QueryGraphState:
    # TODO 1. 登记运行中任务
    session_id = state.get("session_id", "")
    is_stream = bool(state.get("is_stream"))
    add_running_task(session_id, "node_search_embedding_hyde", is_stream)

    # TODO 2. 校验重写问题与过滤条件
    rewritten_query, filters = validate_and_get_data(state)

    # TODO 3. 调用 LLM 生成假设性回答
    hyde_answer = call_llm_hyde(rewritten_query)

    # TODO 4. 生成失败则该路置空，否则进行混合检索
    if hyde_answer is None:
        logger.warning(f"[{session_id}] HyDE 生成失败，该路返回空列表")
        chunks = []
    else:
        chunks = select_chunks_in_milvus(rewritten_query, hyde_answer, filters)

    # TODO 5. 写回 state
    state["hyde_embedding_chunks"] = chunks

    # TODO 6. 登记已完成任务
    add_done_task(session_id, "node_search_embedding_hyde", is_stream)
    logger.info(f"[{session_id}] HyDE 检索完成，命中 {len(chunks)} 条")

    # TODO 7. 返回本路更新（并行分支只返回自己的字段）
    return {"hyde_embedding_chunks": chunks}
