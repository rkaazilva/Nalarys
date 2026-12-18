"""
Sentiment Accuracy Evaluation Engine (Milestone 3).
Evaluates automated sentiment + Indonesian sarcasm predictions against human manual
corrections (`CommentAnalysis.is_manual_sentiment == True`) or labeled benchmark records.
"""

from collections import Counter
from typing import Any, Dict, List, Optional

import pandas as pd
from sqlalchemy.orm import Session

from src.database.models import Comment, CommentAnalysis, Post, Workspace
from src.nlp.classifiers import IntentClassifier

SENTIMENT_LABELS = ("positive", "neutral", "negative")
_MISCLASSIFIED_COLUMNS = [
    "comment_id",
    "author",
    "text",
    "manual_sentiment",
    "predicted_sentiment",
    "sarcasm_detected",
    "method",
    "reason",
]


def _normalize_label(value: Any) -> Optional[str]:
    if value is None:
        return None
    lbl = str(value).strip().lower()
    if lbl in SENTIMENT_LABELS:
        return lbl
    return None


def _empty_confusion_df() -> pd.DataFrame:
    df = pd.DataFrame(0, index=list(SENTIMENT_LABELS), columns=list(SENTIMENT_LABELS), dtype=int)
    df.index.name = "Manual \\ Predicted"
    return df


def _empty_per_class() -> Dict[str, Dict[str, Any]]:
    return {
        lbl: {"precision": 0.0, "recall": 0.0, "f1": 0.0, "support": 0}
        for lbl in SENTIMENT_LABELS
    }


