from pathlib import Path

from pymilvus import DataType

from common.config.milvus_config import milvus_config
from common.config.minio_config import minio_config
from common.constants.schema_limits import truncate_field
from common.logging.logger import logger, node_log, step_log
from processor.import_processor.state import ImportGraphState
from utils.clients.milvus_utils import get_milvus_client
from utils.clients.minio_utils import get_minio_client
from utils.escape_milvus_string_utils import escape_milvus_string
from utils.task_utils import add_done_task, add_running_task

BATCH_SIZE = 100
VECTOR_DIM = 1024

CHUNK_FIELDS = (
    "chunk_id",
    "content",
    "title",
    "parent_title",
    "part",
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
    "dense_vector",
    "sparse_vector",
)

DOC_FIELDS = (
    "doc_id",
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
    "chunk_count",
    "dense_vector",
    "sparse_vector",
)


def _add_vector_indexes(index_params) -> None:
    index_params.add_index(
        field_name="dense_vector",
        index_type="HNSW",
        index_name="dense_vector_index",
        metric_type="COSINE",
        params={"M": 64, "efConstruction": 100},
    )
    index_params.add_index(
        field_name="sparse_vector",
        index_type="SPARSE_INVERTED_INDEX",
        index_name="sparse_vector_index",
        metric_type="IP",
        params={"inverted_index_algo": "DAAT_MAXSCORE"},
    )


def _to_int_key_sparse(sparse_vector) -> dict[int, float]:
    if sparse_vector is None:
        raise ValueError("sparse_vector 不能为空")
    if not isinstance(sparse_vector, dict):
        raise ValueError("sparse_vector 必须是字典")
    converted: dict[int, float] = {}
    for key, value in sparse_vector.items():
        try:
            int_key = int(key)
            float_value = float(value)
        except (TypeError, ValueError):
            continue
        if float_value != 0.0:
            converted[int_key] = float_value
    return converted


def _pick_value(chunk: dict, metadata: dict, key: str, default: str = "") -> str:
    value = chunk.get(key)
    if value is None or value == "":
        value = metadata.get(key, default)
    return default if value is None else str(value)


@step_log("import_milvus.step_1_validate_and_get_data")
def step_1_validate_and_get_data(state):
    embeddings_content = state.get("embeddings_content")
    if not embeddings_content:
        raise ValueError("embeddings_content 为空，无法写入向量库")

    metadata = state.get("doc_metadata")
    if not isinstance(metadata, dict) or not metadata.get("file_title"):
        raise ValueError("doc_metadata 缺少 file_title")

    for index, row in enumerate(embeddings_content):
        if not isinstance(row, dict):
            raise ValueError(f"第 {index} 行不是字典")
        if not row.get("chunk_id"):
            raise ValueError(f"第 {index} 行缺少 chunk_id")
        if not row.get("content"):
            raise ValueError(f"第 {index} 行缺少 content")
        if not row.get("dense_vector"):
            raise ValueError(f"第 {index} 行缺少 dense_vector")
        if row.get("sparse_vector") is None:
            raise ValueError(f"第 {index} 行缺少 sparse_vector")

    return embeddings_content, metadata


