"""Resume compatibility and restoration of exported evaluation evidence."""
import pandas as pd


def as_bool(value):
    return str(value).strip().lower() in ("true","1","yes","1.0")


def compatible_config(sheets, settings):
    frame = sheets.get("Configuration")
    if frame is None or frame.empty:
        return False
    saved = frame.iloc[0]
    try:
        return (
            str(saved["engine"]) == settings.engine
            and as_bool(saved["include_reference"]) == settings.include_reference
            and float(saved["passing_score"]) == settings.threshold
            and as_bool(saved["critical_override"]) == settings.critical
            and all(abs(float(saved[k])-w)<0.000001 for k,w in settings.weights.items())
            and str(saved["api_type"]) == settings.api_type
            and str(saved["evaluator_model"] or "") == settings.model
        )
    except (KeyError, ValueError, TypeError):
        return False


def number_key(value):
    return str(value).strip()


def restore_details(sheets, number):
    process = {}
    key = number_key(number)
    for field,title in (("ground_truth_key_points","Ground Truth Key Points"),("ai_key_points","AI Key Points"),("point_by_point_analysis","Point-by-Point Analysis")):
        frame = sheets.get(title)
        if frame is None or "number" not in frame:
            process[field] = []
            continue
        rows = frame[frame["number"].map(number_key)==key].drop(columns="number").to_dict("records")
        for row in rows:
            for name in ("gt_id","ai_id"):
                if name in row and (pd.isna(row[name]) or row[name]==""):
                    row[name] = None
        process[field] = rows
    frame = sheets.get("Evaluation Process")
    process["generated_instructions"] = ""
    if frame is not None and "number" in frame and "generated_instructions" in frame:
        match = frame[frame["number"].map(number_key)==key]
        if not match.empty:
            process["generated_instructions"] = str(match.iloc[0]["generated_instructions"])
    return {"evaluation_process":process}


def resume_completed(status, score, retry_errors=True):
    status = str(status).strip().casefold()
    if status in ("error","evaluation error"):
        return not retry_errors
    return status in ("evaluated","pass","not pass","review required") and pd.notna(pd.to_numeric(score,errors="coerce"))
