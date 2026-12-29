import copy
from typing import TypedDict


class QueryGraphState(TypedDict):
    session_id: str
    original_query: str
    rewritten_query: str
    intent: str
    risk_type: str
    filters: dict
    history: list[dict]
    is_stream: bool
    embedding_chunks: list[dict]
    hyde_embedding_chunks: list[dict]
    web_search_docs: list[dict]
    rrf_chunks: list[dict]
    reranked_docs: list[dict]
    prompt: str
    answer: str
    sources: list[dict]
    image_urls: list[str]


query_graph_default_state: QueryGraphState = {
    "session_id": "",
    "original_query": "",
    "rewritten_query": "",
    "intent": "parenting_qa",
    "risk_type": "",
    "filters": {"age_group": None, "problem_type": None, "content_type": None},
    "history": [],
    "is_stream": False,
    "embedding_chunks": [],
    "hyde_embedding_chunks": [],
    "web_search_docs": [],
    "rrf_chunks": [],
    "reranked_docs": [],
    "prompt": "",
    "answer": "",
    "sources": [],
    "image_urls": [],
}


def create_query_default_state(**overrides) -> QueryGraphState:
    state = copy.deepcopy(query_graph_default_state)
    state.update(overrides)
    return state


def get_query_default_state() -> QueryGraphState:
    return copy.deepcopy(query_graph_default_state)
