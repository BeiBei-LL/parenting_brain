from dataclasses import dataclass
import os


@dataclass
class MinIOConfig:
    endpoint: str
    access_key: str
    secret_key: str
    bucket_name: str
    minio_img_dir: str
    minio_secure: bool


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


minio_config = MinIOConfig(
    endpoint=os.getenv("MINIO_ENDPOINT", ""),
    access_key=os.getenv("MINIO_ACCESS_KEY", ""),
    secret_key=os.getenv("MINIO_SECRET_KEY", ""),
    bucket_name=os.getenv("MINIO_BUCKET_NAME", "parenting-knowledge-files"),
    minio_img_dir=os.getenv("MINIO_IMG_DIR", "/images"),
    minio_secure=_env_bool("MINIO_SECURE", False),
)
