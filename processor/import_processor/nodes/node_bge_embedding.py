from common.logging.logger import logger, node_log, step_log
from processor.import_processor.state import ImportGraphState
from utils.lm.embedding_utils import generate_embeddings
from utils.task_utils import add_done_task, add_running_task

EMBEDDING_BATCH_SIZE = 5
EXPECTED_DENSE_DIM = 1024


@step_log("bge_embedding.step_1_validate_and_get_data")
def step_1_validate_and_get_data(state):
    chunks = state.get("chunks")
    if not chunks:
        raise ValueError("chunks 为空，无法生成向量")
    for index, chunk in enumerate(chunks):
        if not isinstance(chunk, dict) or not chunk.get("content"):
            raise ValueError(f"第 {index} 个 chunk 缺少 content")
    return chunks


def build_chunk_embed_text(chunk: dict) -> str:
    article_title = chunk.get("article_title") or ""
    return f"{article_title}\n{chunk['content']}"


def build_doc_embed_text(metadata: dict) -> str:
    return (
        f"{metadata.get('article_title', '')}\n"
        f"{metadata.get('scenario', '')}"
    ).strip()


def _to_int_key_sparse(sparse_vector) -> dict[int, float]:
    if sparse_vector is None:
        return {}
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


def _validate_dense(dense_vector, label: str) -> list[float]:
    if not isinstance(dense_vector, (list, tuple)):
        raise ValueError(f"{label} dense 向量不是列表")
    if len(dense_vector) != EXPECTED_DENSE_DIM:
        raise ValueError(
            f"{label} dense 向量维度为 {len(dense_vector)}，期望 {EXPECTED_DENSE_DIM}"
        )
    return [float(v) for v in dense_vector]


@step_log("bge_embedding.batch_generate_chunk_vectors")
def batch_generate_chunk_vectors(chunks) -> None:
    for start in range(0, len(chunks), EMBEDDING_BATCH_SIZE):
        batch = chunks[start:start + EMBEDDING_BATCH_SIZE]
        texts = [build_chunk_embed_text(chunk) for chunk in batch]
        result = generate_embeddings(texts)
        dense_list = result.get("dense") or []
        sparse_list = result.get("sparse") or []
        if len(dense_list) != len(batch) or len(sparse_list) != len(batch):
            raise RuntimeError("向量生成返回数量与 chunk 数量不一致")

        for index, chunk in enumerate(batch):
            dense_vector = _validate_dense(dense_list[index], f"chunk[{start + index}]")
            sparse_vector = _to_int_key_sparse(sparse_list[index])
            if not sparse_vector:
                logger.warning(f"chunk[{start + index}] sparse 向量为空")
            chunk["dense_vector"] = dense_vector
            chunk["sparse_vector"] = sparse_vector
    logger.info(f"共 {len(chunks)} 个 chunk 生成向量完成")


@step_log("bge_embedding.generate_doc_vector")
def generate_doc_vector(metadata: dict) -> None:
    doc_text = build_doc_embed_text(metadata)
    result = generate_embeddings([doc_text])
    dense_list = result.get("dense") or []
    sparse_list = result.get("sparse") or []
    if len(dense_list) != 1 or len(sparse_list) != 1:
        raise RuntimeError("文档向量生成返回数量异常")

    metadata["dense_vector"] = _validate_dense(dense_list[0], "doc")
    metadata["sparse_vector"] = _to_int_key_sparse(sparse_list[0])
    if not metadata["sparse_vector"]:
        logger.warning("文档 sparse 向量为空")
    logger.info("文档级向量生成完成")


@node_log("node_bge_embedding")
def node_bge_embedding(state: ImportGraphState) -> ImportGraphState:
    # TODO 1. 登记运行中任务
    task_id = state.get("task_id", "")
    add_running_task(task_id, "node_bge_embedding")

    # TODO 2. 校验 chunks
    chunks = step_1_validate_and_get_data(state)

    # TODO 3. 分批生成 chunk 向量并校验维度
    batch_generate_chunk_vectors(chunks)

    # TODO 4. 生成文档级向量
    metadata = state.get("doc_metadata")
    if not isinstance(metadata, dict) or not metadata:
        raise ValueError("doc_metadata 为空，无法生成文档向量")
    generate_doc_vector(metadata)

    # TODO 5. 写回 state
    state["doc_metadata"] = metadata
    state["embeddings_content"] = chunks

    # TODO 6. 登记已完成任务
    add_done_task(task_id, "node_bge_embedding")
    logger.info(f"[{task_id}] 向量生成完成，chunk 数量={len(chunks)}")

    # TODO 7. 返回 state
    return state
