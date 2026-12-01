import io
import time
import uuid
import threading
from pathlib import Path
import pandas as pd
import requests
import streamlit as st
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

st.set_page_config(page_title="GenAI Testing Studio", page_icon="🧪", layout="wide")

def export(rows):
    wb = Workbook()
    ws = wb.active
    ws.title = "Results"
    cols = ["question", "answer", "seconds", "status", "error"]
    ws.append(cols)
    for i, row in enumerate(rows, 2):
        for j, key in enumerate(cols, 1):
            value = row.get(key, "")
            cell = ws.cell(i, j)
            if isinstance(value, str):
                cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)[:32767]
                cell.data_type = "s"
            else:
                cell.value = value
    ws.freeze_panes = "A2"
    for col, width in zip("ABCDE", [65, 100, 15, 15, 45]):
        ws.column_dimensions[col].width = width
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()

class Job:
    def __init__(self, questions):
        self.rows = [dict(question=q, answer="", seconds=0, status="Pending", error="") for q in questions]
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread = None
        self.failure = ""
        self.path = Path("results") / (uuid.uuid4().hex + ".xlsx")

    def snapshot(self):
        with self.lock:
            return [r.copy() for r in self.rows]

    def save(self):
        self.path.parent.mkdir(exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_bytes(export(self.snapshot()))
        tmp.replace(self.path)

    def run(self, url, key, model, timeout, delay):
        self.failure = ""
        for row in self.rows:
            if self.stop.is_set():
                break
            if row["status"] != "Pending":
                continue
            start = time.monotonic()
            with self.lock:
                row["status"] = "Running"
            try:
                headers = {"Authorization": "Bearer " + key} if key else {}
                response = requests.post(url, headers=headers, json={"model": model, "messages": [{"role": "user", "content": row["question"]}], "stream": False}, timeout=timeout, allow_redirects=False)
                if response.status_code != 200:
                    raise ValueError("HTTP " + str(response.status_code))
                answer = response.json()["choices"][0]["message"]["content"]
                if not isinstance(answer, str):
                    raise ValueError("Response content is not text")
                update = dict(answer=answer, status="Success", error="")
            except Exception as exc:
                update = dict(status="Error", error=type(exc).__name__ + (": " + str(exc) if isinstance(exc, ValueError) else ""))
            with self.lock:
                row.update(update, seconds=round(time.monotonic()-start, 2))
            try:
                self.save()
            except OSError:
                self.failure = "Checkpoint failed. Export results before closing."
                break
            if self.stop.wait(delay):
                break

st.title("GenAI Testing Studio")
st.caption("Batch question testing · Local workspace")
job = st.session_state.get("job")
active = bool(job and job.thread and job.thread.is_alive())
with st.sidebar:
    st.header("Connection")
    url = st.text_input("Chat completions endpoint", placeholder="https://your-server/v1/chat/completions", disabled=active)
    key = st.text_input("API key", type="password", disabled=active)
    model = st.text_input("Model / expert ID", disabled=active)
    timeout = st.number_input("Request timeout (seconds)", 5, 600, 120, disabled=active)
    delay = st.number_input("Delay between requests (seconds)", 0.0, 60.0, 1.0, disabled=active)
    st.caption("OpenAI-compatible, non-streaming API only. Credentials are not saved to disk.")

uploaded = st.file_uploader("Upload question workbook", type=["xlsx"], disabled=active)
questions = []
if uploaded:
    try:
        book = pd.ExcelFile(uploaded, engine="openpyxl")
        sheet = st.selectbox("Worksheet", book.sheet_names, disabled=active)
        df = book.parse(sheet)
        if len(df.columns):
            column = st.selectbox("Question column", list(df.columns), disabled=active)
            questions = [str(q).strip() for q in df[column].dropna() if str(q).strip()]
            st.caption(f"{len(questions)} questions loaded")
            st.dataframe(df.head(5), use_container_width=True)
    except Exception as exc:
        st.error("Cannot read workbook: " + type(exc).__name__)

def launch(job):
    job.stop.clear()
    job.thread = threading.Thread(target=job.run, args=(url, key, model, timeout, delay), daemon=True)
    job.thread.start()

ready = url.startswith(("https://", "http://localhost:", "http://127.0.0.1:")) and bool(model.strip())
a,b,c = st.columns(3)
if a.button("Start new test", disabled=active or not questions or not ready, type="primary"):
    job = Job(questions)
    job.save()
    st.session_state.job = job
    launch(job)
    st.rerun()
if b.button("Stop after current request", disabled=not active):
    job.stop.set()
if c.button("Resume pending", disabled=active or not job or not ready or not any(r["status"]=="Pending" for r in job.snapshot())):
    launch(job)
    st.rerun()

@st.fragment(run_every=1)
def dashboard():
    job = st.session_state.get("job")
    if not job:
        st.info("Upload an Excel file and configure the API to begin.")
        return
    rows = job.snapshot()
    ok = sum(r["status"]=="Success" for r in rows)
    errors = sum(r["status"]=="Error" for r in rows)
    done = ok + errors
    cols = st.columns(4)
    for col, label, value in zip(cols, ["Total", "Success", "Errors", "Remaining"], [len(rows), ok, errors, len(rows)-done]):
        col.metric(label, value)
    st.progress(done / len(rows))
    if job.failure:
        st.error(job.failure)
    st.dataframe(pd.DataFrame(rows), use_container_width=True)
    st.download_button("Export Excel", export(rows), "test_results.xlsx")
    st.caption("Local checkpoint: " + str(job.path))
    if active and not job.thread.is_alive():
        st.rerun()
dashboard()
