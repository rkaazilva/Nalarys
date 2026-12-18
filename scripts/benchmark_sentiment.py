"""
Reproducible Indonesian Sentiment & Sarcasm Benchmark CLI (Milestone 3).

Usage:
    python scripts/benchmark_sentiment.py
    python scripts/benchmark_sentiment.py --use-llm
    python scripts/benchmark_sentiment.py --json
"""

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from src.nlp.classifiers import IntentClassifier
from src.nlp.sentiment_eval import evaluate_sentiment_records

DEFAULT_DATASET_PATH = BASE_DIR / "data" / "benchmarks" / "indonesian_sarcasm_benchmark.json"


def load_benchmark_samples(dataset_path: Path) -> List[Dict[str, Any]]:
    with open(dataset_path, "r", encoding="utf-8") as f:
        payload = json.load(f)
    if isinstance(payload, list):
        return payload
    return list(payload.get("samples") or [])


def verify_empty_key_fallback(sample_text: str) -> Dict[str, Any]:
    """
    Confirms that when LLM env keys are empty and use_llm=True is requested,
    IntentClassifier falls back cleanly to local rules/sarcasm with method='llm_fallback_local'.
    """
    keys = ["SENTIMENT_LLM_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY", "SENTIMENT_LLM_ENABLED"]
    backup = {k: os.environ.get(k) for k in keys}
    try:
        for k in keys:
            os.environ.pop(k, None)
        clf = IntentClassifier()
        res = clf.classify_sentiment(sample_text, use_llm=True)
        return {
            "passed": res.get("method") == "llm_fallback_local" and res.get("label") in ("positive", "neutral", "negative"),
            "result": res,
        }
    finally:
        for k, val in backup.items():
            if val is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = val


def run_benchmark(dataset_path: Path, use_llm: bool = False) -> Dict[str, Any]:
    samples = load_benchmark_samples(dataset_path)
    records = [
        {
            "comment_id": item.get("id", f"SAMPLE_{idx}"),
            "text_raw": item.get("text", ""),
            "text_clean": item.get("clean_text", ""),
            "ground_truth": item.get("label", ""),
            "post_context": item.get("post_context"),
            "category": item.get("category", "general"),
        }
        for idx, item in enumerate(samples, start=1)
    ]

    clf = IntentClassifier()
    eval_res = evaluate_sentiment_records(records, classifier=clf, use_llm=use_llm)

    # Category-level subset accuracies (especially sarcasm & negation_flip)
    items = eval_res.get("evaluated_items") or []
    category_stats: Dict[str, Dict[str, Any]] = {}
    for it in items:
        cat = it.get("category") or "general"
        slot = category_stats.setdefault(cat, {"total": 0, "correct": 0, "sarcasm_flagged": 0})
        slot["total"] += 1
        if it.get("correct"):
            slot["correct"] += 1
        if it.get("sarcasm_detected"):
            slot["sarcasm_flagged"] += 1

    for cat, st in category_stats.items():
        st["accuracy_pct"] = round((st["correct"] / st["total"]) * 100.0, 2) if st["total"] > 0 else None

    sarcasm_stats = category_stats.get("sarcasm", {"total": 0, "correct": 0, "accuracy_pct": None})
    neg_items = [it for it in items if it.get("category") in ("negation_flip", "double_negation")]
    neg_acc = (
        round((sum(1 for it in neg_items if it.get("correct")) / len(neg_items)) * 100.0, 2)
        if neg_items
        else None
    )

    fallback_check = verify_empty_key_fallback("Bagus banget sampe rusak baru dipake sehari")

    return {
        "dataset_path": str(dataset_path),
        "total_samples": eval_res["total_manual_samples"],
        "correct_count": eval_res["correct_count"],
        "accuracy_pct": eval_res["accuracy_pct"],
        "macro_f1": eval_res["macro_f1"],
        "sarcasm_subset": sarcasm_stats,
        "negation_subset_accuracy_pct": neg_acc,
        "sarcasm_flagged_count": eval_res["sarcasm_flagged_count"],
        "mode_used": eval_res["mode_used"],
        "method_counts": eval_res.get("method_counts", {}),
        "per_class": eval_res["per_class"],
        "category_breakdown": category_stats,
        "confusion_matrix": eval_res["confusion_matrix_df"].to_dict(orient="index"),
        "misclassified": eval_res["misclassified_df"].to_dict(orient="records"),
        "fallback_check": fallback_check,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark Indonesian sentiment & sarcasm classifier.")
    parser.add_argument("--dataset", type=str, default=str(DEFAULT_DATASET_PATH), help="Path to benchmark JSON dataset.")
    parser.add_argument("--use-llm", action="store_true", help="Enable optional LLM context mode (auto-falls back to local if unconfigured).")
    parser.add_argument("--json", action="store_true", help="Print results as JSON.")
    args = parser.parse_args()

    dataset_path = Path(args.dataset)
    if not dataset_path.exists():
        print(f"Dataset not found: {dataset_path}", file=sys.stderr)
        return 1

    report = run_benchmark(dataset_path=dataset_path, use_llm=args.use_llm)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    print("=" * 72)
    print("SAINGAN NOLIMIT — Indonesian Sentiment & Sarcasm Benchmark")
    print("=" * 72)
    print(f"Dataset          : {report['dataset_path']}")
    print(f"Total Samples    : {report['total_samples']}")
    print(f"Mode Used        : {report['mode_used']} {report['method_counts']}")
    print(f"Overall Accuracy : {report['accuracy_pct']}% ({report['correct_count']}/{report['total_samples']})")
    print(f"Macro-F1         : {report['macro_f1']}")
    print(
        f"Sarcasm Accuracy : {report['sarcasm_subset'].get('accuracy_pct')}% "
        f"({report['sarcasm_subset'].get('correct', 0)}/{report['sarcasm_subset'].get('total', 0)})"
    )
    print(f"Negation Accuracy: {report['negation_subset_accuracy_pct']}%")
    print(f"Sarcasm Flagged  : {report['sarcasm_flagged_count']}")
    print(f"LLM Fallback Test: {'PASS' if report['fallback_check']['passed'] else 'FAIL'} "
          f"(method={report['fallback_check']['result'].get('method')})")
    print("\nPer-Class Metrics:")
    for cls, metrics in report["per_class"].items():
        print(
            f"  - {cls:8s}: P={metrics['precision']:.3f} | R={metrics['recall']:.3f} | "
            f"F1={metrics['f1']:.3f} | Support={metrics['support']}"
        )
    print("\nConfusion Matrix (rows=Manual/Actual, cols=Predicted):")
    cm = report["confusion_matrix"]
    hdr = "Actual/Pred"
    print(f"  {hdr:12s} {'positive':>10s} {'neutral':>10s} {'negative':>10s}")
    for row_lbl in ("positive", "neutral", "negative"):
        row = cm.get(row_lbl, {})
        print(
            f"  {row_lbl:12s} {row.get('positive', 0):>10d} "
            f"{row.get('neutral', 0):>10d} {row.get('negative', 0):>10d}"
        )

    if report["misclassified"]:
        print(f"\nMisclassified ({len(report['misclassified'])}):")
        for item in report["misclassified"]:
            print(
                f"  [{item['comment_id']}] actual={item['manual_sentiment']} "
                f"pred={item['predicted_sentiment']} | {item['text']}"
            )
    else:
        print("\nMisclassified: 0 (100% match!)")
    print("=" * 72)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
