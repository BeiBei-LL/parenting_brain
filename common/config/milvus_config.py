from dataclasses import dataclass
import os


@dataclass
class MilvusConfig:
    milvus_url: str
    chunks_collection: str
    docs_collection: str


milvus_config = MilvusConfig(
    milvus_url=os.getenv("MILVUS_URL", ""),
    chunks_collection=os.getenv("CHUNKS_COLLECTION", "parenting_chunks"),
    docs_collection=os.getenv("DOCS_COLLECTION", "parenting_docs"),
)
