"""Workbook and current generation source selection."""
import pandas as pd
import streamlit as st
from studio.core.answers import response_failure, review_reason
from studio.generation.workbook import find_column
from studio.evaluation.models import EvaluationSource
from studio.evaluation.resume import compatible_config, resume_completed


def render_source(pure_f1: bool, include_reference: bool, settings) -> EvaluationSource | None:
    current = expected = ref = q = None
    resume_eval = False
    source = st.radio("Evaluation source", ["Current testing results", "Existing Excel"], key="ev_source", horizontal=True)
    records = []
    imported_evaluations = {}
    original_eval_frame = None
    original_eval_sheets = {}
    if source == "Current testing results":
        current = st.session_state.get("job")
        if not current:
            st.info("Run a test first, or upload existing answers.")
            return
        columns = current.source_columns
        expected_default = next((i for i,c in enumerate(columns) if str(c).strip().lower() in ("expected_answer","ground truth","ground_truth","คำตอบที่คาดหวัง","คำตอบ","เฉลย")), 0)
        expected = st.selectbox("Expected answer column", range(len(columns)), index=expected_default, format_func=columns.__getitem__, key="ev_expected")
        ref = st.selectbox("Expected reference column", [None]+list(range(len(columns))), format_func=lambda i: "None" if i is None else columns[i], key="ev_ref")
        for i,row in enumerate(current.snapshot(),1):
            original = current.source_rows[row["source_index"]]
            records.append(dict(number=i, question=row["question"], expected_answer=str(original[expected] or ""), generated_answer=row["answer"], expected_reference=str(original[ref] or "") if ref is not None else "", generated_reference=row.get("references") or "", generation_status="Error" if row["status"] in ("Success", "Review", "Fail") and response_failure(row["answer"]) else row["status"]))
    else:
        file = st.file_uploader("Upload evaluated answers workbook", type=["xlsx"], key="ev_file")
        if not file:
            return
        try:
            book = pd.ExcelFile(file)
            sheet = st.selectbox("Evaluation worksheet", book.sheet_names, key="ev_sheet")
            frame = book.parse(sheet).fillna("")
        except Exception:
            st.error("Cannot read evaluation workbook.")
            return
        if not len(frame.columns):
            return
        cols = list(frame.columns)
        def default_col(aliases, fallback=0):
            idx = find_column(cols,aliases)
            return idx if idx is not None else fallback
        q = st.selectbox("Question column", cols, index=default_col(("question","คำถาม")), key="ev_q")
        e = st.selectbox("Expected answer column", cols, index=default_col(("expected answer","ground truth","เฉลย"),min(1,len(cols)-1)), key="ev_e")
        g = st.selectbox("Generated answer column", cols, index=default_col(("generated answer","ai answer","answer"),min(2,len(cols)-1)), key="ev_g")
        er = st.selectbox("Expected reference column", [None]+cols, index=default_col(("expected reference",),-1)+1, key="ev_er")
        gr = st.selectbox("Generated reference column", [None]+cols, index=default_col(("generated reference","references","reference"),-1)+1, key="ev_gr")
        resume_eval = st.radio("Evaluation run mode",["Resume from Excel","Evaluate all"],horizontal=True,key="ev_resume_mode") == "Resume from Excel"
        retry_eval_errors = st.checkbox("Retry imported evaluation errors",True,key="ev_retry_imported")
        original_eval_frame = frame.copy()
        if resume_eval:
            for sheet_name in book.sheet_names:
                if sheet_name != sheet:
                    original_eval_sheets[sheet_name] = book.parse(sheet_name).fillna("")
            if not compatible_config(original_eval_sheets, settings):
                st.error("Resume requires the same saved engine, reference setting, weights, passing score, critical override, API type and model. Match the Configuration worksheet or choose Evaluate all explicitly.")
                return
        if len({q,e,g}) != 3:
            st.warning("Select three distinct question and answer columns.")
            return
        no_col = next((c for c in cols if str(c).strip().lower() in ("no","no.","number","ลำดับ","ข้อ","ข้อที่")), None)
        for source_pos,(_,row) in enumerate(frame.iterrows()):
            i = source_pos+1
            if not str(row[q]).strip():
                continue
            if no_col is not None and str(row[no_col]).strip():
                i = str(row[no_col])
            answer = str(row[g])
            records.append(dict(number=i, question=str(row[q]), expected_answer=str(row[e]), generated_answer=answer, expected_reference=str(row[er]) if er is not None else "", generated_reference=str(row[gr]) if gr is not None else "", generation_status="Error" if response_failure(answer) else "Review" if review_reason(answer) else "Success"))
            if resume_eval:
                status_col = find_column(cols, ("generation_status",))
                if status_col is not None and str(row.iloc[status_col]).strip():
                    records[-1]["generation_status"] = str(row.iloc[status_col]).strip()
                def imported_value(*aliases):
                    idx = find_column(cols,aliases)
                    return row.iloc[idx] if idx is not None else ""
                saved_score = pd.to_numeric(imported_value("evaluation score"),errors="coerce")
                saved_status = str(imported_value("evaluation status","evaluation result","display result")).strip().casefold()
                is_error = saved_status in ("error","evaluation error")
                if resume_completed(saved_status, saved_score, retry_eval_errors):
                    imported_evaluations[len(records)-1] = (source_pos, is_error)
        st.info(f"{len(imported_evaluations)} existing evaluations preserved · {len(records)-len(imported_evaluations)} rows not yet evaluated")
    return EvaluationSource(source=source, records=records, imported_evaluations=imported_evaluations, original_eval_frame=original_eval_frame, original_eval_sheets=original_eval_sheets, current=current, expected=expected, ref=ref, resume_eval=resume_eval, q=q)
