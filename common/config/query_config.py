from dataclasses import dataclass
import os


@dataclass
class QueryConfig:
    web_search_enabled: bool


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


query_config = QueryConfig(
    web_search_enabled=_env_bool("WEB_SEARCH_ENABLED", False),
)
