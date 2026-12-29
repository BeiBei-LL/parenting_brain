"""只读内容浏览链路常量。"""

DOC_LIST_OUTPUT_FIELDS = (
    "doc_id",
    "article_title",
    "author",
    "content_type",
    "age_group",
    "problem_type",
    "scenario",
    "source_file",
    "source_path",
    "chunk_count",
)
DOC_DETAIL_OUTPUT_FIELDS = DOC_LIST_OUTPUT_FIELDS + ("source_url",)
DOC_CHUNK_OUTPUT_FIELDS = ("chunk_id", "title", "parent_title", "part", "content")
DOC_KEYWORD_FIELDS = ("article_title", "scenario", "author", "source_file")
DOC_QUERY_LIMIT = 16384
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100
