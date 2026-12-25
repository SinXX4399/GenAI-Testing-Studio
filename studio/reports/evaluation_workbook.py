"""Evaluation workbook export, including preserved imported results."""
import io
import pandas as pd
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from studio.generation.workbook import find_column


def export_evaluation_workbook(build_report, original_eval_frame, resume_eval, q, imported_evaluations, weights, pure_f1, include_reference, threshold, critical, profile, engine, mode, response_mode, endpoint, api_type, model, records, fingerprint, original_eval_sheets):
    report, _, cache = build_report()
    scored = report[report["evaluation_score"].notna()]
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        if original_eval_frame is not None and resume_eval:
            merged = original_eval_frame.copy().astype(object)
            valid_positions = [i for i in range(len(merged)) if str(merged.iloc[i][q]).strip()]
            for name in report.columns:
                if name in ("question","expected_answer","generated_answer","expected_reference","generated_reference","number"):
                    continue
                idx = find_column(list(merged.columns),(name,))
                if idx is None:
                    # Resume preserves the original workbook schema exactly.
                    continue
                for row_idx,pos in enumerate(valid_positions):
                    if name == "generation_status":
                        # Preserve the saved status unless a generation error was detected.
                        if report.iloc[row_idx][name] == "Error":
                            merged.iat[pos,idx] = "Error"
                    elif row_idx not in imported_evaluations:
                        merged.iat[pos,idx] = report.iloc[row_idx][name]
            merged.to_excel(writer,sheet_name="Evaluation",index=False)
        else:
            report.to_excel(writer,sheet_name="Evaluation",index=False)
        pd.DataFrame([dict(**weights, final_score_metric="F1 Score" if pure_f1 else "Weighted Score", include_reference=include_reference, passing_score=threshold, critical_override=critical, profile=profile, engine=engine, mode=mode, response_mode=response_mode, endpoint=endpoint, api_type=api_type, evaluator_model=model)]).to_excel(writer, sheet_name="Configuration", index=False)
        for field,title in (("ground_truth_key_points","Ground Truth Key Points"),("ai_key_points","AI Key Points"),("point_by_point_analysis","Point-by-Point Analysis")):
            items = []
            for idx,row in enumerate(records):
                if idx in imported_evaluations:
                    continue
                process = cache.get(fingerprint(row),{}).get("result",{}).get("evaluation_process",{})
                items.extend(dict(number=row["number"], **item) for item in process.get(field,[]))
            old_items = original_eval_sheets.get(title,pd.DataFrame())
            if not old_items.empty and "number" in old_items:
                preserved = {str(records[idx]["number"]) for idx in imported_evaluations}
                old_items = old_items[old_items["number"].astype(str).isin(preserved)]
            else:
                old_items = pd.DataFrame()
            pd.concat([old_items,pd.DataFrame(items)],ignore_index=True).to_excel(writer, sheet_name=title, index=False)
        process_rows = [dict(number=row["number"],generated_instructions=cache.get(fingerprint(row),{}).get("result",{}).get("evaluation_process",{}).get("generated_instructions","")) for idx,row in enumerate(records) if idx not in imported_evaluations]
        previous_process = original_eval_sheets.get("Evaluation Process",pd.DataFrame())
        if not previous_process.empty and "number" in previous_process:
            preserved = {str(records[idx]["number"]) for idx in imported_evaluations}
            previous_process = previous_process[previous_process["number"].astype(str).isin(preserved)]
        pd.concat([previous_process,pd.DataFrame(process_rows)],ignore_index=True).to_excel(writer,sheet_name="Evaluation Process",index=False)
        report[["number","precision_reason","recall_reason","f1_reason","summary"]].to_excel(writer, sheet_name="Evaluation Reasons", index=False)
        for old_name,old_frame in original_eval_sheets.items():
            if old_name not in writer.book.sheetnames and old_name != "Summary":
                old_frame.to_excel(writer,sheet_name=old_name,index=False)
        pd.DataFrame([dict(evaluated=len(scored), average_score=scored["evaluation_score"].mean(), pass_count=int((scored["evaluation_result"]=="Pass").sum()))]).to_excel(writer, sheet_name="Summary", index=False)
        for sheet in writer.book.worksheets:
            for cells in sheet.iter_rows():
                for cell in cells:
                    if isinstance(cell.value,str):
                        cell.value = ILLEGAL_CHARACTERS_RE.sub("",cell.value)[:32767]
                        cell.data_type = "s"
    return buf.getvalue()
