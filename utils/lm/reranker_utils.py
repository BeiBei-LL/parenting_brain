from threading import Lock

from common.config.reranker_config import reranker_config
from common.logging.logger import logger

_reranker_model = None
_reranker_lock = Lock()


def get_reranker_model():
    """懒加载 bge-reranker-large 单例。"""
    global _reranker_model
    if _reranker_model is not None:
        return _reranker_model

    with _reranker_lock:
        if _reranker_model is not None:
            return _reranker_model
        model_path = reranker_config.bge_reranker_large
        if not model_path:
            raise ValueError("配置缺失：请在 .env 中配置 BGE_RERANKER_LARGE")

        from FlagEmbedding import FlagReranker

        logger.info(
            f"开始初始化 Reranker：model={model_path}，"
            f"device={reranker_config.device}，use_fp16={reranker_config.fp16}"
        )
        try:
            _reranker_model = FlagReranker(
                model_name_or_path=model_path,
                devices=reranker_config.device,
                use_fp16=bool(reranker_config.fp16),
            )
        except Exception as exc:
            logger.opt(exception=True).error(f"Reranker 模型初始化失败：{exc}")
            raise
        logger.success("Reranker 模型初始化成功")
    return _reranker_model


def compute_token_number(content: str) -> int:
    model = get_reranker_model()
    tokenizer = model.tokenizer
    token_list = tokenizer.encode(content or "", add_special_tokens=False)
    return len(token_list)
