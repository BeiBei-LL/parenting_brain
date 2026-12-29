from pymilvus import AnnSearchRequest, MilvusClient, WeightedRanker

from common.config.milvus_config import milvus_config
from common.constants.content_constants import (
    DOC_CHUNK_OUTPUT_FIELDS,
    DOC_DETAIL_OUTPUT_FIELDS,
    DOC_LIST_OUTPUT_FIELDS,
    DOC_QUERY_LIMIT,
)
from common.constants.enums import (
    AGE_GROUPS,
    CONTENT_TYPES,
    PROBLEM_TYPES,
    expand_filter_value,
)
from common.constants.query_constants import (
    CHUNK_OUTPUT_FIELDS,
    HYBRID_WEIGHTS,
    RETRIEVAL_TOP_K,
)
from common.logging.logger import logger
from utils.escape_milvus_string_utils import escape_milvus_string

_milvus_client = None


def get_milvus_client() -> MilvusClient:
    """获取 Milvus 客户端单例；配置缺失或连接失败时抛出异常。"""
    global _milvus_client
    if _milvus_client is not None:
        return _milvus_client

    milvus_url = milvus_config.milvus_url
    if not milvus_url:
        raise RuntimeError("缺少 MILVUS_URL 配置，无法连接 Milvus")
    try:
        _milvus_client = MilvusClient(uri=milvus_url)
    except Exception as exc:
        logger.opt(exception=True).error(f"Milvus 客户端连接失败：{exc}")
        raise RuntimeError(f"Milvus 客户端连接失败：{exc}") from exc

    logger.info("Milvus 客户端连接成功")
    return _milvus_client


def create_hybrid_search_requests(
    dense_vector,
    sparse_vector,
    dense_params=None,
    sparse_params=None,
    expr=None,
    limit=10,
):
    if dense_params is None:
        dense_params = {"metric_type": "COSINE"}
    if sparse_params is None:
        sparse_params = {"metric_type": "IP"}

    dense_req = AnnSearchRequest(
        data=[dense_vector],
        anns_field="dense_vector",
        param=dense_params,
        expr=expr,
        limit=limit,
    )
    sparse_req = AnnSearchRequest(
        data=[sparse_vector],
        anns_field="sparse_vector",
        param=sparse_params,
        expr=expr,
        limit=limit,
    )
    return [dense_req, sparse_req]


def hybrid_search(
    client,
    collection_name,
    reqs,
    ranker_weights=(0.5, 0.5),
    norm_score=True,
    limit=10,
    output_fields=None,
    search_params=None,
):
    try:
        ranker = WeightedRanker(
            ranker_weights[0], ranker_weights[1], norm_score=norm_score
        )
        if output_fields is None:
            output_fields = list(CHUNK_OUTPUT_FIELDS)

        res = client.hybrid_search(
            collection_name=collection_name,
            reqs=reqs,
            ranker=ranker,
            limit=limit,
            output_fields=output_fields,
            search_params=search_params,
        )
        hit_count = len(res[0]) if res and res[0] else 0
        logger.info(
            f"Milvus混合搜索完成，集合[{collection_name}]共检索到{hit_count}条结果"
        )
        return res
    except Exception as exc:
        logger.opt(exception=True).error(
            f"Milvus混合搜索执行失败，集合[{collection_name}]：{exc}"
        )
        return None


def build_filter_expr(filters) -> str | None:
    if not isinstance(filters, dict):
        return None

    parts = []
    for field, allowed in (
        ("age_group", AGE_GROUPS),
        ("problem_type", PROBLEM_TYPES),
    ):
        value = filters.get(field)
        if not isinstance(value, str):
            continue
        value = value.strip()
        if not value or value not in allowed:
            continue
        values = expand_filter_value(value)
        if len(values) == 1:
            parts.append(f'{field} == "{escape_milvus_string(values[0])}"')
        else:
            joined = ", ".join(
                f'"{escape_milvus_string(item)}"' for item in values
            )
            parts.append(f"{field} in [{joined}]")

    content_type = filters.get("content_type")
    if isinstance(content_type, str):
        content_type = content_type.strip()
        if content_type and content_type in CONTENT_TYPES:
            parts.append(
                f'content_type == "{escape_milvus_string(content_type)}"'
            )

    return " and ".join(parts) if parts else None


