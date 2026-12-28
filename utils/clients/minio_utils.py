import json
from threading import Lock

from minio import Minio

from common.config.minio_config import minio_config
from common.logging.logger import logger

_minio_client = None
_client_lock = Lock()


def _create_minio_client() -> Minio:
    if not minio_config.endpoint:
        raise RuntimeError("缺少 MINIO_ENDPOINT 配置，无法连接 MinIO")
    return Minio(
        minio_config.endpoint,
        access_key=minio_config.access_key,
        secret_key=minio_config.secret_key,
        secure=minio_config.minio_secure,
    )


def _create_minio_bucket(client: Minio) -> None:
    if client.bucket_exists(minio_config.bucket_name):
        logger.info(f"{minio_config.bucket_name} 已经存在，无需再次创建")
        return

    client.make_bucket(minio_config.bucket_name)
    policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"AWS": "*"},
                "Action": "s3:GetObject",
                "Resource": f"arn:aws:s3:::{minio_config.bucket_name}/*",
            }
        ],
    }
    client.set_bucket_policy(minio_config.bucket_name, json.dumps(policy))
    logger.info(f"MinIO bucket {minio_config.bucket_name} 创建成功")


def get_minio_client() -> Minio:
    global _minio_client
    if _minio_client is not None:
        return _minio_client
    with _client_lock:
        if _minio_client is None:
            client = _create_minio_client()
            _create_minio_bucket(client)
            _minio_client = client
    return _minio_client
