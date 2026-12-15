"""ui / generation."""

import base64
from io import BytesIO
from PIL import Image
import time
import threading
import pandas as pd
import requests
import streamlit as st
from studio.config import PROJECT_ROOT
from studio.core.api import openai_endpoint
from studio.generation.workbook import RESULT_ALIASES, find_column, imported_testing_row, export
from studio.generation.worker import Job
from studio.ui.controls import retry_config, model_picker

@st.cache_data(show_spinner=False, max_entries=4)
def workbook_sheet_names(content):
    with pd.ExcelFile(BytesIO(content), engine="openpyxl") as book:
        return book.sheet_names


@st.cache_data(show_spinner=False, max_entries=4)
def load_question_sheet(content, sheet):
    with pd.ExcelFile(BytesIO(content), engine="openpyxl") as book:
        return book.parse(sheet)


def render_generation_controls():
    logo = PROJECT_ROOT / "softnix-logo.png"
    if logo.exists():
        st.image(str(logo), width=150)
    else:
        st.caption("SOFTNIX")
    st.title("GenAI Testing Studio")
    st.caption("Batch question testing · Local workspace · V2.5.5")
    job = st.session_state.get("job")
    active = bool(job and job.thread and job.thread.is_alive())
    with st.sidebar:
        st.header("Connection")
        mode = st.selectbox("API type", ["Softnix Default API", "OpenAI Compatible API"], disabled=active)
        default = mode == "Softnix Default API"
        endpoint = "https://genai.softnix.ai/external/api/chat-messages" if default else "https://genai.softnix.ai/external/openai/chat/completions"
        url = st.text_input("API endpoint", value=endpoint, key="url_" + mode, disabled=active)
        key = st.text_input("API key", type="password", key="key_" + mode, disabled=active)
        identity = st.text_input("Identity key", value="testing-studio", disabled=active) if default else ""
        model = model_picker(url,key,"gen_openai",active) if not default else ""
        system_prompt = st.text_area("System Prompt (optional)", key="gen_system_prompt", disabled=active) if not default else ""
        streaming = st.checkbox("Enable streaming", value=not default, disabled=active)
        if not default and not model:
            st.caption("Enter a Model ID to enable testing.")
        timeout = st.number_input("Request timeout (seconds)", 5, 600, 300, disabled=active)
        delay = st.number_input("Delay between requests (seconds)", 0.0, 60.0, 1.0, disabled=active)
        debug_enabled = st.checkbox('Enable Generator API Debug',key='gen_debug_enabled',disabled=active)
        st.subheader("Retry settings")
        gen_policy = retry_config("gen_retry",active)
        gen_policy["stream_fallback"] = st.checkbox("Fallback to blocking on stream failure",value=True,key="gen_stream_fallback",disabled=active or not streaming)
        gen_policy["keep_blocking"] = st.checkbox("Keep blocking for remaining batch after successful fallback",value=False,key="gen_keep_blocking",disabled=active or not streaming or not gen_policy["stream_fallback"])
        st.caption("Each question starts a new conversation. Credentials are not saved to disk.")

    uploaded = st.file_uploader("Upload question workbook", type=["xlsx"], disabled=active)
    questions = []
    resume_testing = False
    resume_retry_statuses = []
    source_columns, source_rows, source_indices = [], [], []
    if uploaded:
        try:
            content = uploaded.getvalue()
            with st.spinner("Reading workbook sheet names..."):
                sheets = workbook_sheet_names(content)
            sheet = st.selectbox("Worksheet", sheets, disabled=active)
            with st.spinner("Loading worksheet — large Excel files may take longer..."):
                df = load_question_sheet(content, sheet)
            if not len(df.columns):
                st.warning("This worksheet has no readable columns. Select another worksheet.")
            if len(df.columns):
                default_question = find_column(list(df.columns), ("question","คำถาม","questions"))
                column = st.selectbox("Question column", list(df.columns), index=default_question if default_question is not None else 0, disabled=active)
                source_columns = [str(c) for c in df.columns]
                source_rows = df.astype(object).where(pd.notna(df), None).values.tolist()
                source_indices = [i for i, q in enumerate(df[column]) if pd.notna(q) and str(q).strip()]
                questions = [str(df[column].iloc[i]).strip() for i in source_indices]
                has_answers = find_column(source_columns,RESULT_ALIASES["answer"]) is not None
                resume_testing = st.radio("Testing run mode",["Resume from Excel","Start new test"],index=0 if has_answers else 1,horizontal=True,disabled=active) == "Resume from Excel"
                if resume_testing:
                    resume_retry_statuses = st.multiselect("Also retry existing rows",["Error","Fail","Review"],disabled=active)
                    imported = [imported_testing_row(source_columns,source_rows[i]) for i in source_indices]
                    remaining = sum(x["status"] == "Pending" or x["status"] in resume_retry_statuses for x in imported)
                    st.info(f"{len(imported)-remaining} existing results preserved · {remaining} questions to run")
                st.caption(f"{len(questions)} questions loaded")
                preview = df.head(5).copy()
                preview = preview.map(lambda v: v[:500] + "…" if isinstance(v,str) and len(v)>500 else v)
                st.dataframe(preview, use_container_width=True)
        except Exception as exc:
            st.error("Cannot read workbook: " + type(exc).__name__ + ": " + str(exc)[:300])

    def launch(job):
        job.debug.configure(debug_enabled)
        job.stop.clear()
        job.service_label = model or "Waiting for service name from API"
        job.run_started = time.monotonic()
        def worker():
            try:
                job.run(url if default else openai_endpoint(url), key, model, timeout, delay, mode, identity, streaming, system_prompt, gen_policy)
            finally:
                with job.lock:
                    job.total_elapsed += time.monotonic() - job.run_started
                    job.run_started = None
        job.thread = threading.Thread(target=worker, daemon=True)
        job.thread.start()

    ready = url.startswith(("https://", "http://localhost:", "http://127.0.0.1:")) and bool(key.strip()) and bool((identity if default else model).strip())
    a,b,c,d,e,f,g = st.columns(7)
    if a.button("Resume from Excel" if resume_testing else "Start new test", disabled=active or not questions or not ready, type="primary"):
        job = Job(questions, source_columns, source_rows, source_indices,resume_testing,resume_retry_statuses)
        job.save()
        st.session_state.job = job
        launch(job)
        st.rerun()
    if b.button("Stop after current request", disabled=not active):
        job.stop.set()
    if c.button("Resume pending", disabled=active or not job or not ready or not any(r["status"]=="Pending" for r in job.snapshot())):
        launch(job)
        st.rerun()

    for button_col, label, statuses in [(d, "Retry errors", ("Error",)), (e, "Retry failed", ("Fail",)), (f, "Retry all unsuccessful", ("Fail", "Error")), (g, "Retry review", ("Review",))]:
        if button_col.button(label, disabled=active or not job or not ready or not any(r["status"] in statuses for r in job.snapshot())):
            with job.lock:
                for row in job.rows:
                    if row["status"] in statuses:
                        row.update(status="Pending", error="", answer="", references="", raw_answer="", source_documents="", seconds=0, http_status=None)
            launch(job)
            st.rerun()

    # Keep the image outside the refreshing fragment so its animation is not reset.
    cat_path = PROJECT_ROOT / "fat-cat.gif"
    cat_uri = ""
    if active and cat_path.exists():
        try:
            with Image.open(cat_path) as image:
                animated = getattr(image, "n_frames", 1) > 1
            cat_uri = "data:image/gif;base64," + base64.b64encode(cat_path.read_bytes()).decode("ascii")
            if not animated:
                st.caption("fat-cat.gif has only one frame; replace it with an animated GIF.")
        except (OSError, ValueError):
            st.caption("Unable to read fat-cat.gif.")

    if active:
        timer_area, mascot_area = st.columns([4, 1])
        with timer_area:
            st.caption("Batch test running — live progress below")
        with mascot_area:
            if cat_uri:
                st.markdown('<img src="' + cat_uri + '" width="180" alt="Working cat">', unsafe_allow_html=True)
            else:
                st.markdown("## 🐈")

