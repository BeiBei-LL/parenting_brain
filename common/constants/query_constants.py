"""检索问答链路常量。"""

RETRIEVAL_TOP_K = 10
HYBRID_WEIGHTS = (0.5, 0.5)

CHUNK_OUTPUT_FIELDS = (
    "chunk_id",
    "content",
    "title",
    "parent_title",
    "part",
    "file_title",
    "article_title",
    "author",
    "content_type",
    "age_group",
    "problem_type",
    "scenario",
    "source_file",
    "source_path",
    "source_url",
)

RRF_K = 60
RRF_LIMIT = 10
RRF_WEIGHTS_HYBRID_HYDE = (0.5, 0.5)
RRF_WEIGHTS_WITH_WEB = (0.45, 0.45, 0.10)

RERANK_MAX_TOPK = 10
RERANK_MIN_TOPK = 1
RERANK_GAP_ABS = 0.5
RERANK_GAP_RATIO = 0.25
RERANK_MAX_INPUT_TOKENS = 512
RERANK_SUMMARY_CHAR_RATIO = 1.3
RERANK_MIN_SUMMARY_CHARS = 50
RERANK_FALLBACK_TOPK = 5

HISTORY_LIMIT = 10
HISTORY_API_LIMIT = 50
MAX_SOURCES = 5

INTENTS = ("parenting_qa", "out_of_scope", "high_risk")
RISK_TYPES = ("self_harm", "abuse", "sexual_abuse", "medical_emergency", "other")