@step_log("import_milvus.ensure_chunks_collection")
def ensure_chunks_collection() -> None:
    client = get_milvus_client()
    collection_name = milvus_config.chunks_collection
    if client.has_collection(collection_name=collection_name):
        logger.warning(f"集合 {collection_name} 已存在，跳过创建")
        return

    schema = client.create_schema(auto_id=False, enable_dynamic_field=True)
    schema.add_field(
        field_name="chunk_id",
        datatype=DataType.VARCHAR,
        max_length=128,
        is_primary=True,
    )
    schema.add_field(field_name="content", datatype=DataType.VARCHAR, max_length=65535)
    schema.add_field(field_name="title", datatype=DataType.VARCHAR, max_length=1024)
    schema.add_field(
        field_name="parent_title", datatype=DataType.VARCHAR, max_length=1024
    )
    schema.add_field(field_name="part", datatype=DataType.INT32)
    schema.add_field(
        field_name="file_title", datatype=DataType.VARCHAR, max_length=1024
    )
    schema.add_field(
        field_name="article_title", datatype=DataType.VARCHAR, max_length=1024
    )
    schema.add_field(field_name="author", datatype=DataType.VARCHAR, max_length=512)
    schema.add_field(
        field_name="content_type", datatype=DataType.VARCHAR, max_length=64
    )
    schema.add_field(field_name="age_group", datatype=DataType.VARCHAR, max_length=64)
    schema.add_field(
        field_name="problem_type", datatype=DataType.VARCHAR, max_length=64
    )
    schema.add_field(field_name="scenario", datatype=DataType.VARCHAR, max_length=4096)
    schema.add_field(
        field_name="source_file", datatype=DataType.VARCHAR, max_length=1024
    )
    schema.add_field(
        field_name="source_path", datatype=DataType.VARCHAR, max_length=2048
    )
    schema.add_field(
        field_name="source_url", datatype=DataType.VARCHAR, max_length=2048
    )
    schema.add_field(
        field_name="dense_vector", datatype=DataType.FLOAT_VECTOR, dim=VECTOR_DIM
    )
    schema.add_field(
        field_name="sparse_vector", datatype=DataType.SPARSE_FLOAT_VECTOR
    )

    index_params = client.prepare_index_params()
    _add_vector_indexes(index_params)
    client.create_collection(
        collection_name=collection_name,
        schema=schema,
        index_params=index_params,
    )
    logger.success(f"集合 {collection_name} 创建成功")


@step_log("import_milvus.ensure_docs_collection")
def ensure_docs_collection() -> None:
    client = get_milvus_client()
    collection_name = milvus_config.docs_collection
    if client.has_collection(collection_name=collection_name):
        logger.warning(f"集合 {collection_name} 已存在，跳过创建")
        return

    schema = client.create_schema(auto_id=False, enable_dynamic_field=True)
    schema.add_field(
        field_name="doc_id",
        datatype=DataType.VARCHAR,
        max_length=1024,
        is_primary=True,
    )
    schema.add_field(
        field_name="file_title", datatype=DataType.VARCHAR, max_length=1024
    )
    schema.add_field(
        field_name="article_title", datatype=DataType.VARCHAR, max_length=1024
    )
    schema.add_field(field_name="author", datatype=DataType.VARCHAR, max_length=512)
    schema.add_field(
        field_name="content_type", datatype=DataType.VARCHAR, max_length=64
    )
    schema.add_field(field_name="age_group", datatype=DataType.VARCHAR, max_length=64)
    schema.add_field(
        field_name="problem_type", datatype=DataType.VARCHAR, max_length=64
    )
    schema.add_field(field_name="scenario", datatype=DataType.VARCHAR, max_length=4096)
    schema.add_field(
        field_name="source_file", datatype=DataType.VARCHAR, max_length=1024
    )
    schema.add_field(
        field_name="source_path", datatype=DataType.VARCHAR, max_length=2048
    )
    schema.add_field(
        field_name="source_url", datatype=DataType.VARCHAR, max_length=2048
    )
    schema.add_field(field_name="chunk_count", datatype=DataType.INT32)
    schema.add_field(
        field_name="dense_vector", datatype=DataType.FLOAT_VECTOR, dim=VECTOR_DIM
    )
    schema.add_field(
        field_name="sparse_vector", datatype=DataType.SPARSE_FLOAT_VECTOR
    )

    index_params = client.prepare_index_params()
    _add_vector_indexes(index_params)
    client.create_collection(
        collection_name=collection_name,
        schema=schema,
        index_params=index_params,
    )
    logger.success(f"集合 {collection_name} 创建成功")


