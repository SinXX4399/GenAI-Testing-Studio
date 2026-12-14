"""ui / evaluation."""

import io
from urllib.parse import urlsplit
import json
import time
import hashlib
import pandas as pd
import streamlit as st
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from studio.core.answers import response_failure, review_reason
from studio.generation.workbook import find_column, export
from studio.evaluation.client import build_evaluation_request
from studio.evaluation.worker import EvaluationWorker
from studio.reports.pdf import dashboard_pdf, build_card_pdf
from studio.reports.excel import dashboard_excel, cards_excel
from studio.ui.controls import retry_config, model_picker
from studio.ui.generation import dashboard
from studio.ui.evaluation_progress import evaluation_live_dashboard
from studio.ui.report_cards import render_evaluation_card

def evaluation_workspace():
    st.markdown("""

    <style>
    [data-testid="stExpander"]:has(.evaluation-studio-heading) {background:#f3f4f6;border-radius:14px;}
    [data-testid="stExpander"]:has(.evaluation-studio-heading) > details {border:1px solid #d8d5e4;border-radius:14px;overflow:hidden;}
    [data-testid="stExpander"]:has(.evaluation-studio-heading) > details > summary {background:#eae6f4;color:#343047;}
    [data-testid="stExpander"]:has(.evaluation-studio-heading) [data-testid="stExpanderDetails"] {background:#f3f4f6;}
    .evaluation-studio-heading {display:flex;align-items:center;gap:14px;background:linear-gradient(110deg,#f7f4fc,#e5dcf8);color:#292438;padding:22px 20px;border-radius:12px;font-size:1.65rem;font-weight:700;letter-spacing:-.025em;}
    .evaluation-studio-icon {display:inline-flex;align-items:center;justify-content:center;width:42px;height:42px;background:#7954b3;color:white;border-radius:12px;font-size:25px;flex-shrink:0;}
    [data-testid="stExpander"]:has(.evaluation-studio-heading) :is([role="tablist"],[data-baseweb="tab-list"]) {background:#eee9f8!important;padding:8px 12px!important;gap:8px!important;border-radius:10px;min-height:48px;flex-wrap:wrap;}
    [data-testid="stExpander"]:has(.evaluation-studio-heading) [role="tab"] {color:#464052!important;padding:9px 16px!important;border-radius:8px!important;font-weight:600!important;height:auto!important;min-height:36px;border:0!important;}
    [data-testid="stExpander"]:has(.evaluation-studio-heading) [role="tab"] p {font-weight:600!important;font-size:1rem!important;color:inherit!important;}
    [data-testid="stExpander"]:has(.evaluation-studio-heading) [role="tab"][aria-selected="true"] {background:#7954b3!important;color:white!important;}
    [data-testid="stExpander"]:has(.evaluation-studio-heading) [role="tab"]:hover:not([aria-selected="true"]) {background:#ded4ef!important;}
    [data-testid="stExpander"]:has(.evaluation-studio-heading) :is([data-baseweb="tab-highlight"],[data-baseweb="tab-border"]) {display:none!important;}
    [data-testid="stExpander"]:has(.evaluation-studio-heading) [role="tabpanel"] {padding-top:14px;}
    [data-testid="stExpander"]:has(.evaluation-studio-heading) :is([data-baseweb="input"],[data-baseweb="base-input"],[data-baseweb="select"] > div,[data-baseweb="textarea"],input,textarea) {background-color:#fff!important;border-radius:8px;}
    [data-testid="stExpander"]:has(.evaluation-studio-heading) [data-baseweb="slider"] [role="slider"] {background:#7954b3!important;border-color:#7954b3!important;}
    [data-testid="stExpander"]:has(.evaluation-studio-heading) [data-baseweb="checkbox"] input:checked + div,
    [data-testid="stExpander"]:has(.evaluation-studio-heading) [data-baseweb="radio"] input:checked + div {background-color:#7954b3!important;border-color:#7954b3!important;}
    [data-testid="stExpander"]:has(.evaluation-studio-heading) :is([data-testid="stButton"],[data-testid="stDownloadButton"]) button:not(:disabled) {background:white!important;border:1px solid #c7b7e3!important;color:#64429c!important;border-radius:9px!important;font-weight:600;}
    [data-testid="stExpander"]:has(.evaluation-studio-heading) :is([data-testid="stButton"],[data-testid="stDownloadButton"]) button:hover:not(:disabled) {background:#eee9f8!important;}
    [data-testid="stExpander"]:has(.evaluation-studio-heading) [data-testid="stMetric"] {background:white;border:1px solid #ddd9e8;border-radius:12px;padding:16px;min-height:90px;}
    [data-testid="stExpander"]:has(.evaluation-studio-heading) [data-testid="stMetricValue"] {color:#40305d;}
    [data-testid="stExpander"]:has(.evaluation-studio-heading) [data-testid="stVerticalBlockBorderWrapper"],
    [data-testid="stExpander"]:has(.evaluation-studio-heading) [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .evaluation-answer-heading) {background:white;border-radius:12px;}
    .evaluation-answer-heading {background:#eee9f8;color:#40305d;padding:12px;border-radius:8px;font-weight:600;}
    .evaluation-section-heading {color:#40305d;font-weight:700;font-size:1.1rem;margin-bottom:4px;}
    </style>
    <div class="evaluation-studio-heading"><span class="evaluation-studio-icon">✦</span>AI Evaluation Studio · V2.5.0</div>
    """, unsafe_allow_html=True)
    existing_worker = st.session_state.get("evaluation_worker")
    if existing_worker is not None:
        with existing_worker.lock:
            streak = list(existing_worker.error_streak)
            stopped = existing_worker.critical_stop
        if stopped:
            st.markdown("## :red[🚨 CRITICAL ERROR — EVALUATION STOPPED]")
            st.error("4 consecutive evaluation errors. Check the Evaluator API or JSON response before resuming.")
            for number, kind, detail in streak:
                st.text(f"Question {number} | {kind}: {detail}")
        elif len(streak) == 3:
            st.warning("3 consecutive evaluation errors. One more error will stop evaluation.")
    config_tab, overview_tab, results_tab, cards_tab = st.tabs(["Configuration", "Overview", "Testing Results", "Report Cards"])
    with config_tab:
        engine = st.radio("Evaluation engine", ["Hybrid NLG", "Weighted only", "Key Point F1"], key="ev_engine", help="Key Point F1 uses Precision, Recall and F1 only.")
        pure_f1 = engine == "Key Point F1"
        evaluator_engine = "Hybrid NLG" if pure_f1 else engine
        names = ["correctness", "completeness", "reference_accuracy", "relevance", "consistency"]
        profiles = {"Default":[40,25,20,10,5], "Legal":[45,20,30,3,2], "RAG":[35,25,25,10,5], "Customer Service":[30,25,5,30,10]}
        with st.container(border=True):
            st.markdown("**Scoring configuration**")
            if pure_f1:
                profile = "Key Point F1"
                include_reference = False
                weights = {n: 0 for n in names}
                valid = True
                st.markdown("**Final Score = F1 Score × 100**")
                st.caption("Precision · Recall · F1 Score | Partial credit: 0.5 | No weighted criteria or reference score")
                st.info("REFERENCE EVALUATION — DISABLED. Only substantive answer content is evaluated. References remain visible for inspection.")
            else:
                profile = st.selectbox("Evaluation profile", list(profiles), key="ev_profile")
                st.markdown("""
                <style>
                div[data-testid="stVerticalBlock"]:has(> div[data-testid="stElementContainer"] .reference-scoring-banner) {
                    background: #f0eafa;
                    border: 2px solid #a18acb;
                    border-radius: 14px;
                    padding: 16px;
                }
                .reference-scoring-banner {color:#40305d;font-size:1.15rem;font-weight:750;letter-spacing:.015em;}
                .reference-scoring-detail {color:#594871;font-size:.88rem;margin-top:4px;}
                </style>
                """, unsafe_allow_html=True)
                with st.container(border=True):
                    st.markdown('<div class="reference-scoring-banner">REFERENCE EVALUATION</div><div class="reference-scoring-detail">Choose whether reference evidence is evaluated at all.</div>', unsafe_allow_html=True)
                    include_reference = st.toggle("Include Reference in Evaluation", value=True, key="ev_include_reference", help="When disabled, references are excluded from evaluator inputs and must not affect scores or review flags.")
                    if include_reference:
                        st.markdown('<div style="background:#ded1f5;color:#40305d;border-radius:8px;padding:10px 14px;font-weight:700;">● ENABLED — Answer + Reference scoring</div>', unsafe_allow_html=True)
                    else:
                        st.markdown('<div style="background:#fff;color:#40305d;border:1px solid #a18acb;border-radius:8px;padding:10px 14px;font-weight:700;">○ DISABLED — Answer only · Reference weight 0%</div>', unsafe_allow_html=True)
                weight_columns = st.columns(5)
                raw_weights = {n: weight_columns[i].number_input(n.replace("_"," ").title(), 0, 100, profiles[profile][i], key="ev_weight_"+profile+n, disabled=(n == "reference_accuracy" and not include_reference)) for i,n in enumerate(names)}
                weights = dict(raw_weights)
                if not include_reference:
                    weights["reference_accuracy"] = 0
                    total = sum(weights.values())
                    valid = total > 0
                    if valid:
                        # Normalize to 100 while preserving the relative answer weights.
                        weights = {n: round(w * 100 / total, 8) for n,w in weights.items()}
                    st.caption("Reference evaluation disabled. Answer weights are automatically normalized to 100%.")
                    st.caption("Effective weights: " + " · ".join(f"{n.replace('_',' ').title()}: {w:.2f}%" for n,w in weights.items()))
                    if not valid:
                        st.error("At least one answer criterion must have a positive weight.")
                else:
                    valid = sum(weights.values()) == 100
                    st.caption("Total weight: " + str(sum(weights.values())) + "%")
                    if not valid:
                        st.error("Total weight must equal 100%.")
            threshold = st.slider("Passing score", 0, 100, 80, key="ev_threshold")
            critical = st.checkbox("Critical mismatch override", True, key="ev_critical")
        connection_col, execution_col = st.columns(2)
        with connection_col:
            with st.container(border=True):
                st.markdown("**Evaluator connection**")
                api_type = st.radio("Evaluator API type", ["Softnix Default API","OpenAI Compatible API"],key="ev_api_type")
                is_openai = api_type == "OpenAI Compatible API"
                if not is_openai:
                    st.caption("Structured Inputs Mode · 7 evaluator fields sent directly through inputs.")
                if not is_openai and st.session_state.get("ev_url","").rstrip("/").endswith("/chat-messages"):
                    st.session_state["ev_url"] = st.session_state["ev_url"].rstrip("/")[:-len("/chat-messages")] + "/completion-messages"
                endpoint = st.text_input("Evaluator base URL / endpoint" if is_openai else "Evaluator endpoint", "https://genai.softnix.ai/external/openai" if is_openai else "https://genai.softnix.ai/external/api/completion-messages", key="ev_url_openai" if is_openai else "ev_url")
                key = st.text_input("Evaluator API key", type="password", key="ev_key_openai" if is_openai else "ev_key")
                model = model_picker(endpoint,key,"ev_openai") if is_openai else ""
                system_prompt = ""
                if is_openai:
                    st.caption("Plain Text Mode · Use a remote evaluator service with its own system prompt and no required structured inputs.")
                    if not model:
                        st.caption("Enter a Model ID to enable evaluation.")
                timeout = st.number_input("Evaluator timeout (seconds)", 5, 600, 300, key="ev_timeout")
                if is_openai:
                    response_mode = st.radio("Evaluator response mode", ["blocking", "streaming"], format_func=lambda v: "Blocking (recommended)" if v == "blocking" else "Streaming", key="ev_response_mode_v225")
                else:
                    response_mode = "streaming"
                    st.caption("Evaluator response mode: Streaming (Playground-compatible)")
                st.caption("Streaming requires incremental server responses; gateway timeouts can still occur before the first event.")
        with execution_col:
            with st.container(border=True):
                st.subheader("Evaluator retry settings")
                ev_policy = retry_config("ev_retry_policy",bool(existing_worker and existing_worker.thread and existing_worker.thread.is_alive()))
                mode = st.radio("Evaluation mode", ["Manual", "Automatic after batch", "Automatic per answer"], key="ev_mode")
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
            if resume_eval and (pure_f1 or not include_reference):
                resume_eval = False
                st.info("All rows will be recalculated to avoid mixing imported scores from a different scoring configuration.")
            retry_eval_errors = st.checkbox("Retry imported evaluation errors",False,key="ev_retry_imported")
            original_eval_frame = frame.copy()
            if resume_eval:
                for sheet_name in book.sheet_names:
                    if sheet_name != sheet:
                        original_eval_sheets[sheet_name] = book.parse(sheet_name).fillna("")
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
                    def imported_value(*aliases):
                        idx = find_column(cols,aliases)
                        return row.iloc[idx] if idx is not None else ""
                    saved_score = pd.to_numeric(imported_value("evaluation score"),errors="coerce")
                    saved_status = str(imported_value("evaluation status","evaluation result","display result")).strip().casefold()
                    is_error = saved_status in ("error","evaluation error")
                    if (pd.notna(saved_score) and not is_error) or (is_error and not retry_eval_errors):
                        imported_evaluations[len(records)-1] = (source_pos, is_error)
            st.info(f"{len(imported_evaluations)} existing evaluations preserved · {len(records)-len(imported_evaluations)} rows not yet evaluated")
    worker = st.session_state.get("evaluation_worker")
    if worker is None:
        worker = EvaluationWorker()
        st.session_state["evaluation_worker"] = worker
    def fingerprint(row):
        parts = [evaluator_engine, api_type, endpoint, model, hashlib.sha256(system_prompt.encode("utf-8")).hexdigest(), hashlib.sha256(key.encode("utf-8")).hexdigest(), row]
        if not include_reference:
            parts.append("answer_only_v2")
        return json.dumps(parts, sort_keys=True, ensure_ascii=False)
    imported_by_token = {fingerprint(records[idx]): (pos,is_error) for idx,(pos,is_error) in imported_evaluations.items()}
    eligible = [r for r in records if r["generation_status"] in ("Success", "Review") and r["expected_answer"].strip() and r["generated_answer"].strip()]
    with worker.lock:
        cache = worker.cache.copy()
        current_number = worker.current
        started = worker.started
        phase = worker.response_phase
        received_chars = worker.received_chars
        first_response = worker.first_response_seconds
        running_mode = worker.response_mode
        elapsed = worker.elapsed + (time.monotonic()-worker.run_started if worker.run_started is not None else 0)
    busy = bool(worker.thread and worker.thread.is_alive())
    ready = valid and bool(key.strip()) and endpoint.startswith("https://") and bool(eligible) and (not is_openai or bool(model))
    pending = [r for r in eligible if fingerprint(r) not in imported_by_token and (fingerprint(r) not in cache or cache[fingerprint(r)].get("status") == "Running")]
    errors = [r for r in eligible if fingerprint(r) not in imported_by_token and cache.get(fingerprint(r),{}).get("status") == "Evaluation Error"]
    with overview_tab:
        if eligible:
            with st.expander("Request Payload Preview (local, no API key)", expanded=False):
                preview_rows = pending or errors or eligible
                preview_row = preview_rows[0]
                preview_url, preview_payload = build_evaluation_request(preview_row,endpoint,api_type,model,response_mode,evaluator_engine,include_reference=include_reference)
                st.caption("Next candidate question: " + str(preview_row["number"]) + " · Preview contains workbook data. Do not share confidential content.")
                parts = urlsplit(preview_url)
                st.text("POST " + (parts.hostname or "") + parts.path)
                st.code(json.dumps(preview_payload,ensure_ascii=False,indent=2),language="json")
                st.caption("UTF-8 payload bytes: " + str(len(json.dumps(preview_payload,ensure_ascii=False,allow_nan=False).encode("utf-8"))))
        c1,c2,c3,c4 = st.columns(4)
        start_clicked = c1.button("Start / resume evaluation", disabled=not ready or busy or not pending, key="ev_start")
        stop_clicked = c2.button("Stop after current", disabled=False, key="ev_stop")
        retry_clicked = c3.button("Retry evaluation errors", disabled=not ready or busy or not errors, key="ev_retry")
        test_clicked = c4.button("Test one question", disabled=not ready or busy or not pending, key="ev_test")
        if stop_clicked:
            worker.paused = True
            worker.stop.set()
        if start_clicked or retry_clicked or test_clicked:
            work = errors if retry_clicked else pending[:1] if test_clicked else pending
            worker.launch([(fingerprint(row),row) for row in work], evaluator_engine, endpoint, key, timeout, response_mode, api_type, model, system_prompt, ev_policy, include_reference=include_reference)
            st.info("Evaluation started. The live dashboard updates automatically.")
        evaluation_live_dashboard(worker, tuple(fingerprint(row) for row in eligible), imported_by_token)
        st.caption("Detailed reports and Excel exports are snapshots. Use Refresh reports for the latest results.")
    def build_report():
        with worker.lock:
            cache = {k: dict(v) for k,v in worker.cache.items()}
        output = []
        for row in records:
            entry = cache.get(fingerprint(row),{})
            result = entry.get("result",{})
            status = entry.get("status","Pending" if row in eligible else "Skipped")
            applicable = {n:w for n,w in weights.items() if w > 0 and result.get(n) is not None}
            score = round(sum(result[n]*w for n,w in applicable.items())/sum(applicable.values()),2) if status == "Evaluated" and valid and sum(applicable.values()) else None
            if pure_f1:
                f1 = result.get("f1_score")
                score = round(f1 * 100, 2) if status == "Evaluated" and isinstance(f1, (int,float)) else None
            verdict = ""
            if score is not None:
                verdict = "Review required" if result["review_required"] else "Not pass" if (critical and result["critical_mismatch"]) or score < threshold else "Pass"
            output.append(dict(**row, scoring_engine=engine, include_reference=include_reference, evaluation_status=status, evaluation_score=score, evaluation_result=verdict, **{n:(None if pure_f1 or (n == "reference_accuracy" and not include_reference) else result.get(n)) for n in names}, critical_mismatch=result.get("critical_mismatch"), review_required=result.get("review_required"), evaluation_reason=result.get("reason",entry.get("error","")), missing_points="\n".join(result.get("missing_points",[])), incorrect_points="\n".join(result.get("incorrect_points",[]))))
        for item,row in zip(output, records):
            result = cache.get(fingerprint(row),{}).get("result",{})
            for n in ("precision","recall","f1_score","precision_reason","recall_reason","f1_reason","summary"):
                item[n] = result.get(n)
            for n in ("tp","partial","fp","fn","ref","neutral"):
                item[n] = result.get("counts",{}).get(n)
            if not row["expected_answer"].strip() and row["generation_status"] in ("Success","Review"):
                item.update(evaluation_status="Skipped", evaluation_result="Review required", evaluation_reason="Missing ground truth")
        for item,row in zip(output,records):
            entry = cache.get(fingerprint(row),{})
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
            for idx,(pos,is_error) in imported_evaluations.items():
                item = output[idx]
                original = original_eval_frame.iloc[pos]
                for name in list(item):
                    col_idx = find_column(list(original_eval_frame.columns),(name,))
                    if col_idx is not None and name not in ("number","question","expected_answer","generated_answer","expected_reference","generated_reference","generation_status"):
                        value = original.iloc[col_idx]
                        item[name] = pd.to_numeric(value,errors="coerce") if name in ("evaluation_score","precision","recall","f1_score",*names,"tp","partial","fp","fn","ref","neutral") else value
                item["evaluation_status"] = "Evaluation Error" if is_error else "Evaluated"
                item["display_result"] = "Error" if is_error else item["evaluation_result"] or "Evaluated"
        report = pd.DataFrame(output)
        return report, output, cache
    report, output, cache = build_report()
    if report.empty:
        return
    @st.fragment(run_every=2)
    def live_overview_report():
        report, _, _ = build_report()
        scored = report[report["evaluation_score"].notna()]
        a,b,c = st.columns(3)
        a.metric("Evaluated", str(sum(report["evaluation_status"]=="Evaluated"))+" / "+str(len(report)))
        b.metric("Average score", f"{scored['evaluation_score'].mean():.2f}" if len(scored) else "—")
        c.metric("Pass rate", f"{(scored['evaluation_result']=='Pass').mean():.2%}" if len(scored) else "—")
        st.subheader("Overall Evaluation Report")
        verdict_cols = st.columns(3)
        for col, label in zip(verdict_cols, ("Pass","Not pass","Review required")):
            col.metric(label, int((report["evaluation_result"]==label).sum()))
        if len(scored):
            if pure_f1:
                means = scored[["precision","recall","f1_score"]].mean().dropna() * 100
            else:
                means = scored[[n for n in names if weights[n] > 0]].mean().dropna()
            if not means.empty:
                st.bar_chart(means, horizontal=True)
        verdict_counts = report["evaluation_result"].value_counts().reindex(["Pass","Not pass","Review required"], fill_value=0)
        st.bar_chart(verdict_counts)
        if evaluator_engine == "Hybrid NLG":
            cols = st.columns(3)
            for col,n in zip(cols,("precision","recall","f1_score")):
                avg = report[n].dropna()
                col.metric("Average "+n, f"{avg.mean():.2%}" if len(avg) else "—")
            st.dataframe(pd.DataFrame([{n:report[n].sum() for n in ("tp","partial","fp","fn","ref","neutral")}]), hide_index=True)
        if evaluator_engine == "Hybrid NLG":
            import altair as alt
            st.subheader("Precision, Recall & F1 Score Trend")
            metrics = ["precision", "recall", "f1_score"]
            trend = report.loc[report["evaluation_status"] == "Evaluated", ["number", *metrics]].copy()
            for field in metrics:
                trend[field] = pd.to_numeric(trend[field], errors="coerce")
            trend = trend.dropna(subset=metrics)
            trend["_number_sort"] = pd.to_numeric(trend["number"], errors="coerce")
            trend = trend.sort_values("_number_sort", kind="stable", na_position="last")
            controls = st.columns(2)
            with controls[0]:
                scope = st.selectbox("Trend range", ["All evaluated questions", "Latest 100 questions"], key="ev_trend_scope")
            with controls[1]:
                smooth = st.checkbox("Moving average (10 evaluated questions)", value=False, key="ev_trend_smooth")
            if trend.empty:
                st.info("The trend will appear when the first question is evaluated.")
            else:
                trend[metrics] = trend[metrics] * 100
                if smooth:
                    trend[metrics] = trend[metrics].rolling(10, min_periods=1).mean()
                if scope == "Latest 100 questions":
                    trend = trend.tail(100)
                trend["_position"] = range(len(trend))
                trend["Question"] = trend["number"].astype(str)
                labels = {"precision":"Precision", "recall":"Recall", "f1_score":"F1 Score"}
                colors = {"precision":"#3979C3", "recall":"#169B76", "f1_score":"#8155BC"}
                for field in metrics:
                    label = labels[field]
                    with st.container(border=True):
                        st.markdown(f"**{label} Trend**")
                        plot = trend[["_position", "Question", field]].rename(columns={field:"Score"})
                        line = alt.Chart(plot).mark_line(color=colors[field], point=len(trend) <= 100).encode(
                            x=alt.X("Question:O", sort=alt.SortField(field="_position", order="ascending"), title="Question No.", axis=alt.Axis(labelOverlap=True)),
                            y=alt.Y("Score:Q", scale=alt.Scale(domain=[0,100]), title="Score (%)"),
                            order=alt.Order("_position:Q"),
                            tooltip=["Question:O", alt.Tooltip("Score:Q", title=label+" (%)", format=".2f")]
                        ).properties(height=260)
                        st.altair_chart(line.interactive(bind_y=False), use_container_width=True, key=f"ev_trend_chart_{field}")
                st.caption(f"{len(trend)} evaluated questions · Updates every 2 seconds · " + ("10-question moving average" if smooth else "Individual scores"))
        else:
            st.caption("Precision / Recall / F1 trend is available for Hybrid NLG and Key Point F1 only.")
    with overview_tab:
        with st.container(border=True):
            st.markdown("**Export Overview Dashboard**")
            st.caption("Exports a fresh snapshot of the evaluation summary and metric trends.")
            def export_overview(format):
                latest, _, _ = build_report()
                scope = st.session_state.get("ev_trend_scope","All evaluated questions")
                smooth = st.session_state.get("ev_trend_smooth",False)
                export = dashboard_pdf if format == "pdf" else dashboard_excel
                return export(latest,engine,include_reference,threshold,scope,smooth,weights)
            pdf_col,xlsx_col = st.columns(2)
            pdf_col.download_button("Export Dashboard PDF",data=lambda: export_overview("pdf"),file_name="evaluation_dashboard.pdf",mime="application/pdf",key="ev_overview_pdf",on_click="ignore")
            xlsx_col.download_button("Export Dashboard Excel",data=lambda: export_overview("xlsx"),file_name="evaluation_dashboard.xlsx",mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",key="ev_overview_xlsx",on_click="ignore")
        live_overview_report()
    @st.fragment(run_every=2)
    def live_results_table():
        report, _, _ = build_report()
        st.subheader("Testing Results · Live")
        search = st.text_input("Search question / number", key="ev_search")
        status_filter = st.selectbox("Filter status", ["All","Pass","Not pass","Review required","Evaluation Error","Pending","Running","Skipped"], key="ev_filter")
        # Sort numerically (1, 2, 10), not lexicographically (1, 10, 2).
        visible = report.assign(
            _number_sort=pd.to_numeric(report["number"], errors="coerce")
        ).sort_values("_number_sort", kind="stable", na_position="last").drop(columns="_number_sort")
        if search.strip():
            mask = report["question"].astype(str).str.contains(search.strip(),case=False,regex=False) | report["number"].astype(str).str.contains(search.strip(),case=False,regex=False)
            visible = visible[mask]
        if status_filter != "All":
            visible = visible[(visible["evaluation_result"] == status_filter) | (visible["evaluation_status"] == status_filter)]
        matched_count = len(visible)
        page_controls, page_nav = st.columns([1, 2])
        with page_controls:
            page_size = st.selectbox("Rows per page", ["All", 50, 100, 200], key="ev_results_page_size")
        if page_size == "All":
            st.caption(f"Showing all {matched_count} matching questions / {len(report)} total. Sorted by No. (ascending).")
        else:
            page_count = max(1, (matched_count + page_size - 1) // page_size)
            if st.session_state.get("ev_results_page", 1) > page_count:
                st.session_state["ev_results_page"] = page_count
            with page_nav:
                page = st.number_input("Page", min_value=1, max_value=page_count, value=1, step=1, key="ev_results_page")
            start = (int(page) - 1) * page_size
            visible = visible.iloc[start:start+page_size]
            st.caption(f"Showing rows {start+1 if matched_count else 0}–{min(start+page_size, matched_count)} of {matched_count} matching questions / {len(report)} total · Page {page}/{page_count} · Sorted by No. (ascending).")
        st.caption("Updates every 2 seconds. Export includes all questions.")
        first = ["display_result","number","error_type","error_detail","retry_count","evaluation_score","precision","recall","f1_score","question","expected_answer","generated_answer"]
        ordered = first + [c for c in visible.columns if c not in first]
        colors = {"Pass":"#16803c","Not pass":"#dc2626","Error":"#dc2626","Review required":"#d97706","Running":"#2563eb","Pending":"#64748b","Skipped":"#64748b"}
        styled = visible[ordered].style.map(lambda v: "color: "+colors.get(v,"#d97706" if str(v).startswith(("Retrying","Waiting for Retry","Finalizing Error")) else "#64748b")+"; font-weight: bold", subset=["display_result"]).map(lambda v: "color: #dc2626" if v else "", subset=["error_type","error_detail"])
        st.dataframe(styled, hide_index=True, use_container_width=True, height=650, key="ev_results_sorted_v241", column_config={"display_result":st.column_config.TextColumn("Evaluation Result", pinned=True),"number":st.column_config.TextColumn("No.", pinned=True),"error_type":"Error Type","error_detail":"Error Detail"})
    with results_tab:
        live_results_table()
    with cards_tab:
        if st.session_state.get("ev_inspect",0) not in range(len(output)):
            st.session_state["ev_inspect"] = 0
        def move_card(delta):
            st.session_state["ev_inspect"] = max(0,min(len(output)-1,st.session_state.get("ev_inspect",0)+delta))
        prev, position, nxt = st.columns([1,4,1])
        prev.button("Previous", key="ev_prev", on_click=move_card, args=(-1,), disabled=st.session_state.get("ev_inspect",0)==0)
        nxt.button("Next", key="ev_next", on_click=move_card, args=(1,), disabled=st.session_state.get("ev_inspect",0)==len(output)-1)
        selected = position.selectbox("Inspect evaluation", range(len(output)), format_func=lambda i: str(output[i]["number"])+". "+output[i]["question"][:80], key="ev_inspect")
        details = cache.get(fingerprint(records[selected]),{}).get("result",{})
        with st.expander("Export Report Cards (PDF / Excel)",expanded=True):
            pdf_mode = st.selectbox("Export scope",["Current card","All evaluated cards","Selected cards","By result"],key="ev_pdf_mode")
            pdf_indices = [selected]
            if pdf_mode == "All evaluated cards":
                pdf_indices = [i for i,c in enumerate(output) if c.get("evaluation_status") == "Evaluated"]
            elif pdf_mode == "Selected cards":
                pdf_indices = st.multiselect("Select questions",range(len(output)),format_func=lambda i: str(output[i]["number"])+". "+output[i]["question"][:70],key="ev_pdf_selected")
            elif pdf_mode == "By result":
                verdicts = st.multiselect("Results",["Pass","Not pass","Review required","Error"],default=["Pass"],key="ev_pdf_verdicts")
                pdf_indices = [i for i,c in enumerate(output) if c.get("display_result") in verdicts]
            st.caption(f"{len(pdf_indices)} card(s) · A4 PDF / Excel · local processing")
            if pdf_indices:
                def selected_export_cards():
                    _, latest, fresh_cache = build_report()
                    return [(latest[i],fresh_cache.get(fingerprint(records[i]),{}).get("result",{})) for i in pdf_indices]
                pdf_col,xlsx_col = st.columns(2)
                pdf_col.download_button("Export PDF",data=lambda: build_card_pdf(selected_export_cards(),weights),file_name="evaluation_report_cards.pdf",mime="application/pdf",key="ev_pdf_export",on_click="ignore")
                xlsx_col.download_button("Export Excel",data=lambda: cards_excel(selected_export_cards(),weights),file_name="evaluation_report_cards.xlsx",mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",key="ev_cards_excel",on_click="ignore")
                st.caption("PDF uses installed Edge/Chrome when available; Playwright is an optional fallback.")
            else:
                st.info("No matching cards to export.")
        render_evaluation_card(output[selected],weights,names,details)
    def build_export():
        report, _, cache = build_report()
        scored = report[report["evaluation_score"].notna()]
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as writer:
            if original_eval_frame is not None and resume_eval:
                merged = original_eval_frame.copy().astype(object)
                valid_positions = [i for i in range(len(merged)) if str(merged.iloc[i][q]).strip()]
                for name in report.columns:
                    if name in ("question","expected_answer","generated_answer","expected_reference","generated_reference","generation_status","number"):
                        continue
                    idx = find_column(list(merged.columns),(name,))
                    if idx is None:
                        merged[name] = ""
                        idx = len(merged.columns)-1
                    for row_idx,pos in enumerate(valid_positions):
                        if row_idx not in imported_evaluations:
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
    with results_tab:
        if valid:
            st.download_button("Export Excel", data=build_export, file_name="evaluation_results.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key="ev_export", on_click="ignore")
        st.caption("Adjust weights to recalculate cached judgments. Changing reference evaluation mode requires fresh judgments. Local checkpoint is saved for recovery.")

    def auto_tick():
        # Run automatic evaluation from the small live fragment, not from a full UI rerun.
        if source != "Current testing results" or mode == "Manual" or worker.paused:
            return
        if worker.thread and worker.thread.is_alive():
            return
        if not valid or not key.strip() or not endpoint.startswith("https://") or (is_openai and not model):
            return
        current_job = st.session_state.get("job")
        if current_job is not current:
            return
        fresh = current_job.snapshot()
        if mode == "Automatic after batch" and ((current_job.thread and current_job.thread.is_alive()) or any(r["status"] in ("Pending","Running") for r in fresh)):
            return
        work = []
        with worker.lock:
            for i,r in enumerate(fresh,1):
                if r["status"] not in ("Success","Review") or response_failure(r["answer"]):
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
    return auto_tick
