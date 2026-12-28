from utils.path_util import PROJECT_ROOT
from common.logging.logger import logger


def load_prompt(name: str, **kwargs) -> str:
    """加载提示词模板，并用 kwargs 渲染 {var} 占位符。"""
    prompt_path = PROJECT_ROOT / "common" / "prompt" / f"{name}.prompt"
    if not prompt_path.exists():
        raise FileNotFoundError(f"提示词文件不存在：{prompt_path}")

    raw_prompt = prompt_path.read_text(encoding="utf-8")
    if kwargs:
        rendered = raw_prompt.format(**kwargs)
        logger.debug(f"提示词渲染成功：{name}，变量={list(kwargs.keys())}")
        return rendered
    return raw_prompt
