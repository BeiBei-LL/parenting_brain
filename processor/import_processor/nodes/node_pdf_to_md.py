from datetime import datetime
from pathlib import Path
import shutil
import time

import requests

from common.config.mineru_config import mineru_config
from common.logging.logger import logger, node_log, step_log
from processor.import_processor.state import ImportGraphState
from utils.path_util import PROJECT_ROOT
from utils.task_utils import add_done_task, add_running_task

POLL_TIMEOUT_SECONDS = 600
POLL_INTERVAL_SECONDS = 3
HTTP_TIMEOUT_SECONDS = 60
UPLOAD_TIMEOUT_SECONDS = 120


@step_log("pdf_to_md.step_1_validate_and_get_data")
def step_1_validate_and_get_data(state) -> tuple[Path, Path]:
    pdf_path = state.get("pdf_path")
    if not pdf_path:
        raise ValueError("pdf_path 为空")
    pdf_path_obj = Path(pdf_path)
    if not pdf_path_obj.is_file():
        raise ValueError(f"PDF 文件不存在：{pdf_path_obj}")

    local_dir = state.get("local_dir")
    if local_dir:
        local_dir_obj = Path(local_dir)
    else:
        today_str = datetime.today().strftime("%Y%m%d")
        task_id = state.get("task_id", "")
        local_dir_obj = PROJECT_ROOT / "output" / today_str / task_id
        state["local_dir"] = str(local_dir_obj)

    local_dir_obj.mkdir(parents=True, exist_ok=True)
    return pdf_path_obj, local_dir_obj


@step_log("pdf_to_md.step_2_upload_and_poll")
def step_2_upload_and_poll(pdf_path_obj: Path) -> str:
    if not mineru_config.base_url or not mineru_config.api_key:
        raise ValueError("MinerU 配置缺失，请检查 MINERU_BASE_URL / MINERU_API_TOKEN")

    base_url = mineru_config.base_url.rstrip("/")
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {mineru_config.api_key}",
    }
    create_url = f"{base_url}/file-urls/batch"
    payload = {
        "files": [{"name": pdf_path_obj.name, "data_id": pdf_path_obj.stem}],
        "model_version": "vlm",
    }

    try:
        response = requests.post(
            create_url, headers=headers, json=payload, timeout=HTTP_TIMEOUT_SECONDS
        )
    except requests.RequestException as exc:
        raise RuntimeError(f"申请 MinerU 上传地址失败：{exc}") from exc
    if response.status_code != 200:
        raise RuntimeError(f"申请 MinerU 上传地址失败，状态码：{response.status_code}")

    body = response.json()
    if body.get("code") != 0:
        raise RuntimeError(
            f"申请 MinerU 上传地址失败，code={body.get('code')}，msg={body.get('msg')}"
        )
    data = body.get("data") or {}
    file_urls = data.get("file_urls") or []
    batch_id = data.get("batch_id")
    if not file_urls:
        raise RuntimeError("MinerU 未返回文件上传地址")
    if not batch_id:
        raise RuntimeError("MinerU 未返回 batch_id")

    file_upload_url = file_urls[0]
    pdf_bytes = pdf_path_obj.read_bytes()
    try:
        with requests.Session() as session:
            session.trust_env = False
            upload_response = session.put(
                file_upload_url, data=pdf_bytes, timeout=UPLOAD_TIMEOUT_SECONDS
            )
    except requests.RequestException as exc:
        raise RuntimeError(f"上传 PDF 到 MinerU 失败：{exc}") from exc
    if upload_response.status_code != 200:
        raise RuntimeError(
            f"上传 PDF 到 MinerU 失败，状态码：{upload_response.status_code}"
        )

    poll_url = f"{base_url}/extract-results/batch/{batch_id}"
    start_time = time.monotonic()
    while True:
        if time.monotonic() - start_time > POLL_TIMEOUT_SECONDS:
            raise TimeoutError("MinerU 解析轮询超时")

        try:
            poll_response = requests.get(
                poll_url, headers=headers, timeout=HTTP_TIMEOUT_SECONDS
            )
        except requests.RequestException as exc:
            logger.warning(f"MinerU 轮询请求异常，稍后重试：{exc}")
            time.sleep(POLL_INTERVAL_SECONDS)
            continue

        if poll_response.status_code != 200:
            if 500 <= poll_response.status_code < 600:
                logger.warning(
                    f"MinerU 轮询返回 {poll_response.status_code}，稍后重试"
                )
                time.sleep(POLL_INTERVAL_SECONDS)
                continue
            raise RuntimeError(
                f"MinerU 轮询失败，状态码：{poll_response.status_code}"
            )

        try:
            poll_body = poll_response.json()
        except ValueError as exc:
            logger.warning(f"MinerU 轮询响应非 JSON，稍后重试：{exc}")
            time.sleep(POLL_INTERVAL_SECONDS)
            continue

        if poll_body.get("code") != 0:
            raise RuntimeError(
                f"MinerU 轮询业务失败，code={poll_body.get('code')}，msg={poll_body.get('msg')}"
            )
        results = (poll_body.get("data") or {}).get("extract_result") or []
        if not results:
            logger.warning("MinerU 轮询结果为空，稍后重试")
            time.sleep(POLL_INTERVAL_SECONDS)
            continue

        extract_result = results[0]
        extract_state = extract_result.get("state")
        if extract_state == "done":
            zip_url = extract_result.get("full_zip_url")
            if not zip_url:
                raise RuntimeError("MinerU 解析完成但 full_zip_url 为空")
            logger.info(f"MinerU 解析完成：{zip_url}")
            return zip_url
        if extract_state == "failed":
            raise RuntimeError(
                f"MinerU 解析失败：{extract_result.get('err_msg', '未知错误')}"
            )
        logger.info(f"MinerU 解析进行中，状态：{extract_state}")
        time.sleep(POLL_INTERVAL_SECONDS)


