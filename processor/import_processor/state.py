import copy
from typing import TypedDict


class ImportGraphState(TypedDict):
    task_id: str
    is_pdf_read_enabled: bool
    is_md_read_enabled: bool
    local_dir: str
    local_file_path: str
    file_title: str
    pdf_path: str
    md_path: str
    md_content: str
    chunks: list[dict]
    doc_metadata: dict
    embeddings_content: list[dict]
    source_file: str
    source_path: str


_DEFAULT_STATE: ImportGraphState = {
    "task_id": "",
    "is_pdf_read_enabled": False,
    "is_md_read_enabled": False,
    "local_dir": "",
    "local_file_path": "",
    "file_title": "",
    "pdf_path": "",
    "md_path": "",
    "md_content": "",
    "chunks": [],
    "doc_metadata": {},
    "embeddings_content": [],
    "source_file": "",
    "source_path": "",
}


def get_default_state() -> ImportGraphState:
    return copy.deepcopy(_DEFAULT_STATE)


def create_import_default_state(**overrides) -> ImportGraphState:
    state = copy.deepcopy(_DEFAULT_STATE)
    state.update(overrides)
    return state
