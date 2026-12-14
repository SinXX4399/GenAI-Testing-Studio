"""Build evaluation report snapshots independent of the presentation layer."""
import json
import time
import pandas as pd
from studio.generation.workbook import find_column
from studio.evaluation.scoring import score_result
from studio.evaluation.repository import snapshot_cache
from studio.evaluation.resume import restore_details, as_bool


def build_evaluation_report(worker, records, fingerprint, eligible, weights, valid, pure_f1, critical, threshold, engine, include_reference, names, api_type, model, original_eval_frame, imported_evaluations, original_eval_sheets=None, imported_details=None):
    cache = snapshot_cache(worker)
    tokens = [fingerprint(row) for row in records]
    eligible_ids = {id(row) for row in eligible}
    output = []
    for row, token in zip(records, tokens):
        entry = cache.get(token,{})
        result = entry.get("result",{})
        status = entry.get("status","Pending" if id(row) in eligible_ids else "Skipped")
        score, verdict = score_result(result, status, weights, valid, pure_f1, critical, threshold)
        output.append(dict(**row, scoring_engine=engine, include_reference=include_reference, evaluation_status=status, evaluation_score=score, evaluation_result=verdict, **{n:(None if pure_f1 or (n == "reference_accuracy" and not include_reference) else result.get(n)) for n in names}, critical_mismatch=result.get("critical_mismatch"), review_required=result.get("review_required"), evaluation_reason=result.get("reason",entry.get("error","")), missing_points="\n".join(result.get("missing_points",[])), incorrect_points="\n".join(result.get("incorrect_points",[]))))
    for item,row,token in zip(output, records, tokens):
        result = cache.get(token,{}).get("result",{})
        for n in ("precision","recall","f1_score","precision_reason","recall_reason","f1_reason","summary"):
            item[n] = result.get(n)
        for n in ("tp","partial","fp","fn","ref","neutral"):
            item[n] = result.get("counts",{}).get(n)
        if not row["expected_answer"].strip() and row["generation_status"] in ("Success","Review"):
            item.update(evaluation_status="Skipped", evaluation_result="Review required", evaluation_reason="Missing ground truth")
    for item,row,token in zip(output,records,tokens):
        entry = cache.get(token,{})
        item["api_type"] = entry.get("api_type",api_type)
        item["evaluator_model"] = entry.get("evaluator_model",model)
        item["response_mode"] = entry.get("response_mode","")
        item["first_response_seconds"] = entry.get("first_response_seconds")
        item["received_chars"] = entry.get("received_chars")
        item["retry_count"] = entry.get("retry_count",0)
        item["retry_history"] = json.dumps(entry.get("retry_history",[]),ensure_ascii=False)
        item["error_type"] = entry.get("error_type","")
        item["error_detail"] = entry.get("error","")
        item["display_result"] = "Error" if item["evaluation_status"] == "Evaluation Error" else item["evaluation_result"] or item["evaluation_status"]
        if item["evaluation_status"] == "Running" and entry.get("retry_phase"):
            item["display_result"] = entry["retry_phase"]
            if entry.get("retry_at") is not None:
                remaining = max(0,int(entry["retry_at"]-time.monotonic()+0.999))
                item["display_result"] += f" ({remaining}s)"
    if original_eval_frame is not None:
        columns = list(original_eval_frame.columns)
        column_map = {name: find_column(columns,(name,)) for name in output[0]} if output else {}
        for idx,(pos,is_error) in imported_evaluations.items():
            item = output[idx]
            original = original_eval_frame.iloc[pos]
            for name in list(item):
                col_idx = column_map.get(name)
                if col_idx is not None and name not in ("number","question","expected_answer","generated_answer","expected_reference","generated_reference","generation_status"):
                    value = original.iloc[col_idx]
                    item[name] = pd.to_numeric(value,errors="coerce") if name in ("evaluation_score","precision","recall","f1_score",*names,"tp","partial","fp","fn","ref","neutral") else value
            for flag in ("include_reference","critical_mismatch","review_required"):
                if item.get(flag) not in (None,""):
                    item[flag] = as_bool(item[flag])
            token = tokens[idx]
            cache[token] = {"status":"Evaluation Error" if is_error else "Evaluated", "result":imported_details[idx] if imported_details is not None and idx in imported_details else restore_details(original_eval_sheets or {},records[idx]["number"])}
            item["evaluation_status"] = "Evaluation Error" if is_error else "Evaluated"
            item["display_result"] = "Error" if is_error else item["evaluation_result"] or "Evaluated"
    report = pd.DataFrame(output)
    return report, output, cache
