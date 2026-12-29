import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import asyncio
import csv
import math
import time
from typing import Any

from langchain_core.embeddings import Embeddings
from langchain_openai import ChatOpenAI
from ragas import EvaluationDataset, SingleTurnSample, aevaluate
from ragas.embeddings import LangchainEmbeddingsWrapper
from ragas.llms import LangchainLLMWrapper
from ragas.metrics import (
    answer_correctness,
    answer_relevancy,
    context_precision,
    context_recall,
    faithfulness,
)

from common.config.lm_config import lm_config
from common.logging.logger import logger
from processor.query_processor.main_graph import query_app
from processor.query_processor.state import create_query_default_state
from utils.lm.embedding_utils import generate_embeddings

BASE_DIR = Path(__file__).resolve().parent
INPUT_PATH = BASE_DIR / "qa.csv"
OUTPUT_PATH = BASE_DIR / "qa_result.csv"

METRIC_NAMES = (
    "faithfulness",
    "answer_relevancy",
    "context_precision",
    "context_recall",
    "answer_correctness",
)
OUTPUT_FIELDS = [
    "question",
    "context",
    "answer",
    "ground_truth",
    *METRIC_NAMES,
]


class BgeM3Embeddings(Embeddings):
    """将项目 BGE-M3 生成接口适配为 Ragas/LangChain Embeddings。"""

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """批量生成文档稠密向量，供 Ragas 的 embedding 类指标使用。"""
        if not texts:
            return []
        result = generate_embeddings(list(texts))
        return result["dense"]

    def embed_query(self, text: str) -> list[float]:
        """生成单条查询的稠密向量。"""
        result = generate_embeddings([text])
        return result["dense"][0]


def build_ragas_llm() -> LangchainLLMWrapper:
    """基于项目 lm_config 构造 Ragas 评测用 LLM，避免硬编码配置。"""
    chat = ChatOpenAI(
        model=lm_config.llm_model,
        api_key=lm_config.api_key,
        base_url=lm_config.base_url,
        temperature=0,
        extra_body={"enable_thinking": False},
    )
    return LangchainLLMWrapper(chat)


def build_ragas_embeddings() -> LangchainEmbeddingsWrapper:
    """构造基于项目 BGE-M3 的 Ragas Embeddings 包装器。"""
    return LangchainEmbeddingsWrapper(BgeM3Embeddings())


def step_1_read_questions(csv_path: Path = INPUT_PATH) -> list[dict[str, str]]:
    """step_1：读取 qa.csv 的 question 与 ground_truth（utf-8-sig）。"""
    rows: list[dict[str, str]] = []
    with Path(csv_path).open("r", encoding="utf-8-sig", newline="") as file_obj:
        reader = csv.DictReader(file_obj)
        for line_no, row in enumerate(reader, start=2):
            question = (row.get("question") or "").strip()
            ground_truth = (row.get("ground_truth") or "").strip()
            if not question or not ground_truth:
                logger.warning(
                    f"[eval] 跳过第 {line_no} 行：question 或 ground_truth 为空"
                )
                continue
            rows.append(
                {"question": question, "ground_truth": ground_truth}
            )
    return rows


def step_2_run_query(question: str, index: int) -> tuple[str, list[str]]:
    """step_2：直接调用检索图，返回最终答案与重排上下文列表。"""
    init_state = create_query_default_state(
        session_id=f"eval_{index}",
        is_stream=False,
        original_query=question,
    )
    final_state = query_app.invoke(init_state)
    answer = str(final_state.get("answer", "") or "")
    reranked_docs = final_state.get("reranked_docs") or []
    contexts = [
        str(doc.get("text", "") or "")
        for doc in reranked_docs
        if isinstance(doc, dict)
    ]
    return answer, contexts


def _normalize_score(value: Any) -> Any:
    """将指标值转为保留 4 位小数的数值；None/NaN/Inf 返回空值。"""
    if value is None:
        return ""
    try:
        score = float(value)
    except (TypeError, ValueError):
        return ""
    if math.isnan(score) or math.isinf(score):
        return ""
    return round(score, 4)


def _extract_scores(result) -> dict[str, Any]:
    """从 Ragas EvaluationResult 中提取五项指标的首行得分。"""
    scores: dict[str, Any] = {name: "" for name in METRIC_NAMES}
    try:
        df = result.to_pandas()
        if df is None or len(df) == 0:
            return scores
        row = df.iloc[0].to_dict()
        for name in METRIC_NAMES:
            scores[name] = _normalize_score(row.get(name))
    except Exception as exc:
        logger.opt(exception=True).warning(f"[eval] 解析 Ragas 结果失败：{exc}")
    return scores


