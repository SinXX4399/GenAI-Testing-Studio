"""Deterministic scoring and verdict policy; no Streamlit dependency."""
from typing import Any


def score_result(result: dict[str, Any], status: str, weights: dict[str, float], valid: bool, pure_f1: bool, critical: bool, threshold: int) -> tuple[float | None, str]:
    applicable = {n:w for n,w in weights.items() if w > 0 and result.get(n) is not None}
    score = round(sum(result[n]*w for n,w in applicable.items())/sum(applicable.values()),2) if status == "Evaluated" and valid and sum(applicable.values()) else None
    if pure_f1:
        f1 = result.get("f1_score")
        score = round(f1 * 100, 2) if status == "Evaluated" and isinstance(f1, (int,float)) else None
    verdict = ""
    if score is not None:
        if score == 0 or (critical and result.get("critical_mismatch", False)):
            verdict = "Not pass"
        elif result["review_required"]:
            verdict = "Review required"
        else:
            verdict = "Not pass" if score < threshold else "Pass"
    return score, verdict