@step_log("pdf_to_md.step_3_download_and_extract")
def step_3_download_and_extract(zip_url: str, local_dir_obj: Path, stem: str) -> Path:
    try:
        response = requests.get(zip_url, timeout=HTTP_TIMEOUT_SECONDS)
    except requests.RequestException as exc:
        raise RuntimeError(f"下载 MinerU 解析结果失败：{exc}") from exc
    if response.status_code != 200:
        raise RuntimeError(f"下载 MinerU 解析结果失败，状态码：{response.status_code}")

    zip_path = local_dir_obj / f"{stem}_result.zip"
    zip_path.write_bytes(response.content)

    extract_dir = local_dir_obj / stem
    if extract_dir.exists():
        if extract_dir.is_dir():
            shutil.rmtree(extract_dir)
        else:
            extract_dir.unlink()
    extract_dir.mkdir(parents=True, exist_ok=True)

    try:
        shutil.unpack_archive(zip_path, extract_dir)
    except Exception as exc:
        raise RuntimeError(f"解压 MinerU 结果失败：{exc}") from exc

    md_files = list(extract_dir.rglob("*.md"))
    if not md_files:
        raise RuntimeError(f"解压目录中没有 Markdown 文件：{extract_dir}")

    target_md = None
    for md_file in md_files:
        if md_file.stem == stem:
            target_md = md_file
            break
    if target_md is None:
        for md_file in md_files:
            if md_file.name.lower() == "full.md":
                target_md = md_file
                break
    if target_md is None:
        target_md = md_files[0]

    final_md_path = target_md.with_name(f"{stem}.md")
    if target_md.resolve() != final_md_path.resolve():
        if final_md_path.exists():
            final_md_path.unlink()
        target_md.rename(final_md_path)
    final_md_path = final_md_path.resolve()
    logger.info(f"MinerU 结果解压并选定 Markdown：{final_md_path}")
    return final_md_path


@node_log("node_pdf_to_md")
def node_pdf_to_md(state: ImportGraphState) -> ImportGraphState:
    # TODO 1. 登记运行中任务
    task_id = state.get("task_id", "")
    add_running_task(task_id, "node_pdf_to_md")

    # TODO 2. 校验 PDF 与输出目录
    pdf_path_obj, local_dir_obj = step_1_validate_and_get_data(state)

    # TODO 3. 上传 PDF 并轮询 MinerU
    zip_url = step_2_upload_and_poll(pdf_path_obj)

    # TODO 4. 下载、解压并选定 Markdown
    md_path_obj = step_3_download_and_extract(
        zip_url, local_dir_obj, pdf_path_obj.stem
    )

    # TODO 5. 写回 state（md_path 必须是 str）
    state["md_path"] = str(md_path_obj)

    # TODO 6. 登记已完成任务
    add_done_task(task_id, "node_pdf_to_md")
    logger.info(f"[{task_id}] PDF 转 Markdown 完成：{state['md_path']}")

    # TODO 7. 返回 state
    return state
