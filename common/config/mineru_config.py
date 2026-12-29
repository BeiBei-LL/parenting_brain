from dataclasses import dataclass
import os


@dataclass
class MineruConfig:
    base_url: str
    api_key: str
    max_pages_per_part: int
    max_total_pages: int


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return default


mineru_config = MineruConfig(
    base_url=os.getenv("MINERU_BASE_URL", ""),
    api_key=os.getenv("MINERU_API_TOKEN", ""),
    max_pages_per_part=_env_int("MINERU_MAX_PAGES_PER_PART", 200),
    max_total_pages=_env_int("PDF_MAX_TOTAL_PAGES", 2000),
)
