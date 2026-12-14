"""evaluation / validation."""

import re

def repair_hybrid_structure(result):
    # Copy only; do not mutate the original response or change semantic classifications.
    from copy import deepcopy
    repaired = deepcopy(result)
    process = repaired.get("evaluation_process")
    if not isinstance(process,dict):
        return repaired,[]
    gt,ai,analysis = (process.get(k) for k in ("ground_truth_key_points","ai_key_points","point_by_point_analysis"))
    if not all(isinstance(x,list) for x in (gt,ai,analysis)):
        return repaired,[]
    changes = []
    def normalize_id(value):
        if isinstance(value,str):
            value = value.strip()
            if value.lower() in ("","null","none"):
                return None
        return value
    for name,items in (("GT",gt),("AI",ai)):
        for i,item in enumerate(items):
            if isinstance(item,dict) and isinstance(item.get("id"),str):
                old = item["id"]
                new = old.strip()
                if old != new:
                    item["id"] = new
                    changes.append(f"{name} key point {i+1}: trimmed ID whitespace")
    unique = []
    for i,item in enumerate(analysis):
        if not isinstance(item,dict):
            unique.append(item)
            continue
        label = item.get("classification")
        if isinstance(label,str):
            normalized = label.strip().lower()
            if normalized != label:
                item["classification"] = normalized
                changes.append(f"Analysis {i+1}: normalized classification spelling")
        for field in ("gt_id","ai_id"):
            old = item.get(field)
            new = normalize_id(old)
            if old != new:
                item[field] = new
                changes.append(f"Analysis {i+1}: normalized {field}")
        if item in unique:
            changes.append(f"Analysis {i+1}: removed identical duplicate")
        else:
            unique.append(item)
    # Only remove a forbidden ID if that exact declared ID has a proper
    # classification elsewhere, or if it is not a declared ID at all.
    # The strict validator still checks complete, unique coverage afterwards.
    gt_ids = {x["id"] for x in gt if isinstance(x,dict) and isinstance(x.get("id"),str)}
    ai_ids = {x["id"] for x in ai if isinstance(x,dict) and isinstance(x.get("id"),str)}
    used_gt = {x["gt_id"] for x in unique if isinstance(x,dict) and x.get("classification") in ("tp","partial","fn") and isinstance(x.get("gt_id"),str)}
    used_ai = {x["ai_id"] for x in unique if isinstance(x,dict) and x.get("classification") in ("tp","partial","fp","ref","neutral") and isinstance(x.get("ai_id"),str)}
    for i,item in enumerate(unique):
        if not isinstance(item,dict):
            continue
        label = item.get("classification")
        for field,forbidden,declared,covered in (("gt_id",label in ("fp","ref","neutral"),gt_ids,used_gt),("ai_id",label=="fn",ai_ids,used_ai)):
            value = item.get(field)
            if forbidden and isinstance(value,str) and (value in covered or value not in declared):
                item[field] = None
                changes.append(f"Analysis {i+1}: removed forbidden {field}={value} for {label.upper()}")
    # A forbidden ID removal may make otherwise identical rows duplicates.
    final = []
    for i,item in enumerate(unique):
        if isinstance(item,dict) and item in final:
            changes.append(f"Analysis {i+1}: removed identical duplicate after normalization")
        else:
            final.append(item)
    process["point_by_point_analysis"] = final
    return repaired,changes

def validate_hybrid(result, row):
    result, repairs = repair_hybrid_structure(result)
    process = result.get("evaluation_process")
    if not isinstance(process, dict) or not isinstance(process.get("generated_instructions"), str):
        raise ValueError("Missing evaluation instructions")
    gt = process.get("ground_truth_key_points")
    ai = process.get("ai_key_points")
    analysis = process.get("point_by_point_analysis")
    if not all(isinstance(x, list) for x in (gt, ai, analysis)):
        raise ValueError("Missing key point arrays")
    def index(items, prefix):
        ids = {}
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not re.fullmatch(prefix + r"[1-9][0-9]*", item["id"]) or item["id"] in ids or not isinstance(item.get("text"), str) or not item["text"].strip():
                raise ValueError("Invalid key point")
            ids[item["id"]] = item["text"]
        return ids
    gids, aids = index(gt, "GT"), index(ai, "AI")
    counts = dict.fromkeys(("tp","partial","fp","fn","ref","neutral"), 0)
    used_gt, used_ai = set(), set()
    for item in analysis:
        if not isinstance(item, dict) or not isinstance(item.get("reason"), str):
            raise ValueError("Invalid analysis item")
        label = str(item.get("classification","")).lower()
        g, a = item.get("gt_id"), item.get("ai_id")
        if label not in counts:
            raise ValueError("Invalid classification")
        if label in ("tp","partial","fn"):
            if not isinstance(g,str) or g not in gids or g in used_gt:
                raise ValueError(f"Invalid or duplicate GT match: {g!r} ({label.upper()})")
            used_gt.add(g)
        elif g is not None:
            raise ValueError(f"Unexpected GT id: {label.upper()} requires gt_id=null (AI ID: {a})")
        if label != "fn":
            if not isinstance(a,str) or a not in aids or a in used_ai:
                raise ValueError(f"Invalid or duplicate AI match: {a!r} ({label.upper()})")
            used_ai.add(a)
        elif a is not None:
            raise ValueError(f"Unexpected AI id: FN requires ai_id=null (GT ID: {g})")
        counts[label] += 1
    if used_gt != set(gids) or used_ai != set(aids) or not gids:
        raise ValueError("Key points not fully classified: missing GT IDs="+str(sorted(set(gids)-used_gt))+"; missing AI IDs="+str(sorted(set(aids)-used_ai)) + ("; Ground Truth is empty" if not gids else ""))
    # Validated point-by-point analysis is the authoritative count source.
    reported_counts = result.get("counts")
    result["counts_recalculated"] = not (isinstance(reported_counts, dict) and reported_counts == counts and all(type(v) is int for v in reported_counts.values()))
    result["counts"] = counts
    matched = counts["tp"] + .5 * counts["partial"]
    denom = counts["tp"] + counts["partial"] + counts["fp"]
    p = matched / denom if denom else 0
    recall = matched / len(gids)
    f1 = 2*p*recall/(p+recall) if p+recall else 0
    result.update(precision=p, recall=recall, f1_score=f1, correctness=p*100, completeness=recall*100)
    for n in ("precision_reason","recall_reason","f1_reason","summary"):
        if not isinstance(result.get(n), str):
            raise ValueError("Missing "+n)
    result["validation_repairs"] = repairs
    return result
