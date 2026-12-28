import json
from pathlib import Path
import re
from typing import Any

from langchain_text_splitters import RecursiveCharacterTextSplitter

from common.logging.logger import logger, node_log, step_log
from processor.import_processor.state import ImportGraphState
from utils.task_utils import add_done_task, add_running_task

CHUNK_MAX_SIZE = 1000
CHUNK_SIZE = 600
CHUNK_OVERLAP = 50
CHUNK_MIN = 400


@step_log("document_split.step_1_validate_get_data")
def step_1_validate_get_data(state):
    md_content = state.get("md_content") or ""
    md_path_raw = str(state.get("md_path") or "").strip()
    file_title = str(state.get("file_title") or "").strip()

    if not md_content:
        if not md_path_raw:
            raise ValueError("md_content 为空且 md_path 为空")
        md_path_obj = Path(md_path_raw)
        if not md_path_obj.is_file():
            raise ValueError(f"md_content 为空且 Markdown 文件不存在：{md_path_obj}")
        md_content = md_path_obj.read_text(encoding="utf-8")
        state["md_content"] = md_content

    if not md_path_raw:
        raise ValueError("md_path 为空，无法备份切片 JSON")
    md_path_obj = Path(md_path_raw)

    if not file_title:
        file_title = md_path_obj.stem
        state["file_title"] = file_title

    md_content = md_content.replace("\r\n", "\n").replace("\r", "\n")
    return md_content, file_title, md_path_obj


@step_log("document_split.step_2_split_document_by_title")
def step_2_split_document_by_title(md_content: str, file_title: str):
    chunks: list[dict[str, Any]] = []
    current_title: str | None = None
    current_content_lines: list[str] = []
    orphan_lines: list[str] = []
    is_code = False
    heading_stack: list[str | None] = []
    title_pattern = re.compile(r"^#{1,6}\s.+")

    for line in md_content.splitlines():
        line_strip = line.strip()
        if not line_strip:
            continue

        if line_strip.startswith("```") or line_strip.startswith("~~~"):
            is_code = not is_code
            if not current_title:
                orphan_lines.append(line_strip)
            else:
                current_content_lines.append(line_strip)
            continue

        if is_code:
            if not current_title:
                orphan_lines.append(line_strip)
            else:
                current_content_lines.append(line_strip)
            continue

        if title_pattern.match(line_strip):
            if current_title and current_content_lines:
                if orphan_lines:
                    current_content_lines = orphan_lines + current_content_lines
                    orphan_lines = []
                full_content = current_title + "\n" + "\n".join(current_content_lines)
                chunks.append(
                    {
                        "file_title": file_title,
                        "title": current_title,
                        "content": full_content,
                    }
                )
                current_content_lines = []

            heading_level = len(line_strip) - len(line_strip.lstrip("#"))
            while len(heading_stack) < heading_level:
                heading_stack.append(None)
            heading_stack = heading_stack[:heading_level]
            heading_stack[heading_level - 1] = line_strip
            current_title = "_".join(h for h in heading_stack if h)
            continue

        if not current_title:
            orphan_lines.append(line)
        else:
            current_content_lines.append(line)

    if current_title and (current_content_lines or orphan_lines):
        if orphan_lines:
            current_content_lines = orphan_lines + current_content_lines
            orphan_lines = []
        full_content = current_title + "\n" + "\n".join(current_content_lines)
        chunks.append(
            {
                "title": current_title,
                "content": full_content,
                "file_title": file_title,
            }
        )
    elif not current_title and orphan_lines:
        chunks.append(
            {
                "title": file_title,
                "content": "\n".join(orphan_lines),
                "file_title": file_title,
            }
        )

    if not chunks:
        raise ValueError("文档未切出任何切片")
    logger.info(f"按标题切分完成，共 {len(chunks)} 块")
    return chunks


@step_log("document_split._split_chunk_content")
def _split_chunk_content(chunk: dict[str, Any]) -> list[dict[str, Any]]:
    content = chunk.get("content") or ""
    title = chunk.get("title") or ""
    prefix = title + "\n"
    real_content = content[len(prefix):] if content.startswith(prefix) else content

    available_size = max(CHUNK_SIZE - len(prefix), 100)
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=available_size,
        chunk_overlap=min(CHUNK_OVERLAP, available_size // 2),
        separators=["\n\n", "\n", "。", "！", "？", "；", "，", " "],
    )
    texts = splitter.split_text(real_content)
    if not texts:
        texts = [real_content]

    sub_chunks = []
    for index, text in enumerate(texts, start=1):
        sub_chunks.append(
            {
                "file_title": chunk.get("file_title"),
                "parent_title": title,
                "part": index,
                "title": f"{title}_{index}",
                "content": prefix + text,
            }
        )
    return sub_chunks