@st.fragment(run_every=1)
def dashboard():
    job = st.session_state.get("job")
    if not job:
        st.info("Upload an Excel file and configure the API to begin.")
        return
    with job.lock:
        rows = [r.copy() for r in job.rows]
        request_started = job.request_started
        request_phase = job.request_phase
        streak = list(job.consecutive_failures)
        failure = job.failure
        total_elapsed = job.total_elapsed + (time.monotonic() - job.run_started if job.run_started is not None else 0)
    with st.container():
        if len(streak) >= 4:
            st.error("CRITICAL ERROR — TESTING STOPPED: 4 consecutive questions failed. Check the API before resuming.\n\n" + "\n".join(f"Question {number}: {detail}" for number, detail in streak))
        elif len(streak) == 3:
            st.warning("3 consecutive unsuccessful questions (Fail or Error). One more will stop testing.")
        elif failure:
            st.error(failure)
        else:
            st.caption("Live testing report · updates every second")
    service = next((r["service_name"] for r in reversed(rows) if r.get("service_name")), job.service_label)
    st.markdown("**Active service:** " + service)
    finished = [r for r in rows if r["status"] in ("Success", "Review", "Fail", "Error")]
    t1, t2 = st.columns(2)
    t1.metric("Total elapsed time", f"{int(total_elapsed)//3600:02d}:{int(total_elapsed)//60%60:02d}:{int(total_elapsed)%60:02d}")
    t2.metric("Average time / completed question", f"{sum(r['seconds'] for r in finished)/len(finished):.2f} s" if finished else "—")
    running = next(((i, r) for i, r in enumerate(rows, 1) if r["status"] == "Running"), None)
    elapsed = max(0, int(time.monotonic() - request_started)) if running and request_started is not None else 0
    with st.container(border=True):
        if running:
            status_text = f"Processing question {running[0]} of {len(rows)}"
        elif job.thread and job.thread.is_alive():
            status_text = "Working — saving results or preparing the next question"
        elif failure:
            status_text = "Testing stopped"
        elif all(r["status"] in ("Success", "Review", "Fail", "Error") for r in rows):
            status_text = "Testing finished. Results are ready to export."
        else:
            status_text = "Testing paused. Resume pending questions to continue."
        st.markdown("**"+status_text+"**")
        current_row = running[1] if running else {}
        attempt_start = current_row.get("attempt_started")
        retry_at = current_row.get("retry_at")
        timer1,timer2,timer3,timer4 = st.columns(4)
        timer1.metric("Total question time", f"{elapsed // 60:02d}:{elapsed % 60:02d}" if running else "—")
        timer2.metric("Current attempt", f"{max(0,time.monotonic()-attempt_start):.0f}s" if running and attempt_start is not None else "—")
        timer3.metric("Response mode",current_row.get("response_mode","—"))
        timer4.metric("Retry count",current_row.get("retry_count",0) if running else "—")
        st.write(current_row.get("question","—"))
        countdown = f" | {max(0,int(retry_at-time.monotonic()+0.999))}s remaining" if retry_at is not None else ""
        st.caption((request_phase+countdown) if running else status_text)
        st.caption(f"Received characters: {current_row.get('received_chars',0)}")
        st.dataframe(pd.DataFrame(current_row.get("retry_history",[]),columns=["attempt","error_type","error","retry_in","response_mode","next_response_mode","attempt_seconds","partial_chars"]),hide_index=True,use_container_width=True)
    ok = sum(r["status"]=="Success" for r in rows)
    errors = sum(r["status"]=="Error" for r in rows)
    fails = sum(r["status"]=="Fail" for r in rows)
    reviews = sum(r["status"]=="Review" for r in rows)
    done = ok + errors + fails + reviews
    cols = st.columns(6)
    for col, label, value in zip(cols, ["Total", "Success", "Review", "Failed", "Errors", "Remaining"], [len(rows), ok, reviews, fails, errors, len(rows)-done]):
        col.metric(label, value)
    st.progress(done / len(rows) if rows else 0.0)
    rate1, rate2, rate3 = st.columns(3)
    rate1.metric("Success rate", f"{ok/done:.2%}" if done else "—")
    rate2.metric("Failure rate (Fail + Error)", f"{(fails+errors)/done:.2%}" if done else "—")
    rate3.metric("Review rate", f"{reviews/done:.2%}" if done else "—")
    failed = [{"Question no.": i, "Excel row": r["source_index"] + 2, "Question": r["question"], "Status": r["status"], "Error": r["error"], "Seconds": r["seconds"]} for i, r in enumerate(rows, 1) if r["status"] in ("Fail", "Error")]
    with st.expander(f"Failed questions ({len(failed)})", expanded=False):
        st.dataframe(pd.DataFrame(failed,columns=["Question no.","Excel row","Question","Status","Error","Seconds"]), hide_index=True, use_container_width=True)
    review_rows = [{"Question no.": i, "Excel row": r["source_index"] + 2, "Question": r["question"], "Reason": r["error"]} for i,r in enumerate(rows,1) if r["status"] == "Review"]
    with st.expander(f"Questions requiring review ({len(review_rows)})", expanded=False):
        st.dataframe(pd.DataFrame(review_rows,columns=["Question no.","Excel row","Question","Reason"]), hide_index=True, use_container_width=True)
    view = pd.DataFrame([{**r,"error_type":r.get("error_type",""),"retry_count":r.get("retry_count",0)} for r in rows])[["status", "error_type", "error", "retry_count", "question", "answer", "references"]]
    st.dataframe(view.style.map(lambda v: {"Success": "color: #16803c", "Review": "color: #d97706", "Fail": "color: #a16207", "Error": "color: #dc2626"}.get(v, ""), subset=["status"]), use_container_width=True, hide_index=True, column_config={"status": st.column_config.TextColumn("Status", width="small", pinned=True)})
    labels = ["{}. {}".format(i + 1, row["question"][:90]) for i, row in enumerate(rows)]
    selected = st.selectbox("Inspect question", range(len(rows)), format_func=labels.__getitem__)
    with st.expander("Full answer / error / citations"):
        st.write(rows[selected]["question"])
        st.write(rows[selected].get("answer", ""))
        if rows[selected].get("error"):
            st.error(rows[selected]["error"])
        if rows[selected].get("retry_history"):
            st.markdown("**Retry history**")
            st.dataframe(pd.DataFrame(rows[selected]["retry_history"]),hide_index=True)
        st.markdown("**References**")
        st.text(rows[selected].get("references") or "No explicit reference section found")
        st.markdown("**Source documents (API)**")
        st.text(rows[selected].get("source_documents") or "No document names returned by API")
        st.markdown("**Original answer**")
        st.text(rows[selected].get("raw_answer", ""))
        if rows[selected].get("partial_response"):
            st.warning("Incomplete response from an interrupted attempt (not a completed answer).")
            st.text(rows[selected]["partial_response"])
        st.markdown("**Raw citations (including tools)**")
        st.text(rows[selected].get("citations", ""))
    st.caption("Local checkpoint: " + str(job.path))
    st.caption("Testing results update automatically every second.")

def testing_export():
    job = st.session_state.get("job")
    if job is None:
        return
    st.download_button("Export Excel", data=lambda: export(job.snapshot(),job.source_columns,job.source_rows), file_name="test_results.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key="gen_export", on_click="ignore")


# Independent evaluation workspace; generation results are never overwritten.
