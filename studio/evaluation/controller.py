"""Evaluation orchestration and stable cache identities."""
import hashlib
import json
from studio.core.answers import answer_error_reason, response_failure, review_reason


def generation_status_for_evaluation(answer, saved_status=""):
    """Recheck completed answers before trusting an earlier Success."""
    if saved_status in ("Pending", "Running", "Error"):
        return saved_status
    if answer_error_reason(answer) or response_failure(answer):
        return "Error"
    return saved_status or ("Review" if review_reason(answer) else "Success")


def evaluation_fingerprint(row, evaluator_engine, api_type, endpoint, model, system_prompt, key, include_reference):
    parts = [evaluator_engine, api_type, endpoint, model, hashlib.sha256(system_prompt.encode("utf-8")).hexdigest(), hashlib.sha256(key.encode("utf-8")).hexdigest(), row]
    if not include_reference:
        parts.append("answer_only_v2")
    return json.dumps(parts, sort_keys=True, ensure_ascii=False)


def automatic_tick(worker, source, mode, valid, key, endpoint, is_openai, model, current_job, current, expected, ref, fingerprint, evaluator_engine, timeout, response_mode, api_type, system_prompt, ev_policy, include_reference):
    # Run automatic evaluation from the small live fragment, not from a full UI rerun.
    if source != "Current testing results" or mode == "Manual" or worker.paused:
        return
    if worker.thread and worker.thread.is_alive():
        return
    if not valid or not key.strip() or not endpoint.startswith("https://") or (is_openai and not model):
        return
    if current_job is not current:
        return
    fresh = current_job.snapshot()
    if mode == "Automatic after batch" and ((current_job.thread and current_job.thread.is_alive()) or any(r["status"] in ("Pending","Running") for r in fresh)):
        return
    work = []
    with worker.lock:
        for i,r in enumerate(fresh,1):
            if generation_status_for_evaluation(r["answer"], r["status"]) not in ("Success", "Review"):
                continue
            original = current_job.source_rows[r["source_index"]]
            row = dict(number=i,question=r["question"],expected_answer=str(original[expected] or ""),generated_answer=r["answer"],expected_reference=str(original[ref] or "") if ref is not None else "",generated_reference=r.get("references") or "",generation_status=r["status"])
            if not row["expected_answer"].strip() or not row["generated_answer"].strip():
                continue
            token = fingerprint(row)
            if token not in worker.cache or worker.cache[token].get("status") == "Running":
                work.append((token,row))
    if work:
        worker.launch(work,evaluator_engine,endpoint,key,timeout,response_mode,api_type,model,system_prompt,ev_policy,include_reference=include_reference)