@step_log("import_milvus.upload_raw_file_to_minio")
def upload_raw_file_to_minio(state) -> str:
    original_source_path = state.get("source_path", "")
    try:
        local_file_path = state.get("local_file_path") or ""
        source_file = state.get("source_file") or Path(local_file_path).name
        if not local_file_path or not Path(local_file_path).is_file():
            raise ValueError("原始文件不存在，无法上传 MinIO")
        if not source_file:
            raise ValueError("source_file 为空，无法生成 MinIO 对象键")

        minio_client = get_minio_client()
        task_id = state.get("task_id", "")
        object_name = f"raw/{task_id}/{source_file}"
        minio_client.fput_object(
            bucket_name=minio_config.bucket_name,
            object_name=object_name,
            file_path=local_file_path,
        )
        logger.info(f"原始文件上传 MinIO 成功：{object_name}")
        return object_name
    except Exception as exc:
        logger.opt(exception=True).warning(
            f"原始文件上传 MinIO 失败，保留原 source_path：{exc}"
        )
        return original_source_path


@step_log("import_milvus.prepare_chunk_rows")
def prepare_chunk_rows(chunks, metadata) -> list[dict]:
    rows = []
    for index, chunk in enumerate(chunks):
        chunk_id = str(chunk.get("chunk_id") or "")
        if not chunk_id:
            raise ValueError(f"第 {index} 个 chunk 缺少 chunk_id")
        try:
            part = int(chunk.get("part") or 1)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"第 {index} 个 chunk 的 part 非法") from exc

        row = {
            "chunk_id": truncate_field(chunk_id, "chunk_id"),
            "content": truncate_field(chunk.get("content") or "", "content"),
            "title": truncate_field(chunk.get("title") or "", "title"),
            "parent_title": truncate_field(
                _pick_value(chunk, metadata, "parent_title"), "parent_title"
            ),
            "part": part,
            "file_title": truncate_field(
                _pick_value(chunk, metadata, "file_title"), "file_title"
            ),
            "article_title": truncate_field(
                _pick_value(chunk, metadata, "article_title"), "article_title"
            ),
            "author": truncate_field(
                _pick_value(chunk, metadata, "author", "未知"), "author"
            ),
            "content_type": truncate_field(
                _pick_value(chunk, metadata, "content_type", "其他"), "content_type"
            ),
            "age_group": truncate_field(
                _pick_value(chunk, metadata, "age_group", "其他"), "age_group"
            ),
            "problem_type": truncate_field(
                _pick_value(chunk, metadata, "problem_type", "其他"), "problem_type"
            ),
            "scenario": truncate_field(
                _pick_value(chunk, metadata, "scenario"), "scenario"
            ),
            "source_file": truncate_field(
                _pick_value(chunk, metadata, "source_file"), "source_file"
            ),
            "source_path": truncate_field(
                _pick_value(chunk, metadata, "source_path"), "source_path"
            ),
            "source_url": truncate_field(
                _pick_value(chunk, metadata, "source_url"), "source_url"
            ),
            "dense_vector": [float(v) for v in chunk["dense_vector"]],
            "sparse_vector": _to_int_key_sparse(chunk.get("sparse_vector")),
        }
        rows.append({field: row[field] for field in CHUNK_FIELDS})
    return rows


