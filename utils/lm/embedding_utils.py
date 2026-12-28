import math
from threading import Lock

from common.config.embedding_config import embedding_config
from common.logging.logger import logger
from utils.normalize_sparse_vector import normalize_sparse_vector

_bge_m3_model = None
_model_lock = Lock()
BGE_M3_DIM = 1024
BGE_M3_MAX_LENGTH = 8192


def _normalize_dense(vector) -> list[float]:
    values = [float(v) for v in vector]
    norm = math.sqrt(sum(v * v for v in values))
    if norm < 1e-12:
        return values
    return [v / norm for v in values]


def _parse_sparse_vector(raw_sparse) -> dict[int, float]:
    parsed: dict[int, float] = {}
    if not raw_sparse:
        return parsed
    for key, value in raw_sparse.items():
        try:
            int_key = int(key)
            float_value = float(value)
        except (TypeError, ValueError):
            continue
        if float_value != 0.0:
            parsed[int_key] = float_value
    return normalize_sparse_vector(parsed)


def get_bge_m3_model():
    """懒加载 BGE-M3 模型单例。"""
    global _bge_m3_model
    if _bge_m3_model is not None:
        return _bge_m3_model

    with _model_lock:
        if _bge_m3_model is not None:
            return _bge_m3_model

        from FlagEmbedding import BGEM3FlagModel

        model_name = (
            embedding_config.bge_m3_path
            or embedding_config.bge_m3
            or "BAAI/bge-m3"
        )
        device = embedding_config.bge_device or "cpu"
        use_fp16 = bool(embedding_config.bge_fp16)
        logger.info(
            f"开始初始化 BGE-M3：model={model_name}，device={device}，use_fp16={use_fp16}"
        )
        try:
            _bge_m3_model = BGEM3FlagModel(
                model_name,
                normalize_embeddings=True,
                use_fp16=use_fp16,
                devices=device,
                passage_max_length=BGE_M3_MAX_LENGTH,
                query_max_length=BGE_M3_MAX_LENGTH,
            )
        except Exception as exc:
            logger.opt(exception=True).error(f"BGE-M3 模型初始化失败：{exc}")
            raise
        logger.success("BGE-M3 模型初始化成功")
    return _bge_m3_model


def generate_embeddings(texts: list[str]) -> dict:
    """生成 dense + sparse 向量，返回 {"dense": [...], "sparse": [...]}。"""
    if not isinstance(texts, list) or not texts:
        raise ValueError("texts 必须是非空列表")
    if any(not isinstance(text, str) for text in texts):
        raise ValueError("texts 中的每一项都必须是字符串")

    model = get_bge_m3_model()
    logger.info(f"开始为 {len(texts)} 条文本生成混合向量")
    try:
        encoded = model.encode(
            texts,
            return_dense=True,
            return_sparse=True,
            return_colbert_vecs=False,
        )
    except Exception as exc:
        logger.opt(exception=True).error(f"文本向量生成失败：{exc}")
        raise

    dense_raw = encoded.get("dense_vecs")
    sparse_raw = encoded.get("lexical_weights")
    if dense_raw is None or len(dense_raw) != len(texts):
        raise RuntimeError("BGE-M3 dense 向量数量与输入文本数量不一致")
    if sparse_raw is None or len(sparse_raw) != len(texts):
        raise RuntimeError("BGE-M3 sparse 向量数量与输入文本数量不一致")

    dense = [_normalize_dense(row) for row in dense_raw]
    sparse = [_parse_sparse_vector(item) for item in sparse_raw]
    logger.success(f"{len(texts)} 条文本向量生成完成")
    return {"dense": dense, "sparse": sparse}
