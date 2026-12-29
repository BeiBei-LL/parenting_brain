"""内存态任务追踪（单进程，重启丢失）。"""
from threading import RLock
from typing import Any, Dict, List

_lock = RLock()

_tasks_running_list: Dict[str, List[str]] = {}
_tasks_done_list: Dict[str, List[str]] = {}
_tasks_status: Dict[str, str] = {}
_tasks_result: Dict[str, Dict[str, Any]] = {}
_tasks_meta: Dict[str, Dict[str, Any]] = {}

TASK_STATUS_PENDING = "pending"
TASK_STATUS_PROCESSING = "processing"
TASK_STATUS_COMPLETED = "completed"
TASK_STATUS_FAILED = "failed"

_NODE_NAME_TO_CN: Dict[str, str] = {
    "upload_file": "开始上传文件",
    "node_entry": "检查文件",
    "node_pdf_to_md": "PDF转Markdown",
    "node_md_img": "图片摘要处理",
    "node_document_split": "文档切分",
    "node_metadata_extract": "元数据抽取",
    "node_bge_embedding": "向量生成",
    "node_import_milvus": "导入向量库",
    "node_query_confirm": "确认查询意图",
    "node_search_embedding": "切片检索",
    "node_search_embedding_hyde": "切片检索(假设性回答)",
    "node_web_search_mcp": "联网搜索",
    "node_rrf": "多路融合排序",
    "node_rerank": "重排序",
    "node_answer_output": "生成答案",
    "END": "处理完成",
    "__end__": "处理完成",
}


def _ensure_task(task_id: str) -> None:
    _tasks_running_list.setdefault(task_id, [])
    _tasks_done_list.setdefault(task_id, [])
    _tasks_result.setdefault(task_id, {})


def _to_cn(node_name: str) -> str:
    return _NODE_NAME_TO_CN.get(node_name, node_name)


def _push_progress(task_id: str) -> None:
    """M2 的 SSE 模块存在时推送进度；M1 未引入 SSE，静默跳过。"""
    try:
        from utils.sse_utils import push_to_session
    except ImportError:
        return
    push_to_session(
        task_id,
        "progress",
        {
            "status": get_task_status(task_id),
            "done_list": get_done_task_list(task_id),
            "running_list": get_running_task_list(task_id),
        },
    )


def add_running_task(task_id: str, node_name: str, is_stream: bool = False) -> None:
    with _lock:
        _ensure_task(task_id)
        running = _tasks_running_list[task_id]
        if node_name not in running:
            running.append(node_name)
    if is_stream:
        _push_progress(task_id)


def add_done_task(task_id: str, node_name: str, is_stream: bool = False) -> None:
    with _lock:
        _ensure_task(task_id)
        _tasks_running_list[task_id] = [
            n for n in _tasks_running_list[task_id] if n != node_name
        ]
        done = _tasks_done_list[task_id]
        if node_name not in done:
            done.append(node_name)
    if is_stream:
        _push_progress(task_id)


def set_task_result(task_id: str, key: str, value: Any) -> None:
    with _lock:
        _ensure_task(task_id)
        _tasks_result[task_id][key] = value


def get_task_result(task_id: str, key: str, default: Any = ""):
    with _lock:
        return _tasks_result.get(task_id, {}).get(key, default)


def get_task_status(task_id: str) -> str:
    with _lock:
        return _tasks_status.get(task_id, "")


def get_done_task_list(task_id: str) -> List[str]:
    with _lock:
        return [_to_cn(n) for n in _tasks_done_list.get(task_id, [])]


def get_running_task_list(task_id: str) -> List[str]:
    with _lock:
        return [_to_cn(n) for n in _tasks_running_list.get(task_id, [])]


def update_task_status(task_id: str, status_name: str, push_queue: bool = False) -> None:
    with _lock:
        _tasks_status[task_id] = status_name
    if push_queue:
        _push_progress(task_id)


def set_task_meta(task_id: str, **fields: Any) -> None:
    with _lock:
        _tasks_meta.setdefault(task_id, {}).update(fields)


def get_task_meta(task_id: str) -> Dict[str, Any]:
    with _lock:
        return dict(_tasks_meta.get(task_id, {}))


def clear_task(task_id: str) -> None:
    with _lock:
        _tasks_running_list.pop(task_id, None)
        _tasks_done_list.pop(task_id, None)
        _tasks_status.pop(task_id, None)
        _tasks_result.pop(task_id, None)
        _tasks_meta.pop(task_id, None)
