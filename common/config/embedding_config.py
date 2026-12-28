from dataclasses import dataclass
import os


@dataclass
class EmbeddingConfig:
    bge_m3_path: str
    bge_m3: str
    bge_device: str
    bge_fp16: bool


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


embedding_config = EmbeddingConfig(
    bge_m3_path=os.getenv("BGE_M3_PATH", ""),
    bge_m3=os.getenv("BGE_M3", "BAAI/bge-m3"),
    bge_device=os.getenv("BGE_DEVICE", "cpu"),
    bge_fp16=_env_bool("BGE_FP16", False),
)
