from dataclasses import dataclass
import os


@dataclass
class RerankerConfig:
    bge_reranker_large: str
    device: str
    fp16: bool


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


reranker_config = RerankerConfig(
    bge_reranker_large=os.getenv("BGE_RERANKER_LARGE", ""),
    device=os.getenv("BGE_RERANKER_DEVICE", "cpu"),
    fp16=_env_bool("BGE_RERANKER_FP16", False),
)
