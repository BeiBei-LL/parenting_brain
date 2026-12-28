import base64
from mimetypes import guess_type
import re
from pathlib import Path

from langchain_core.messages import HumanMessage
from langchain_core.output_parsers import StrOutputParser
from minio.deleteobjects import DeleteObject

from common.config.lm_config import lm_config
from common.config.minio_config import minio_config
from common.logging.logger import logger, node_log, step_log
from processor.import_processor.state import ImportGraphState
from utils.clients.minio_utils import get_minio_client
from utils.lm.lm_utils import get_llm_client
from utils.load_prompt import load_prompt
from utils.task_utils import add_done_task, add_running_task

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"}


def is_supported_image(filename: str) -> bool:
    return Path(filename).suffix.lower() in IMAGE_EXTENSIONS


def _normalized_img_dir() -> str:
    return (minio_config.minio_img_dir or "/images").strip("/") or "images"


def _build_minio_url(object_name: str) -> str:
    raw_endpoint = (minio_config.endpoint or "").strip().rstrip("/")
    if "://" in raw_endpoint:
        raw_endpoint = raw_endpoint.split("://", 1)[1]
    scheme = "https" if minio_config.minio_secure else "http"
    bucket = minio_config.bucket_name.strip("/")
    return f"{scheme}://{raw_endpoint}/{bucket}/{object_name.lstrip('/')}"


@step_log("md_img.step_1_validate_and_get_data")
def step_1_validate_and_get_data(state):
    md_path = state.get("md_path")
    if not md_path:
        raise ValueError("md_path 为空")
    md_path_obj = Path(md_path)
    if not md_path_obj.is_file():
        raise FileNotFoundError(f"Markdown 文件不存在：{md_path_obj}")

    md_content = md_path_obj.read_text(encoding="utf-8")
    state["md_content"] = md_content
    if not state.get("file_title"):
        state["file_title"] = md_path_obj.stem
    images_dir_obj = md_path_obj.parent / "images"
    return md_content, md_path_obj, images_dir_obj


@step_log("md_img.step_2_scan_images")
def step_2_scan_images(md_content, images_dir_obj):
    image_info_list = []
    for image_file_path in sorted(images_dir_obj.iterdir()):
        if not image_file_path.is_file():
            continue
        image_name = image_file_path.name
        if not is_supported_image(image_name):
            logger.warning(f"跳过非图片文件：{image_name}")
            continue

        pattern = re.compile(
            r"!\[.*?\]\(.*?" + re.escape(image_name) + r".*?\)"
        )
        match = pattern.search(md_content)
        if not match:
            logger.warning(f"图片未被 Markdown 引用，跳过：{image_name}")
            continue

        pre_content = md_content[max(0, match.start() - 100): match.start()]
        post_content = md_content[match.end(): match.end() + 100]
        image_info_list.append(
            (image_name, str(image_file_path.resolve()), (pre_content, post_content))
        )

    logger.info(f"Markdown 图片扫描完成，命中引用 {len(image_info_list)} 张")
    return image_info_list


@step_log("md_img.step_3_image_summary")
def step_3_image_summary(image_info_list, file_title):
    if not lm_config.vl_model:
        raise ValueError("VL_MODEL 配置缺失，无法生成图片摘要")

    vl_model = get_llm_client(model=lm_config.vl_model)
    image_summary_dict = {}

    for image_name, image_path, image_content in image_info_list:
        try:
            prompt_text = load_prompt(
                "image_summary",
                root_folder=file_title,
                image_content=image_content,
            )
            image_bytes = Path(image_path).read_bytes()
            image_data = base64.b64encode(image_bytes).decode("utf-8")
            mime = guess_type(image_name)[0] or "image/png"
            message = HumanMessage(
                content=[
                    {"type": "text", "text": prompt_text},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{mime};base64,{image_data}"},
                    },
                ]
            )
            chain = vl_model | StrOutputParser()
            raw_summary = chain.invoke([message])
            summary = " ".join(str(raw_summary or "").split())[:100]
            if not summary:
                logger.warning(f"图片摘要为空，跳过：{image_name}")
                continue
            image_summary_dict[image_name] = summary
            logger.info(f"完成:{image_name}的视觉识别，摘要长度={len(summary)}")
        except Exception as exc:
            logger.opt(exception=True).warning(f"图片 {image_name} 视觉识别失败，跳过：{exc}")

    return image_summary_dict