async def step_3_evaluate_sample(
    question: str,
    answer: str,
    contexts: list[str],
    ground_truth: str,
    ragas_llm: LangchainLLMWrapper,
    ragas_embeddings: LangchainEmbeddingsWrapper,
) -> dict[str, Any]:
    """step_3：对单条样本异步调用 Ragas 计算五项指标，失败返回空值。"""
    if not contexts or not any(context.strip() for context in contexts):
        logger.warning("[eval] context 为空，跳过本条指标计算")
        return {name: "" for name in METRIC_NAMES}

    sample = SingleTurnSample(
        user_input=question,
        response=answer,
        retrieved_contexts=contexts,
        reference=ground_truth,
    )
    dataset = EvaluationDataset(samples=[sample])
    result = await aevaluate(
        dataset=dataset,
        metrics=[
            faithfulness,
            answer_relevancy,
            context_precision,
            context_recall,
            answer_correctness,
        ],
        llm=ragas_llm,
        embeddings=ragas_embeddings,
        raise_exceptions=False,
        show_progress=False,
    )
    return _extract_scores(result)


def step_4_write_row(writer: csv.DictWriter, row: dict[str, Any]) -> None:
    """step_4：按固定列顺序写入一条评估结果。"""
    writer.writerow({field: row.get(field, "") for field in OUTPUT_FIELDS})


async def _run_evaluation_async(
    limit: int | None = None,
    input_path: Path = INPUT_PATH,
    output_path: Path = OUTPUT_PATH,
) -> list[dict[str, Any]]:
    """逐题执行检索与 Ragas 异步评估，并为每题立即写入一行结果 CSV。"""
    questions = step_1_read_questions(input_path)
    if limit is not None:
        questions = questions[: max(limit, 0)]
    logger.info(f"[eval] 待评估问题数：{len(questions)}")

    ragas_llm = build_ragas_llm()
    ragas_embeddings = build_ragas_embeddings()
    summary: list[dict[str, Any]] = []

    with Path(output_path).open(
        "w", encoding="utf-8-sig", newline=""
    ) as file_obj:
        writer = csv.DictWriter(file_obj, fieldnames=OUTPUT_FIELDS)
        writer.writeheader()
        file_obj.flush()

        for index, item in enumerate(questions, start=1):
            question = item["question"]
            ground_truth = item["ground_truth"]
            answer = ""
            contexts: list[str] = []
            scores: dict[str, Any] = {name: "" for name in METRIC_NAMES}
            started = time.perf_counter()

            try:
                answer, contexts = step_2_run_query(question, index)
            except Exception as exc:
                logger.opt(exception=True).error(
                    f"[eval] 第 {index} 题检索图执行失败：{exc}"
                )

            if contexts and any(context.strip() for context in contexts):
                try:
                    scores = await step_3_evaluate_sample(
                        question=question,
                        answer=answer,
                        contexts=contexts,
                        ground_truth=ground_truth,
                        ragas_llm=ragas_llm,
                        ragas_embeddings=ragas_embeddings,
                    )
                except Exception as exc:
                    logger.opt(exception=True).error(
                        f"[eval] 第 {index} 题指标评估失败：{exc}"
                    )
            else:
                logger.warning(
                    f"[eval] 第 {index} 题 context 为空，指标记空"
                )

            elapsed = time.perf_counter() - started
            row = {
                "question": question,
                "context": "\n\n".join(contexts),
                "answer": answer,
                "ground_truth": ground_truth,
                **scores,
            }
            step_4_write_row(writer, row)
            file_obj.flush()

            record = {
                "index": index,
                "question": question,
                "elapsed_seconds": round(elapsed, 2),
                "scores": scores,
            }
            summary.append(record)
            score_text = " ".join(
                f"{name}={scores.get(name, '')}" for name in METRIC_NAMES
            )
            logger.info(
                f"[eval] 第 {index}/{len(questions)} 题完成，"
                f"耗时 {elapsed:.2f}s，{score_text}"
            )

    return summary


def run_evaluation(
    limit: int | None = None,
    input_path: Path = INPUT_PATH,
    output_path: Path = OUTPUT_PATH,
) -> list[dict[str, Any]]:
    """同步入口：在单个事件循环中逐题执行检索与 Ragas 评估。"""
    return asyncio.run(
        _run_evaluation_async(
            limit=limit, input_path=input_path, output_path=output_path
        )
    )


def main() -> None:
    """命令行入口：支持 --limit 先试跑少量问题，默认评估全部。"""
    parser = argparse.ArgumentParser(description="基于 Ragas 的育儿知识库 RAG 评估")
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="仅评估前 N 条问题；不传则评估全部",
    )
    args = parser.parse_args()
    run_evaluation(limit=args.limit)


if __name__ == "__main__":
    main()
