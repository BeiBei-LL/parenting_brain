import hashlib
import re
import shutil
from pathlib import Path
from typing import Sequence

from pypdf import PdfReader, PdfWriter

from common.logging.logger import logger

MINERU_HARD_PAGE_LIMIT = 200
DEFAULT_MAX_PAGES_PER_PART = 200
DEFAULT_MAX_TOTAL_PAGES = 2000
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"}


def normalize_split_limits(max_pages_per_part, max_total_pages) -> tuple[int, int]:
    page_limit = DEFAULT_MAX_PAGES_PER_PART
    if isinstance(max_pages_per_part, int) and not isinstance(
        max_pages_per_part, bool
    ):
        if max_pages_per_part > 0:
            page_limit = min(max_pages_per_part, MINERU_HARD_PAGE_LIMIT)

    total_limit = DEFAULT_MAX_TOTAL_PAGES
    if isinstance(max_total_pages, int) and not isinstance(max_total_pages, bool):
        if max_total_pages > 0:
            total_limit = max_total_pages
    return page_limit, total_limit


def read_pdf_page_count(pdf_path: Path) -> int:
    try:
        reader = PdfReader(str(pdf_path))
        count = len(reader.pages)
    except Exception as exc:
        logger.opt(exception=True).error(f"读取 PDF 失败：{exc}")
        raise RuntimeError(f"读取 PDF 失败：{exc}") from exc
    if count == 0:
        raise ValueError("PDF 页数为 0")
    return count


def read_pdf_outline_pages(pdf_path: Path) -> list[int]:
    try:
        reader = PdfReader(str(pdf_path))
        total_pages = len(reader.pages)
        outline = reader.outline or []
        pages = set()
        for item in outline:
            if isinstance(item, list):
                continue
            try:
                page_no = reader.get_destination_page_number(item) + 1
            except Exception:
                continue
            if 1 <= page_no <= total_pages:
                pages.add(page_no)
        return sorted(pages)
    except Exception as exc:
        logger.opt(exception=True).warning(
            f"读取 PDF 顶层书签失败，退化为硬切：{exc}"
        )
        return []


def plan_pdf_parts(
    total_pages: int,
    outline_pages: Sequence[int],
    max_pages: int,
) -> list[tuple[int, int]]:
    if (
        not isinstance(total_pages, int)
        or not isinstance(max_pages, int)
        or total_pages < 1
        or max_pages < 1
    ):
        raise ValueError("total_pages 与 max_pages 必须 >= 1")

    if total_pages <= max_pages:
        return [(1, total_pages)]

    candidates = sorted(
        {
            page
            for page in (outline_pages or [])
            if isinstance(page, int) and 1 <= page <= total_pages
        }
    )
    parts: list[tuple[int, int]] = []
    start = 1
    while start <= total_pages:
        limit_end = min(start + max_pages - 1, total_pages)
        if limit_end == total_pages:
            parts.append((start, total_pages))
            break
        in_range = [page for page in candidates if start < page <= limit_end]
        next_start = max(in_range) if in_range else limit_end + 1
        if next_start <= start:
            raise ValueError("切分计划无法推进")
        parts.append((start, next_start - 1))
        start = next_start
    return parts


def split_pdf_parts(
    pdf_path: Path,
    parts: Sequence[tuple[int, int]],
    output_dir: Path,
) -> list[Path]:
    output_dir = Path(output_dir)
    try:
        if output_dir.exists():
            if output_dir.is_dir():
                shutil.rmtree(output_dir)
            else:
                output_dir.unlink()
        output_dir.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        raise RuntimeError(f"拆分 PDF 失败：{exc}") from exc

    try:
        reader = PdfReader(str(pdf_path))
    except Exception as exc:
        raise RuntimeError(f"拆分 PDF 失败：{exc}") from exc

    result: list[Path] = []
    n = len(parts)
    for idx, (start, end) in enumerate(parts, start=1):
        try:
            start_int = int(start)
            end_int = int(end)
            if start_int < 1 or end_int < start_int or end_int > len(reader.pages):
                raise ValueError(f"页范围非法：{start}-{end}")
            writer = PdfWriter()
            for page_no in range(start_int - 1, end_int):
                writer.add_page(reader.pages[page_no])
            out = output_dir / f"part_{idx:02d}.pdf"
            with open(out, "wb") as file_obj:
                writer.write(file_obj)
            actual_pages = read_pdf_page_count(out)
            expected_pages = end_int - start_int + 1
            if actual_pages != expected_pages:
                raise RuntimeError(
                    f"页数校验失败：期望 {expected_pages}，实际 {actual_pages}"
                )
            result.append(out)
        except Exception as exc:
            raise RuntimeError(
                f"拆分 PDF 第 {idx}/{n} 片失败：{exc}"
            ) from exc
    return result


