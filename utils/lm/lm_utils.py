from typing import Optional

from langchain_core.exceptions import LangChainException
from langchain_openai import ChatOpenAI

from common.config.lm_config import lm_config
from common.logging.logger import logger

_llm_client_cache = {}


def get_llm_client(model: Optional[str] = None, json_mode: bool = False) -> ChatOpenAI:
    """获取带缓存的 ChatOpenAI 客户端。"""
    target_model = model or lm_config.llm_model or "qwen-flash"
    cache_key = (target_model, json_mode)

    if cache_key in _llm_client_cache:
        logger.debug(f"[LLM客户端] 缓存命中：模型={target_model}，JSON模式={json_mode}")
        return _llm_client_cache[cache_key]

    if not lm_config.api_key:
        raise ValueError("配置缺失：请在 .env 中配置 OPENAI_API_KEY")
    if not lm_config.base_url:
        raise ValueError("配置缺失：请在 .env 中配置 OPENAI_BASE_URL")

    extra_body = {"enable_thinking": False}
    model_kwargs = {}
    if json_mode:
        model_kwargs["response_format"] = {"type": "json_object"}

    try:
        llm_client = ChatOpenAI(
            model=target_model,
            temperature=lm_config.llm_temperature,
            api_key=lm_config.api_key,
            base_url=lm_config.base_url,
            extra_body=extra_body,
            model_kwargs=model_kwargs,
        )
    except LangChainException as exc:
        raise RuntimeError(f"模型 {target_model} 初始化失败：{exc}") from exc

    _llm_client_cache[cache_key] = llm_client
    logger.info(f"[LLM客户端] 初始化成功：模型={target_model}，JSON模式={json_mode}")
    return llm_client
