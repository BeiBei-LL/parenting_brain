from dataclasses import dataclass
import os


@dataclass
class LLMConfig:
    base_url: str
    api_key: str
    vl_model: str
    llm_model: str
    llm_temperature: float


def _get_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        return default


lm_config = LLMConfig(
    base_url=os.getenv("OPENAI_BASE_URL", ""),
    api_key=os.getenv("OPENAI_API_KEY", ""),
    vl_model=os.getenv("VL_MODEL", ""),
    llm_model=os.getenv("LLM_DEFAULT_MODEL", ""),
    llm_temperature=_get_float("LLM_DEFAULT_TEMPERATURE", 0.1),
)
