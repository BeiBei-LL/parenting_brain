def escape_milvus_string(value: str) -> str:
    """转义 Milvus 过滤表达式中的字符串值。"""
    if value is None:
        return ""
    text = str(value)
    text = text.replace("\\", "\\\\").replace('"', '\\"')
    return text.replace("\r", " ").replace("\n", " ").replace("\t", " ")
