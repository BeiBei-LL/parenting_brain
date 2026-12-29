from langgraph.constants import END, START
from langgraph.graph import StateGraph

from processor.query_processor.nodes.node_answer_output import node_answer_output
from processor.query_processor.nodes.node_query_confirm import node_query_confirm
from processor.query_processor.nodes.node_rerank import node_rerank
from processor.query_processor.nodes.node_rrf import node_rrf
from processor.query_processor.nodes.node_search_embedding import node_search_embedding
from processor.query_processor.nodes.node_search_embedding_hyde import (
    node_search_embedding_hyde,
)
from processor.query_processor.nodes.node_web_search_mcp import node_web_search_mcp
from processor.query_processor.state import QueryGraphState


def route_after_confirm(state: QueryGraphState):
    if state.get("answer"):
        return "node_answer_output"
    return [
        "node_search_embedding",
        "node_search_embedding_hyde",
        "node_web_search_mcp",
    ]


builder = StateGraph(state_schema=QueryGraphState)
builder.add_node("node_query_confirm", node_query_confirm)
builder.add_node("node_search_embedding", node_search_embedding)
builder.add_node("node_search_embedding_hyde", node_search_embedding_hyde)
builder.add_node("node_web_search_mcp", node_web_search_mcp)
builder.add_node("node_rrf", node_rrf)
builder.add_node("node_rerank", node_rerank)
builder.add_node("node_answer_output", node_answer_output)

builder.add_edge(START, "node_query_confirm")
builder.add_conditional_edges(
    "node_query_confirm",
    route_after_confirm,
    {
        "node_answer_output": "node_answer_output",
        "node_search_embedding": "node_search_embedding",
        "node_search_embedding_hyde": "node_search_embedding_hyde",
        "node_web_search_mcp": "node_web_search_mcp",
    },
)
builder.add_edge("node_search_embedding", "node_rrf")
builder.add_edge("node_search_embedding_hyde", "node_rrf")
builder.add_edge("node_web_search_mcp", "node_rrf")
builder.add_edge("node_rrf", "node_rerank")
builder.add_edge("node_rerank", "node_answer_output")
builder.add_edge("node_answer_output", END)

query_app = builder.compile()
