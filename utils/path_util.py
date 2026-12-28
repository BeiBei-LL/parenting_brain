from pathlib import Path
import os

from dotenv import load_dotenv


def get_path_dir(ps: int = 0) -> Path:
    """返回当前文件向上第 ps 级的目录。"""
    return Path(__file__).parents[ps]


def get_project_root(identifier: str = ".env") -> Path:
    """定位项目根目录：环境变量优先，其次按根目录标记文件向上查找。"""
    env_root = os.getenv("PROJECT_ROOT")
    if env_root and Path(env_root).is_dir():
        return Path(env_root).resolve()

    current_dir = Path(__file__).resolve().parent
    for marker in (identifier, "pyproject.toml"):
        probe = current_dir
        while probe != probe.parent:
            if (probe / marker).exists():
                return probe
            probe = probe.parent

    return Path(__file__).resolve().parents[1]


PROJECT_ROOT = get_project_root()
# 统一从项目根目录加载 .env，避免启动目录不同导致配置缺失。
load_dotenv(PROJECT_ROOT / ".env")