@step_log("md_img.step_4_upload_images_get_url")
def step_4_upload_images_get_url(image_info_list, file_title):
    minio_client = get_minio_client()
    img_dir = _normalized_img_dir()
    prefix = f"{img_dir}/{file_title}/"

    objects = list(
        minio_client.list_objects(
            bucket_name=minio_config.bucket_name,
            prefix=prefix,
            recursive=True,
        )
    )
    if objects:
        delete_objects = [DeleteObject(obj.object_name) for obj in objects]
        errors = minio_client.remove_objects(
            bucket_name=minio_config.bucket_name,
            delete_object_list=delete_objects,
        )
        for error in errors:
            logger.error(f"删除 MinIO 旧图片失败：{error}")
        logger.info(f"已清理 MinIO 旧图片前缀：{prefix}")

    image_url_dict = {}
    for image_name, image_path, _ in image_info_list:
        object_name = f"{img_dir}/{file_title}/{image_name}"
        try:
            content_type = guess_type(image_name)[0] or "application/octet-stream"
            minio_client.fput_object(
                bucket_name=minio_config.bucket_name,
                object_name=object_name,
                file_path=image_path,
                content_type=content_type,
            )
            image_url_dict[image_name] = _build_minio_url(object_name)
            logger.info(f"图片上传 MinIO 成功：{object_name}")
        except Exception as exc:
            logger.opt(exception=True).warning(f"图片 {image_name} 上传 MinIO 失败，跳过：{exc}")

    return image_url_dict


@step_log("md_img.step_5_md_content_image_replace")
def step_5_md_content_image_replace(md_content, image_summary_dict, image_url_dict):
    for image_name, summary in image_summary_dict.items():
        image_url = image_url_dict.get(image_name)
        pattern = re.compile(
            r"!\[.*?\]\((.*?" + re.escape(image_name) + r".*?)\)"
        )

        def _replace(match, _summary=summary, _url=image_url):
            if _url:
                return f"![{_summary}]({_url})"
            return f"![{_summary}]({match.group(1)})"

        md_content = pattern.sub(_replace, md_content)
        logger.info(f"Markdown 图片替换完成：{image_name}")
    return md_content


@step_log("md_img.step_6_backup_new_md_content")
def step_6_backup_new_md_content(md_content_new, md_path_obj):
    new_md_path_obj = md_path_obj.with_name(md_path_obj.stem + "_new.md")
    new_md_path_obj.write_text(md_content_new, encoding="utf-8")
    logger.info(f"图片摘要后的 Markdown 已备份：{new_md_path_obj}")
    return str(new_md_path_obj)


@node_log("node_md_img")
def node_md_img(state: ImportGraphState) -> ImportGraphState:
    # TODO 1. 登记运行中任务
    task_id = state.get("task_id", "")
    add_running_task(task_id, "node_md_img")

    # TODO 2. 校验 md_path 并读取内容
    md_content, md_path_obj, images_dir_obj = step_1_validate_and_get_data(state)

    # TODO 3. 无图片/无引用时短路返回
    if not images_dir_obj.is_dir() or not any(images_dir_obj.iterdir()):
        logger.info(f"Markdown 无图片，跳过图片摘要：{md_path_obj}")
        add_done_task(task_id, "node_md_img")
        return state

    image_info_list = step_2_scan_images(md_content, images_dir_obj)
    if not image_info_list:
        add_done_task(task_id, "node_md_img")
        return state

    # TODO 4. 调用 VLM 生成图片摘要
    file_title = state.get("file_title", "")
    summary_map = step_3_image_summary(image_info_list, file_title)
    if not summary_map:
        add_done_task(task_id, "node_md_img")
        return state

    # TODO 5. 上传图片到 MinIO 并替换 Markdown 中链接
    url_map = step_4_upload_images_get_url(image_info_list, file_title)
    md_content_new = step_5_md_content_image_replace(
        md_content, summary_map, url_map
    )

    # TODO 6. 备份新 Markdown 并写回 state
    new_md_path = step_6_backup_new_md_content(md_content_new, md_path_obj)
    state["md_path"] = new_md_path
    state["md_content"] = md_content_new

    # TODO 7. 登记已完成任务并返回
    add_done_task(task_id, "node_md_img")
    return state