@step_log("import_milvus.prepare_doc_row")
def prepare_doc_row(metadata, chunks) -> dict:
    file_title = str(metadata.get("file_title") or "")
    if not file_title:
        raise ValueError("metadata 缺少 file_title")
    if not metadata.get("dense_vector"):
        raise ValueError("metadata 缺少 dense_vector")
    if metadata.get("sparse_vector") is None:
        raise ValueError("metadata 缺少 sparse_vector")

    row = {
        "doc_id": truncate_field(file_title, "doc_id"),
        "file_title": truncate_field(file_title, "file_title"),
        "article_title": truncate_field(
            metadata.get("article_title") or file_title, "article_title"
        ),
        "author": truncate_field(metadata.get("author") or "未知", "author"),
        "content_type": truncate_field(
            metadata.get("content_type") or "其他", "content_type"
        ),
        "age_group": truncate_field(
            metadata.get("age_group") or "其他", "age_group"
        ),
        "problem_type": truncate_field(
            metadata.get("problem_type") or "其他", "problem_type"
        ),
        "scenario": truncate_field(metadata.get("scenario") or "", "scenario"),
        "source_file": truncate_field(metadata.get("source_file") or "", "source_file"),
        "source_path": truncate_field(metadata.get("source_path") or "", "source_path"),
        "source_url": truncate_field(metadata.get("source_url") or "", "source_url"),
        "chunk_count": len(chunks),
        "dense_vector": [float(v) for v in metadata["dense_vector"]],
        "sparse_vector": _to_int_key_sparse(metadata.get("sparse_vector")),
    }
    return {field: row[field] for field in DOC_FIELDS}


@step_log("import_milvus.insert_chunks")
def insert_chunks(rows, file_title) -> None:
    client = get_milvus_client()
    collection_name = milvus_config.chunks_collection
    escaped = escape_milvus_string(file_title)
    client.delete(
        collection_name=collection_name,
        filter=f'file_title == "{escaped}"',
    )
    logger.info(f"已从集合 {collection_name} 删除旧数据：file_title={file_title}")

    inserted = 0
    for start in range(0, len(rows), BATCH_SIZE):
        batch = rows[start:start + BATCH_SIZE]
        client.insert(collection_name=collection_name, data=batch)
        inserted += len(batch)
    logger.info(f"向集合 {collection_name} 插入 {inserted} 条")


@step_log("import_milvus.insert_doc")
def insert_doc(row, doc_id) -> None:
    client = get_milvus_client()
    collection_name = milvus_config.docs_collection
    escaped = escape_milvus_string(doc_id)
    client.delete(
        collection_name=collection_name,
        filter=f'doc_id == "{escaped}"',
    )
    client.insert(collection_name=collection_name, data=[row])
    logger.info(f"向集合 {collection_name} 插入 1 条")


@node_log("node_import_milvus")
def node_import_milvus(state: ImportGraphState) -> ImportGraphState:
    # TODO 1. 登记运行中任务
    task_id = state.get("task_id", "")
    add_running_task(task_id, "node_import_milvus")

    # TODO 2. 校验待入库数据与文档元数据
    embeddings_content, metadata = step_1_validate_and_get_data(state)

    # TODO 3. 确保两张 Milvus 集合存在
    ensure_chunks_collection()
    ensure_docs_collection()

    # TODO 4. 上传原始文件到 MinIO 并回填 source_path
    source_path = upload_raw_file_to_minio(state)
    metadata["source_path"] = source_path
    for row in embeddings_content:
        row["source_path"] = source_path
    state["source_path"] = source_path
    state["source_file"] = state.get("source_file") or metadata.get("source_file", "")

    # TODO 5. 组行与字段截断（必须在删除旧数据之前完成）
    chunk_rows = prepare_chunk_rows(embeddings_content, metadata)
    metadata["chunk_count"] = len(chunk_rows)
    doc_row = prepare_doc_row(metadata, embeddings_content)
    metadata["doc_id"] = doc_row["doc_id"]

    # TODO 6. 幂等写入 chunks 与 docs（先删旧、再插新）
    stored_file_title = truncate_field(metadata["file_title"], "file_title")
    insert_chunks(chunk_rows, stored_file_title)
    insert_doc(doc_row, doc_row["doc_id"])

    # TODO 7. 写回 state、登记完成并返回
    state["doc_metadata"] = metadata
    state["embeddings_content"] = embeddings_content
    state["chunks"] = embeddings_content
    add_done_task(task_id, "node_import_milvus")
    logger.info(
        f"[{task_id}] 导入向量库完成：{stored_file_title}，chunk 数量={len(chunk_rows)}"
    )
    return state
