from pymilvus import MilvusClient

from common.config.milvus_config import milvus_config
from common.logging.logger import logger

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