def locate_markdown_file(extract_dir: Path, prefer_stem: str) -> Path:
    extract_dir = Path(extract_dir)
    md_files = sorted(extract_dir.rglob("*.md")) if extract_dir.is_dir() else []
    if not md_files:
        raise RuntimeError(f"解压目录中没有 Markdown 文件：{extract_dir}")

    for md_file in md_files:
        if md_file.stem == prefer_stem:
            return md_file
    for md_file in md_files:
        if md_file.name.lower() == "full.md":
            return md_file
    return md_files[0]


def merge_part_outputs(
    part_md_paths: Sequence[str | Path],
    target_dir: Path,
    stem: str,
) -> dict:
    target_dir = Path(target_dir)
    images_target = target_dir / "images"
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        if images_target.exists():
            if images_target.is_dir():
                shutil.rmtree(images_target)
            else:
                images_target.unlink()
        for old_file in (target_dir / f"{stem}.md", target_dir / f"{stem}_new.md"):
            if old_file.exists():
                if old_file.is_dir():
                    shutil.rmtree(old_file)
                else:
                    old_file.unlink()
    except Exception as exc:
        raise RuntimeError(f"合并分片结果失败：{exc}") from exc

    used: dict[str, str] = {}
    merged_texts: list[str] = []
    renamed_count = 0
    dedup_count = 0
    image_count = 0
    md_paths = list(part_md_paths or [])

    for part_index, raw_md_path in enumerate(md_paths, start=1):
        md_path = Path(raw_md_path)
        if not md_path.is_file():
            raise RuntimeError(f"合并分片 Markdown 失败：{md_path} 不存在")
        try:
            text = md_path.read_text(encoding="utf-8")
        except Exception as exc:
            raise RuntimeError(
                f"合并分片 Markdown 失败：{md_path}，{exc}"
            ) from exc

        images_dir = md_path.parent / "images"
        if images_dir.is_dir():
            for image_path in sorted(images_dir.iterdir(), key=lambda item: item.name):
                if not image_path.is_file():
                    continue
                if image_path.suffix.lower() not in IMAGE_EXTENSIONS:
                    logger.warning(f"跳过非图片文件：{image_path.name}")
                    continue

                try:
                    image_bytes = image_path.read_bytes()
                    digest = hashlib.sha256(image_bytes).hexdigest()
                except Exception as exc:
                    raise RuntimeError(f"合并分片结果失败：{exc}") from exc

                name = image_path.name
                if name not in used:
                    final_name = name
                elif used[name] == digest:
                    dedup_count += 1
                    continue
                else:
                    final_name = f"p{part_index:02d}_{name}"
                    renamed_count += 1
                    pattern = re.compile(
                        r"(!\[[^\]]*\]\()([^)]*?" + re.escape(name) + r")(\))"
                    )
                    text = pattern.sub(
                        lambda match, old=name, new=final_name: (
                            match.group(1)
                            + match.group(2).replace(old, new)
                            + match.group(3)
                        ),
                        text,
                    )

                try:
                    images_target.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(image_path, images_target / final_name)
                except Exception as exc:
                    raise RuntimeError(f"合并分片结果失败：{exc}") from exc
                used[final_name] = digest
                image_count += 1

        merged_texts.append(text.strip())

    merged = "\n\n".join(text for text in merged_texts if text)
    final_md = target_dir / f"{stem}.md"
    try:
        final_md.write_text(merged, encoding="utf-8", newline="\n")
    except Exception as exc:
        raise RuntimeError(f"合并分片结果失败：{exc}") from exc

    return {
        "md_path": str(final_md.resolve()),
        "part_count": len(md_paths),
        "total_chars": len(merged),
        "image_count": image_count,
        "renamed_count": renamed_count,
        "dedup_count": dedup_count,
    }
