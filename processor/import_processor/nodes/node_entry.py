from pathlib import Path

from common.logging.logger import logger, node_log
from processor.import_processor.state import ImportGraphState
from utils.path_util import PROJECT_ROOT
from utils.task_utils import add_done_task, add_running_task


def _relative_source_path(path: Path) -> str:
    resolved = path.resolve()
    try:
        return resolved.relative_to(PROJECT_ROOT.resolve()).as_posix()
    except ValueError:
        return resolved.as_posix()


@node_log("node_entry")
def node_entry(state: ImportGraphState) -> ImportGraphState:
    # TODO 1. 登记运行中任务
    task_id = state.get("task_id", "")
    add_running_task(task_id, "node_entry")

    # TODO 2. 校验入参（文件路径）
    local_file_path = str(state.get("local_file_path") or "").strip()
    if not local_file_path:
        raise ValueError("local_file_path 为空")
    path = Path(local_file_path)
    if not path.is_file():
        raise ValueError(f"文件不存在：{path}")

    # TODO 3. 按扩展名分流
    suffix = path.suffix.lower()
    if suffix in (".md", ".txt"):
        state["md_path"] = str(path)
        state["pdf_path"] = ""
        state["is_md_read_enabled"] = True
        state["is_pdf_read_enabled"] = False
    elif suffix == ".pdf":
        state["pdf_path"] = str(path)
        state["md_path"] = ""
        state["is_pdf_read_enabled"] = True
        state["is_md_read_enabled"] = False
    else:
        logger.error(f"不支持的文件类型：{suffix}，文件={path.name}")
        raise ValueError(f"不支持的文件类型: {suffix}")

    # TODO 4. 初始化文件标识与来源信息
    file_title = path.stem or state.get("task_id", "")
    source_file = path.name
    source_path = _relative_source_path(path)

    # TODO 5. 初始化 doc_metadata 骨架
    doc_metadata = {
        "file_title": file_title,
        "article_title": file_title,
        "author": "未知",
        "content_type": "其他",
        "age_group": "其他",
        "problem_type": "其他",
        "scenario": "",
        "source_file": source_file,
        "source_path": source_path,
        "source_url": "",
    }

    # TODO 6. 写回 state
    state["file_title"] = file_title
    state["source_file"] = source_file
    state["source_path"] = source_path
    state["doc_metadata"] = doc_metadata

    # TODO 7. 登记已完成任务并返回
    add_done_task(task_id, "node_entry")
    logger.info(f"[{task_id}] 文件检查完成：{source_file}，类型={suffix}")
    return state
