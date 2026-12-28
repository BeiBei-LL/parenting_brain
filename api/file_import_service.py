import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from datetime import datetime
import time
import uuid

from fastapi import BackgroundTasks, FastAPI, File, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
import uvicorn

from common.logging.logger import logger
from processor.import_processor.main_graph import import_app
from processor.import_processor.state import create_import_default_state
from utils.path_util import PROJECT_ROOT
from utils.task_utils import (
    TASK_STATUS_COMPLETED,
    TASK_STATUS_FAILED,
    TASK_STATUS_PROCESSING,
    add_done_task,
    add_running_task,
    get_done_task_list,
    get_running_task_list,
    get_task_meta,
    get_task_result,
    get_task_status,
    set_task_meta,
    set_task_result,
    update_task_status,
)

SUPPORTED_EXTENSIONS = {".pdf", ".md", ".txt"}
MAX_UPLOAD_SIZE_MB = 50
MAX_UPLOAD_SIZE_BYTES = MAX_UPLOAD_SIZE_MB * 1024 * 1024

app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class UploadResponse(BaseModel):
    task_id: str = Field(..., description="任务 ID")
    filename: str = Field(..., description="安全文件名")
    status: str = Field(..., description="任务状态")


class TaskStatusResponse(BaseModel):
    task_id: str = Field(..., description="任务 ID")
    filename: str = Field("", description="上传文件名")
    status: str = Field(..., description="任务状态")
    running_tasks: list[str] = Field(default_factory=list, description="运行中节点中文名")
    done_tasks: list[str] = Field(default_factory=list, description="已完成节点中文名")
    error: str = Field("", description="错误信息")
    created_at: float = Field(0.0, description="创建时间戳")
    updated_at: float = Field(0.0, description="更新时间戳")


def _safe_filename(filename: str) -> str:
    return Path(str(filename).replace("\\", "/")).name


@app.get("/import")
@app.get("/import.html")
def to_import_page():
    html_path = PROJECT_ROOT / "page" / "import.html"
    if not html_path.is_file():
        return JSONResponse(status_code=404, content={"error": "导入页面不存在"})
    return FileResponse(path=str(html_path), media_type="text/html")


def validate_upload_file(filename: str, size: int) -> None:
    if not filename or not str(filename).strip():
        raise ValueError("请上传文件")
    safe_name = _safe_filename(filename)
    if not safe_name:
        raise ValueError("请上传文件")
    suffix = Path(safe_name).suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise ValueError("仅支持 PDF / MD / TXT 文件")
    if size <= 0:
        raise ValueError("文件内容为空")
    if size > MAX_UPLOAD_SIZE_BYTES:
        raise ValueError(f"文件超过 {MAX_UPLOAD_SIZE_MB}MB 限制")


async def save_upload_file(
    file: UploadFile, task_id: str, data: bytes | None = None
) -> tuple[Path, Path]:
    safe_name = _safe_filename(file.filename or "")
    today_str = datetime.today().strftime("%Y%m%d")
    local_dir = PROJECT_ROOT / "output" / today_str / task_id
    local_dir.mkdir(parents=True, exist_ok=True)
    local_file_path = local_dir / safe_name
    file_bytes = await file.read() if data is None else data
    local_file_path.write_bytes(file_bytes)
    return local_dir, local_file_path


def run_graph(task_id: str, local_dir: str, local_file_path: str) -> None:
    try:
        update_task_status(task_id, TASK_STATUS_PROCESSING)
        set_task_meta(task_id, updated_at=time.time())
        logger.info(
            f"[{task_id}] 开始执行导入图，本地文件路径：{local_file_path}"
        )
        init_state = create_import_default_state(
            task_id=task_id,
            local_dir=local_dir,
            local_file_path=local_file_path,
        )
        import_app.invoke(init_state)
        update_task_status(task_id, TASK_STATUS_COMPLETED)
        set_task_meta(task_id, updated_at=time.time())
        logger.info(f"[{task_id}] 导入图执行完成")
    except Exception as exc:
        update_task_status(task_id, TASK_STATUS_FAILED)
        set_task_result(task_id, "error", str(exc))
        set_task_meta(task_id, updated_at=time.time())
        logger.opt(exception=True).error(f"[{task_id}] 导入图执行失败：{exc}")


@app.post("/upload", response_model=UploadResponse)
async def file_upload(
    background_tasks: BackgroundTasks,
    file: UploadFile | None = File(default=None),
):
    if file is None or not file.filename or not str(file.filename).strip():
        return JSONResponse(status_code=400, content={"error": "请上传文件"})

    data = await file.read()
    try:
        validate_upload_file(file.filename, len(data))
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})

    task_id = uuid.uuid4().hex[:16]
    safe_name = _safe_filename(file.filename)
    add_running_task(task_id, "upload_file")
    logger.info(
        f"[{task_id}] 开始处理上传文件：{safe_name}，大小={len(data)} 字节"
    )

    try:
        local_dir, local_file_path = await save_upload_file(file, task_id, data)
    except Exception as exc:
        update_task_status(task_id, TASK_STATUS_FAILED)
        set_task_result(task_id, "error", f"文件保存失败: {exc}")
        logger.opt(exception=True).error(f"[{task_id}] 文件保存失败：{exc}")
        return JSONResponse(
            status_code=500, content={"error": f"文件保存失败: {exc}"}
        )

    add_done_task(task_id, "upload_file")
    now = time.time()
    set_task_meta(
        task_id, filename=safe_name, created_at=now, updated_at=now
    )
    update_task_status(task_id, TASK_STATUS_PROCESSING)
    background_tasks.add_task(
        run_graph, task_id, str(local_dir), str(local_file_path)
    )
    logger.info(f"[{task_id}] 文件已保存并加入后台任务：{local_file_path}")
    return UploadResponse(task_id=task_id, filename=safe_name, status="processing")


@app.get("/status/{task_id}", response_model=TaskStatusResponse)
def get_status(task_id: str):
    task_status = get_task_status(task_id)
    if not task_status:
        return JSONResponse(
            status_code=404, content={"error": "任务不存在或已过期"}
        )

    meta = get_task_meta(task_id)
    created_at = float(meta.get("created_at") or 0.0)
    updated_at = float(meta.get("updated_at") or 0.0)
    return TaskStatusResponse(
        task_id=task_id,
        filename=str(meta.get("filename") or ""),
        status=task_status,
        running_tasks=get_running_task_list(task_id),
        done_tasks=get_done_task_list(task_id),
        error=str(get_task_result(task_id, "error", "") or ""),
        created_at=created_at,
        updated_at=updated_at,
    )


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)
