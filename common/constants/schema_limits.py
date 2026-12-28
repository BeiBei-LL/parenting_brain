"""Milvus VARCHAR 字段长度上限与截断工具。"""

FIELD_MAX_LENGTHS: dict[str, int] = {
    "chunk_id": 128,
    "content": 65535,
    "title": 1024,
    "parent_title": 1024,
    "file_title": 1024,
    "article_title": 1024,
    "author": 512,
    "content_type": 64,
    "age_group": 64,
    "problem_type": 64,
    "scenario": 4096,
    "source_file": 1024,
    "source_path": 2048,
    "source_url": 2048,
    "doc_id": 1024,
}


def truncate_field(value, field_name: str) -> str:
    text = "" if value is None else str(value)
    max_len = FIELD_MAX_LENGTHS.get(field_name)
    if max_len is None:
        return text
    return text[:max_len]
