"""Evaluation workspace composition; delegates rendering and domain operations."""
import json
import time
from urllib.parse import urlsplit
import streamlit as st
from studio.config import PROJECT_ROOT, VERSION
from studio.evaluation.client import build_evaluation_request
from studio.evaluation.worker import EvaluationWorker
from studio.evaluation.controller import evaluation_fingerprint, automatic_tick
from studio.evaluation.report_builder import build_evaluation_report
from studio.evaluation.resume import restore_details
from studio.reports.evaluation_workbook import export_evaluation_workbook
from studio.ui.evaluation_config import render_configuration
from studio.ui.evaluation_source import render_source
from studio.ui.evaluation_overview import render_overview
from studio.ui.evaluation_results import live_results_table
from studio.ui.evaluation_cards import render_cards
from studio.ui.evaluation_progress import evaluation_live_dashboard


def evaluation_workspace():
    css = (PROJECT_ROOT / "studio/assets/styles/evaluation.css").read_text(encoding="utf-8")
    st.markdown(f'<style>{css}</style><div class="evaluation-studio-heading"><span class="evaluation-studio-icon">✦</span>AI Evaluation Studio · V{VERSION}</div>', unsafe_allow_html=True)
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
        debug_enabled = st.checkbox('Enable Evaluator API Debug',key='ev_debug_enabled',disabled=bool(existing_worker and existing_worker.thread and existing_worker.thread.is_alive()))
        settings = render_configuration(existing_worker)
        engine, pure_f1, evaluator_engine, names, profile, include_reference, weights, valid, threshold, critical, api_type, is_openai, endpoint, key, model, system_prompt, timeout, response_mode, ev_policy, mode = (settings.engine, settings.pure_f1, settings.evaluator_engine, settings.names, settings.profile, settings.include_reference, settings.weights, settings.valid, settings.threshold, settings.critical, settings.api_type, settings.is_openai, settings.endpoint, settings.key, settings.model, settings.system_prompt, settings.timeout, settings.response_mode, settings.ev_policy, settings.mode)
        selected_source = render_source(pure_f1, include_reference, settings)
        if selected_source is None:
            return
        source, records, imported_evaluations, original_eval_frame, original_eval_sheets, current, expected, ref, resume_eval, q = (selected_source.source, selected_source.records, selected_source.imported_evaluations, selected_source.original_eval_frame, selected_source.original_eval_sheets, selected_source.current, selected_source.expected, selected_source.ref, selected_source.resume_eval, selected_source.q)
    worker = st.session_state.get("evaluation_worker")
    if worker is None:
        worker = EvaluationWorker()
        st.session_state["evaluation_worker"] = worker
    worker.debug.configure(debug_enabled)
    # Fixed input rows and imported evidence are immutable during this workspace run.
    known_tokens = {id(row): evaluation_fingerprint(row, evaluator_engine, api_type, endpoint, model, system_prompt, key, include_reference) for row in records}
    def fingerprint(row):
        token = known_tokens.get(id(row))
        return token if token is not None else evaluation_fingerprint(row, evaluator_engine, api_type, endpoint, model, system_prompt, key, include_reference)
    imported_details = {idx: restore_details(original_eval_sheets, records[idx]['number']) for idx in imported_evaluations}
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
        return build_evaluation_report(worker, records, fingerprint, eligible, weights, valid, pure_f1, critical, threshold, engine, include_reference, names, api_type, model, original_eval_frame, imported_evaluations, original_eval_sheets, imported_details)
    report, output, cache = build_report()
    if report.empty:
        return
    with overview_tab:
        render_overview(build_report, engine, include_reference, threshold, weights, pure_f1, names, evaluator_engine)
    with results_tab:
        live_results_table(build_report)
    with cards_tab:
        render_cards(output, cache, fingerprint, records, build_report, weights, names)
    def build_export():
        return export_evaluation_workbook(build_report, original_eval_frame, resume_eval, q, imported_evaluations, weights, pure_f1, include_reference, threshold, critical, profile, engine, mode, response_mode, endpoint, api_type, model, records, fingerprint, original_eval_sheets)
    with results_tab:
        if valid:
            st.download_button("Export Excel", data=build_export, file_name="evaluation_results.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key="ev_export", on_click="ignore")
        st.caption("Adjust weights to recalculate cached judgments. Changing reference evaluation mode requires fresh judgments. Local checkpoint is saved for recovery.")

    def auto_tick():
        return automatic_tick(worker, source, mode, valid, key, endpoint, is_openai, model, st.session_state.get("job"), current, expected, ref, fingerprint, evaluator_engine, timeout, response_mode, api_type, system_prompt, ev_policy, include_reference)
    return auto_tick
