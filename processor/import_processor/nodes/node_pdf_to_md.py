from datetime import datetime
from pathlib import Path
import shutil
import time

import requests

from common.config.mineru_config import mineru_config
from common.logging.logger import logger, node_log, step_log
from processor.import_processor.state import ImportGraphState
from utils.path_util import PROJECT_ROOT
from utils.pdf_split_utils import (
    locate_markdown_file,
    merge_part_outputs,
    normalize_split_limits,
    plan_pdf_parts,
    read_pdf_outline_pages,
    read_pdf_page_count,
    split_pdf_parts,
)
from utils.task_utils import add_done_task, add_running_task

POLL_TIMEOUT_SECONDS = 600
POLL_INTERVAL_SECONDS = 3
HTTP_TIMEOUT_SECONDS = 60
UPLOAD_TIMEOUT_SECONDS = 120
PART_RETRY_TIMES = 1
PART_RETRY_INTERVAL_SECONDS = 2
MIN_PART_POLL_TIMEOUT_PER_PAGE = 10
MAX_PART_POLL_TIMEOUT = 3600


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


@step_log("pdf_to_md.step_2_plan_split")
def step_2_plan_split(pdf_path_obj: Path) -> tuple[int, list[tuple[int, int]]]:
    total_pages = read_pdf_page_count(pdf_path_obj)
    max_pages, max_total = normalize_split_limits(
        mineru_config.max_pages_per_part, mineru_config.max_total_pages
    )
    if total_pages > max_total:
        raise ValueError(
            f"PDF 页数 {total_pages} 超过上限 {max_total}，请手动拆分后再上传"
        )

    outline_pages = read_pdf_outline_pages(pdf_path_obj)
    parts = plan_pdf_parts(total_pages, outline_pages, max_pages)
    logger.info(
        f"PDF 切分计划：总页数={total_pages}，单片上限={max_pages}，"
        f"片数={len(parts)}，计划={parts}"
    )
    logger.info(f"PDF 切分限制：总页数上限={max_total}")

    n = len(parts)
    for idx, (start, end) in enumerate(parts, start=1):
        if idx == n:
            source = "end"
        else:
            limit_end = min(start + max_pages - 1, total_pages)
            source = "hard" if end == limit_end else "outline"
        logger.info(f"第 {idx}/{n} 片：页 {start}-{end}，切点来源={source}")
    return total_pages, parts


@step_log("pdf_to_md.step_2_upload_and_poll")
def step_2_upload_and_poll(
    pdf_path_obj: Path, timeout_seconds: int = POLL_TIMEOUT_SECONDS
) -> str:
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
        if time.monotonic() - start_time > timeout_seconds:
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
def step_3_download_and_extract(
    zip_url: str, extract_dir_obj: Path, stem: str
) -> Path:
    try:
        response = requests.get(zip_url, timeout=HTTP_TIMEOUT_SECONDS)
    except requests.RequestException as exc:
        raise RuntimeError(f"下载 MinerU 解析结果失败：{exc}") from exc
    if response.status_code != 200:
        raise RuntimeError(f"下载 MinerU 解析结果失败，状态码：{response.status_code}")

    extract_dir_obj = Path(extract_dir_obj)
    extract_dir_obj.parent.mkdir(parents=True, exist_ok=True)
    zip_path = extract_dir_obj.parent / f"{stem}_result.zip"
    zip_path.write_bytes(response.content)

    if extract_dir_obj.exists():
        if extract_dir_obj.is_dir():
            shutil.rmtree(extract_dir_obj)
        else:
            extract_dir_obj.unlink()
    extract_dir_obj.mkdir(parents=True, exist_ok=True)

    try:
        shutil.unpack_archive(zip_path, extract_dir_obj)
    except Exception as exc:
        raise RuntimeError(f"解压 MinerU 结果失败：{exc}") from exc

    target_md = locate_markdown_file(extract_dir_obj, stem)
    final_md_path = extract_dir_obj / f"{stem}.md"
    if target_md.resolve() != final_md_path.resolve():
        if final_md_path.exists():
            final_md_path.unlink()
        target_md.rename(final_md_path)
    final_md_path = final_md_path.resolve()
    logger.info(f"MinerU 结果解压并选定 Markdown：{final_md_path}")
    return final_md_path


@step_log("pdf_to_md.split_pdf_parts_step")
def split_pdf_parts_step(
    pdf_path_obj: Path, parts, parts_dir: Path
) -> list[Path]:
    part_pdfs = split_pdf_parts(pdf_path_obj, parts, parts_dir)
    n = len(parts)
    for idx, (part_pdf, (start, end)) in enumerate(
        zip(part_pdfs, parts), start=1
    ):
        logger.info(
            f"生成分片 PDF：第 {idx}/{n} 片，页 {start}-{end}，文件={part_pdf.name}"
        )
    return part_pdfs


