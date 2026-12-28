import math


def normalize_sparse_vector(sparse_vec):
    """对稀疏向量做 L2 归一化；空向量或零向量原样返回。"""
    if not sparse_vec:
        return sparse_vec or {}

    values = [float(v) for v in sparse_vec.values()]
    norm = math.sqrt(sum(v * v for v in values))
    if norm < 1e-9:
        return {k: float(v) for k, v in sparse_vec.items()}
    return {k: float(v) / norm for k, v in zip(sparse_vec.keys(), values)}