@step_log("document_split._merge_chunk_content")
def _merge_chunk_content(refine_chunks: list[dict[str, Any]]):
    merged_chunks: list[dict[str, Any]] = []
    base_chunk = None

    for next_chunk in refine_chunks:
        if base_chunk is None:
            base_chunk = next_chunk
            continue

        base_content = base_chunk.get("content") or ""
        base_parent = base_chunk.get("parent_title") or base_chunk.get("title") or ""
        next_parent = next_chunk.get("parent_title") or next_chunk.get("title") or ""
        next_content = next_chunk.get("content") or ""
        next_prefix = next_parent + "\n" if next_parent else ""
        next_cleared = (
            next_content[len(next_prefix):]
            if next_prefix and next_content.startswith(next_prefix)
            else next_content
        )
        merged_content = base_content + "\n" + next_cleared

        can_merge = (
            len(base_content) < CHUNK_MIN
            and bool(base_parent)
            and base_parent == next_parent
            and len(merged_content) <= CHUNK_MAX_SIZE
        )
        if can_merge:
            base_chunk["content"] = merged_content
        else:
            merged_chunks.append(base_chunk)
            base_chunk = next_chunk

    if base_chunk is not None:
        merged_chunks.append(base_chunk)

    logger.info(f"短块合并完成，合并后 {len(merged_chunks)} 块")
    return merged_chunks


@step_log("document_split.step_3_refine_split_and_merge_chunks")
def step_3_refine_split_and_merge_chunks(chunks):
    refine_chunks = []
    for chunk in chunks:
        if len(chunk.get("content") or "") > CHUNK_SIZE:
            refine_chunks.extend(_split_chunk_content(chunk))
        else:
            refine_chunks.append(chunk)
    logger.info(f"超长切片细切完成，共 {len(refine_chunks)} 块")
    return _merge_chunk_content(refine_chunks)


@step_log("document_split.step_4_padding_chunks_metadata")
def step_4_padding_chunks_metadata(chunks):
    for chunk in chunks:
        if not chunk.get("parent_title"):
            chunk["parent_title"] = chunk.get("title") or ""
        if not chunk.get("part"):
            chunk["part"] = 1
    logger.info("切片 parent_title / part 补齐完成")


@step_log("document_split.step_5_assign_chunk_ids_and_backup")
def step_5_assign_chunk_ids_and_backup(chunks, md_path, file_title):
    for seq, chunk in enumerate(chunks):
        chunk["file_title"] = file_title
        chunk["chunk_id"] = f"{file_title}#{seq:04d}"

    backup_path = md_path.with_name(md_path.stem + ".json")
    backup_path.write_text(
        json.dumps(chunks, ensure_ascii=False, indent=4), encoding="utf-8"
    )
    logger.info(f"切片 JSON 已备份：{backup_path}")


@node_log("node_document_split")
def node_document_split(state: ImportGraphState) -> ImportGraphState:
    # TODO 1. 登记运行中任务
    task_id = state.get("task_id", "")
    add_running_task(task_id, "node_document_split")

    # TODO 2. 校验并获取 Markdown 内容
    md_content, file_title, md_path = step_1_validate_get_data(state)

    # TODO 3. 按标题栈语义切分
    chunks = step_2_split_document_by_title(md_content, file_title)

    # TODO 4. 超长细切与短块合并
    chunks = step_3_refine_split_and_merge_chunks(chunks)
    step_4_padding_chunks_metadata(chunks)

    # TODO 5. 生成 chunk_id 并备份 JSON
    step_5_assign_chunk_ids_and_backup(chunks, md_path, file_title)

    # TODO 6. 写回 state
    state["chunks"] = chunks

    # TODO 7. 登记已完成任务并返回
    add_done_task(task_id, "node_document_split")
    logger.info(f"[{task_id}] 文档切分完成，共 {len(chunks)} 个切片")
    return state