@step_log("pdf_to_md.parse_parts_step")
def parse_parts_step(part_pdfs, parts, parts_dir: Path) -> list[Path]:
    part_md_paths: list[Path] = []
    n = len(part_pdfs)
    max_attempts = 1 + PART_RETRY_TIMES

    for idx, (part_pdf, (start, end)) in enumerate(
        zip(part_pdfs, parts), start=1
    ):
        start_time = time.monotonic()
        page_count = end - start + 1
        per_part_timeout = min(
            max(
                POLL_TIMEOUT_SECONDS,
                page_count * MIN_PART_POLL_TIMEOUT_PER_PAGE,
            ),
            MAX_PART_POLL_TIMEOUT,
        )
        extract_dir = Path(parts_dir) / f"part_{idx:02d}"
        md_path = None

        for attempt in range(1, max_attempts + 1):
            try:
                zip_url = step_2_upload_and_poll(
                    part_pdf, timeout_seconds=per_part_timeout
                )
                md_path = step_3_download_and_extract(
                    zip_url, extract_dir, part_pdf.stem
                )
                break
            except Exception as exc:
                if attempt >= max_attempts:
                    raise RuntimeError(
                        f"第 {idx}/{n} 片 PDF 解析失败：{exc}"
                    ) from exc
                logger.warning(
                    f"第 {idx}/{n} 片解析失败，第 {attempt} 次，准备重试：{exc}"
                )
                if PART_RETRY_INTERVAL_SECONDS > 0:
                    time.sleep(PART_RETRY_INTERVAL_SECONDS)

        cost = time.monotonic() - start_time
        logger.info(
            f"第 {idx}/{n} 片解析完成：页 {start}-{end}，耗时 {cost:.1f}s，md={md_path}"
        )
        part_md_paths.append(md_path)
    return part_md_paths


@step_log("pdf_to_md.merge_parts_step")
def merge_parts_step(part_md_paths, target_dir: Path, stem: str) -> Path:
    summary = merge_part_outputs(part_md_paths, target_dir, stem)
    logger.info(
        f"分片结果合并完成：片数={summary['part_count']}，"
        f"字符数={summary['total_chars']}，图片数={summary['image_count']}，"
        f"重名改写={summary['renamed_count']}，去重={summary['dedup_count']}，"
        f"md={summary['md_path']}"
    )
    return Path(summary["md_path"])


@step_log("pdf_to_md.step_3_parse_and_merge")
def step_3_parse_and_merge(
    pdf_path_obj: Path,
    local_dir_obj: Path,
    stem: str,
    parts,
    total_pages: int,
) -> Path:
    if len(parts) == 1:
        max_pages, _ = normalize_split_limits(
            mineru_config.max_pages_per_part, mineru_config.max_total_pages
        )
        logger.info(f"PDF 共 {total_pages} 页 ≤ 单片上限 {max_pages}，无需切分")
        zip_url = step_2_upload_and_poll(pdf_path_obj)
        return step_3_download_and_extract(zip_url, local_dir_obj / stem, stem)

    target_dir = local_dir_obj / stem
    parts_dir = target_dir / "parts"
    part_pdfs = split_pdf_parts_step(pdf_path_obj, parts, parts_dir)
    part_md_paths = parse_parts_step(part_pdfs, parts, parts_dir)
    return merge_parts_step(part_md_paths, target_dir, stem)


@node_log("node_pdf_to_md")
def node_pdf_to_md(state: ImportGraphState) -> ImportGraphState:
    # TODO 1. 登记运行中任务
    task_id = state.get("task_id", "")
    add_running_task(task_id, "node_pdf_to_md")

    # TODO 2. 校验 PDF 与输出目录
    pdf_path_obj, local_dir_obj = step_1_validate_and_get_data(state)

    # TODO 3. 读取页数/顶层书签并生成切分计划
    total_pages, parts = step_2_plan_split(pdf_path_obj)

    # TODO 4. 单次解析或（切分 → 逐片解析 → 合并）
    md_path_obj = step_3_parse_and_merge(
        pdf_path_obj, local_dir_obj, pdf_path_obj.stem, parts, total_pages
    )

    # TODO 5. 写回 state（md_path 必须是 str）
    state["md_path"] = str(md_path_obj)

    # TODO 6. 登记已完成任务
    add_done_task(task_id, "node_pdf_to_md")
    logger.info(f"[{task_id}] PDF 转 Markdown 完成：{state['md_path']}")

    # TODO 7. 返回 state
    return state