def evaluate_sentiment_records(
    records: List[Dict[str, Any]],
    classifier: Optional[IntentClassifier] = None,
    custom_pos_words: Optional[List[str]] = None,
    custom_neg_words: Optional[List[str]] = None,
    use_llm: bool = False,
) -> Dict[str, Any]:
    """
    Evaluates sentiment predictions against labeled records (e.g. manual corrections or benchmarks).

    Each record accepts keys:
      - text_raw / raw_text / text
      - text_clean / clean_text (optional)
      - ground_truth / manual_sentiment / label
      - post_context (optional)
      - stored_predicted_sentiment / predicted_sentiment (optional)
      - comment_id, author, category (optional)
    """
    clf = classifier or IntentClassifier()
    valid_records: List[Dict[str, Any]] = []
    for rec in records or []:
        gt = _normalize_label(
            rec.get("ground_truth")
            if rec.get("ground_truth") is not None
            else (rec.get("manual_sentiment") if rec.get("manual_sentiment") is not None else rec.get("label"))
        )
        if gt is None:
            continue
        raw_txt = str(rec.get("text_raw") or rec.get("raw_text") or rec.get("text") or "")
        clean_txt = str(rec.get("text_clean") or rec.get("clean_text") or "")
        valid_records.append(
            {
                "comment_id": rec.get("comment_id", ""),
                "author": rec.get("author", ""),
                "text_raw": raw_txt,
                "text_clean": clean_txt,
                "ground_truth": gt,
                "post_context": rec.get("post_context"),
                "stored_predicted": _normalize_label(
                    rec.get("stored_predicted_sentiment")
                    if rec.get("stored_predicted_sentiment") is not None
                    else rec.get("predicted_sentiment")
                ),
                "category": rec.get("category", ""),
            }
        )

    total = len(valid_records)
    if total == 0:
        return {
            "has_samples": False,
            "total_manual_samples": 0,
            "correct_count": 0,
            "accuracy_pct": None,
            "macro_f1": None,
            "per_class": _empty_per_class(),
            "confusion_matrix_df": _empty_confusion_df(),
            "misclassified_df": pd.DataFrame(columns=_MISCLASSIFIED_COLUMNS),
            "sarcasm_flagged_count": 0,
            "mode_used": "llm_context" if use_llm else "local",
            "stored_prediction_samples": 0,
            "stored_prediction_accuracy_pct": None,
        }

    cm_df = _empty_confusion_df()
    per_class_counts: Dict[str, Dict[str, int]] = {
        lbl: {"tp": 0, "fp": 0, "fn": 0, "support": 0}
        for lbl in SENTIMENT_LABELS
    }
    misclassified_rows: List[Dict[str, Any]] = []
    methods_counter: Counter = Counter()
    sarcasm_flagged = 0
    correct = 0
    stored_total = 0
    stored_correct = 0
    evaluated_items: List[Dict[str, Any]] = []

    for item in valid_records:
        res = clf.classify_sentiment(
            raw_text=item["text_raw"],
            clean_text=item["text_clean"],
            custom_pos_words=custom_pos_words,
            custom_neg_words=custom_neg_words,
            post_context=item["post_context"],
            use_llm=use_llm,
        )
        pred = _normalize_label(res.get("label")) or "neutral"
        gt = item["ground_truth"]
        method = str(res.get("method") or "local_rule")
        sarcasm_flag = bool(res.get("sarcasm_detected", False))
        reason = str(res.get("reason") or "")

        methods_counter[method] += 1
        if sarcasm_flag:
            sarcasm_flagged += 1

        cm_df.loc[gt, pred] += 1
        per_class_counts[gt]["support"] += 1
        if pred == gt:
            per_class_counts[gt]["tp"] += 1
            correct += 1
        else:
            per_class_counts[gt]["fn"] += 1
            per_class_counts[pred]["fp"] += 1
            misclassified_rows.append(
                {
                    "comment_id": item["comment_id"],
                    "author": item["author"],
                    "text": item["text_raw"] or item["text_clean"],
                    "manual_sentiment": gt,
                    "predicted_sentiment": pred,
                    "sarcasm_detected": sarcasm_flag,
                    "method": method,
                    "reason": reason,
                }
            )

        if item["stored_predicted"] is not None:
            stored_total += 1
            if item["stored_predicted"] == gt:
                stored_correct += 1

        evaluated_items.append(
            {
                "comment_id": item["comment_id"],
                "category": item["category"],
                "ground_truth": gt,
                "predicted": pred,
                "correct": pred == gt,
                "sarcasm_detected": sarcasm_flag,
                "method": method,
            }
        )

    per_class: Dict[str, Dict[str, Any]] = {}
    active_f1s: List[float] = []
    for lbl in SENTIMENT_LABELS:
        c = per_class_counts[lbl]
        tp, fp, fn, sup = c["tp"], c["fp"], c["fn"], c["support"]
        prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        rec = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        f1 = (2.0 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
        per_class[lbl] = {
            "precision": round(prec, 4),
            "recall": round(rec, 4),
            "f1": round(f1, 4),
            "support": sup,
        }
        if sup > 0 or (tp + fp) > 0:
            active_f1s.append(f1)

    macro_f1 = round(sum(active_f1s) / len(active_f1s), 4) if active_f1s else 0.0
    accuracy_pct = round((correct / total) * 100.0, 2)
    stored_acc_pct = round((stored_correct / stored_total) * 100.0, 2) if stored_total > 0 else None

    if any(m.startswith("llm_") and m != "llm_fallback_local" for m in methods_counter):
        mode_used = "llm_context"
    elif "llm_fallback_local" in methods_counter:
        mode_used = "llm_fallback_local"
    else:
        mode_used = "local"

    misclassified_df = pd.DataFrame(misclassified_rows, columns=_MISCLASSIFIED_COLUMNS)

    return {
        "has_samples": True,
        "total_manual_samples": total,
        "correct_count": correct,
        "accuracy_pct": accuracy_pct,
        "macro_f1": macro_f1,
        "per_class": per_class,
        "confusion_matrix_df": cm_df,
        "misclassified_df": misclassified_df,
        "sarcasm_flagged_count": sarcasm_flagged,
        "mode_used": mode_used,
        "method_counts": dict(methods_counter),
        "stored_prediction_samples": stored_total,
        "stored_prediction_accuracy_pct": stored_acc_pct,
        "evaluated_items": evaluated_items,
    }


def evaluate_workspace_manual_sentiment(
    db: Session,
    workspace_id: int,
    use_llm: bool = False,
) -> Dict[str, Any]:
    """
    Evaluates classifier accuracy against human-corrected comments
    (`CommentAnalysis.is_manual_sentiment == True`) inside a workspace.
    """
    ws = db.query(Workspace).filter(Workspace.id == workspace_id).first()
    c_pos = (ws.custom_positive_words or []) if ws and isinstance(ws.custom_positive_words, list) else []
    c_neg = (ws.custom_negative_words or []) if ws and isinstance(ws.custom_negative_words, list) else []

    rows = (
        db.query(Comment, CommentAnalysis, Post)
        .join(CommentAnalysis, Comment.id == CommentAnalysis.comment_id)
        .outerjoin(Post, Comment.post_id == Post.id)
        .filter(
            Comment.workspace_id == workspace_id,
            CommentAnalysis.is_manual_sentiment == True,
        )
        .order_by(Comment.id.asc())
        .all()
    )

    records: List[Dict[str, Any]] = []
    for c_obj, ca_obj, post_obj in rows:
        records.append(
            {
                "comment_id": c_obj.comment_id or str(c_obj.id),
                "author": c_obj.author or "",
                "text_raw": c_obj.text_raw or "",
                "text_clean": c_obj.text_clean or "",
                "ground_truth": ca_obj.sentiment,
                "post_context": post_obj.content_text if post_obj else None,
                "stored_predicted_sentiment": getattr(ca_obj, "predicted_sentiment", None),
            }
        )

    classifier = IntentClassifier()
    return evaluate_sentiment_records(
        records=records,
        classifier=classifier,
        custom_pos_words=c_pos,
        custom_neg_words=c_neg,
        use_llm=use_llm,
    )