def list_doc_metadata() -> list[dict]:
    try:
        client = get_milvus_client()
        rows = client.query(
            collection_name=milvus_config.docs_collection,
            filter='doc_id != ""',
            output_fields=list(DOC_LIST_OUTPUT_FIELDS),
            limit=DOC_QUERY_LIMIT,
        )
        return list(rows or [])
    except Exception as exc:
        logger.opt(exception=True).error(f"查询文档元数据失败：{exc}")
        raise RuntimeError(f"查询文档元数据失败：{exc}") from exc


def get_doc_metadata(doc_id: str) -> dict | None:
    cleaned = str(doc_id or "").strip()
    if not cleaned:
        return None
    try:
        client = get_milvus_client()
        escaped = escape_milvus_string(cleaned)
        rows = client.query(
            collection_name=milvus_config.docs_collection,
            filter=f'doc_id == "{escaped}"',
            output_fields=list(DOC_DETAIL_OUTPUT_FIELDS),
            limit=1,
        )
        return rows[0] if rows else None
    except Exception as exc:
        logger.opt(exception=True).error(f"查询文档元数据失败：doc_id={doc_id}，{exc}")
        raise RuntimeError(f"查询文档元数据失败：{exc}") from exc


def list_doc_chunks(doc_id: str) -> list[dict]:
    cleaned = str(doc_id or "").strip()
    if not cleaned:
        return []
    try:
        client = get_milvus_client()
        escaped = escape_milvus_string(cleaned)
        rows = client.query(
            collection_name=milvus_config.chunks_collection,
            filter=f'file_title == "{escaped}"',
            output_fields=list(DOC_CHUNK_OUTPUT_FIELDS),
            limit=DOC_QUERY_LIMIT,
        )
        return list(rows or [])
    except Exception as exc:
        logger.opt(exception=True).error(f"查询文档切片失败：doc_id={doc_id}，{exc}")
        raise RuntimeError(f"查询文档切片失败：{exc}") from exc


def _parse_search_hits(response, retrieval_source: str) -> list[dict]:
    """解析 Milvus 混合检索响应为 ChunkHit 列表。"""
    if not response or not response[0]:
        return []
    hits = []
    for item in response[0]:
        entity = dict(item.get("entity") or {})
        chunk_id = entity.get("chunk_id") or str(item.get("id", ""))
        if not chunk_id:
            continue
        entity["chunk_id"] = chunk_id
        entity["score"] = float(item.get("distance", 0.0) or 0.0)
        entity["retrieval_source"] = retrieval_source
        if "part" in entity:
            try:
                entity["part"] = int(entity["part"])
            except (TypeError, ValueError):
                entity["part"] = 1
        hits.append(entity)
    return hits


def _search_and_parse(
    dense_vector,
    sparse_vector,
    expr,
    limit: int,
    retrieval_source: str,
) -> list[dict]:
    """执行一次混合检索并解析命中。"""
    reqs = create_hybrid_search_requests(
        dense_vector=dense_vector,
        sparse_vector=sparse_vector,
        expr=expr,
        limit=limit,
    )
    response = hybrid_search(
        client=get_milvus_client(),
        collection_name=milvus_config.chunks_collection,
        reqs=reqs,
        ranker_weights=HYBRID_WEIGHTS,
        norm_score=True,
        limit=limit,
        output_fields=list(CHUNK_OUTPUT_FIELDS),
    )
    return _parse_search_hits(response, retrieval_source)


def hybrid_search_with_filter_fallback(
    dense_vector,
    sparse_vector,
    filters,
    retrieval_source: str,
    limit: int = RETRIEVAL_TOP_K,
) -> list[dict]:
    """带过滤混合检索；0 命中且含 content_type 时去掉它重查一次。"""
    expr = build_filter_expr(filters)
    hits = _search_and_parse(
        dense_vector, sparse_vector, expr, limit, retrieval_source
    )
    if hits:
        return hits

    content_type = (filters or {}).get("content_type")
    if not content_type:
        logger.warning(
            f"混合检索无结果：expr={expr}，retrieval_source={retrieval_source}"
        )
        return []

    relaxed = dict(filters or {})
    relaxed["content_type"] = None
    relaxed_expr = build_filter_expr(relaxed)
    logger.warning(
        f"过滤降级：content_type={content_type} 无命中，去除 content_type 重查"
        f"（expr={expr} → {relaxed_expr}，retrieval_source={retrieval_source}）"
    )
    hits = _search_and_parse(
        dense_vector, sparse_vector, relaxed_expr, limit, retrieval_source
    )
    logger.info(
        f"过滤降级后命中 {len(hits)} 条（retrieval_source={retrieval_source}）"
    )
    return hits
