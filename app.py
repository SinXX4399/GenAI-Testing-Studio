import io
from email.utils import parsedate_to_datetime
import base64
from PIL import Image
import json
import re
import time
import uuid
import threading
from pathlib import Path
import pandas as pd
import requests
import streamlit as st
from openpyxl import Workbook
from openpyxl.styles import PatternFill, Font, Alignment
from openpyxl.utils import get_column_letter
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

st.set_page_config(page_title="GenAI Testing Studio", page_icon="🧪", layout="wide")

class RetryHTTPError(ValueError):
    def __init__(self, status, retry_after=None):
        self.status = status
        self.retry_after = retry_after
        super().__init__(f"HTTP {status}" + (": Gateway timed out waiting for AI server" if status == 524 else ""))

class AIResponseError(ValueError):
    pass

def retry_kind(exc):
    if isinstance(exc, AIResponseError):
        return "AI Response Error"
    code = getattr(exc,"status",None)
    if code is not None:
        return "Gateway Timeout" if code in (504,524) else "Rate Limit" if code == 429 else "Authentication Error" if code in (401,403) else "API Error"
    if isinstance(exc, requests.exceptions.Timeout):
        return "Timeout"
    if isinstance(exc, requests.exceptions.ConnectionError):
        return "Connection Error"
    if isinstance(exc, requests.exceptions.ChunkedEncodingError):
        return "Interrupted Stream"
    if isinstance(exc, json.JSONDecodeError):
        return "JSON Error"
    msg = str(exc).lower()
    if "counts" in msg:
        return "Count Mismatch"
    if any(x in msg for x in ("key point","gt match","ai match","gt id","ai id","classification")):
        return "Key Point Error"
    if "stream" in msg or "finish_reason" in msg:
        return "Streaming Error"
    if isinstance(exc,(ValueError,KeyError,TypeError,IndexError)):
        return "Schema Error"
    return type(exc).__name__

def safe_error(exc, key):
    detail = str(exc)
    if key:
        detail = detail.replace(key,"[REDACTED]")
    return type(exc).__name__ + ": " + detail[:500]

def retry_delay(exc, attempt, policy, repairs=0):
    if attempt >= policy["max_retries"]:
        return None
    code = getattr(exc,"status",None)
    kind = retry_kind(exc)
    repair = code is None and kind in ("JSON Error","Schema Error","Count Mismatch","Key Point Error")
    if repair:
        if not policy["repair"] or repairs >= 1:
            return None
    elif code is not None:
        if code not in (429,500,502,503,504,524):
            return None
    elif kind not in ("Timeout","Connection Error","Interrupted Stream","Streaming Error","AI Response Error"):
        return None
    base = max(policy["delay"],10 if code == 524 else 0)
    wait = base * (2**attempt if policy["backoff"] else 1)
    header = getattr(exc,"retry_after",None)
    if header:
        try:
            seconds = float(header)
        except (ValueError,TypeError):
            try:
                seconds = parsedate_to_datetime(header).timestamp()-time.time()
            except (ValueError,TypeError,OverflowError):
                seconds = 0
        wait = max(wait,seconds)
    return max(0,wait)

def retry_config(prefix, disabled=False):
    enabled = st.checkbox("Enable automatic retry",True,key=prefix+"_enabled",disabled=disabled)
    count = st.number_input("Maximum retries",0,5,2,key=prefix+"_count",disabled=disabled or not enabled)
    delay = st.number_input("Initial retry delay (seconds)",1,60,5,key=prefix+"_delay",disabled=disabled or not enabled)
    backoff = st.checkbox("Exponential backoff",True,key=prefix+"_backoff",disabled=disabled or not enabled)
    repair = st.checkbox("Retry JSON / schema errors",True,key=prefix+"_repair",disabled=disabled or not enabled)
    return dict(max_retries=int(count) if enabled else 0,delay=int(delay),backoff=backoff,repair=repair)

def read_stream(response):
    """Experimental SSE adapter; require an explicit completion event."""
    chunks = []
    metadata = {}
    complete = False
    response.encoding = "utf-8"
    for line in response.iter_lines(decode_unicode=True):
        if not line or not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            complete = True
            break
        event = json.loads(payload)
        kind = event.get("event")
        if kind == "error":
            raise AIResponseError(str(event.get("message") or event.get("error") or "Streaming API returned an error event")[:1000])
        for field in ("service_name", "model_name", "model", "conversation_id", "message_id", "citations", "usage_metadata"):
            if field in event:
                metadata[field] = event[field]
        if kind in ("message", "agent_message") and isinstance(event.get("answer"), str):
            chunks.append(event["answer"])
        if kind in ("message_end", "done"):
            if isinstance(event.get("answer"), str) and event["answer"]:
                chunks = [event["answer"]]
            complete = True
            break
    if not complete or not chunks:
        raise ValueError("Incomplete or unsupported streaming response; try Blocking mode")
    metadata["answer"] = "".join(chunks)
    return metadata

def clean_status_text(answer):
    """Remove only the known leading AI progress message."""
    return re.sub(
        r"^\s*(?:\*\*)?🔍\ufe0f?[ \t]*Analyzing your question[. …]*(?:\*\*)?[ \t]*(?:\r?\n)*",
        "",
        answer,
        flags=re.IGNORECASE,
    )

def response_failure(answer):
    text = clean_status_text(answer).strip()
    if not text:
        return "Empty AI response"
    # Detect actual error wording independently of apology or position.
    if "เกิดข้อผิดพลาด" in text or re.search(r"\b(?:an error occurred while processing|internal server error|service unavailable|gateway timeout)\b", text, re.I):
        return answer.strip()[:1000]
    return ""

def check_api_error(data):
    if isinstance(data, dict) and (data.get("error") or data.get("event") == "error" or data.get("status") in ("error", "failed")):
        detail = data.get("error") or data.get("message") or data.get("detail") or "API returned an error status"
        raise AIResponseError(str(detail)[:1000])

def review_reason(answer):
    text = answer.strip().lstrip("*# ").strip()
    pattern = r"^(?:ขออภัย(?:ครับ|ค่ะ)?[\s,.:]*)?(?:คำถามนี้\s*ไม่สามารถตอบได้|ไม่สามารถตอบคำถามนี้ได้|ไม่พบข้อมูล(?:ในระบบ|ที่เกี่ยวข้อง)?|ข้อมูลไม่เพียงพอ(?:ที่จะตอบคำถาม)?|I cannot answer this question|No relevant information found)"
    if re.match(pattern, text, re.I):
        return text[:1000]
    return ""

def split_answer(answer):
    """Separate an explicit reference section; retain original text otherwise."""
    pattern = re.compile(
        r"^[ \t]*(?:#{1,6}[ \t]+)?(?:\*\*|__)?"
        r"(?:อ้างอิง|แหล่งอ้างอิง|เอกสารอ้างอิง|แหล่งที่มา|References|Sources|Citations)"
        r"(?:\*\*|__)?[ \t]*(?:[:：][ \t]*(?:\*\*|__)?[ \t]*|(?=\r?$))",
        re.MULTILINE | re.IGNORECASE,
    )
    matches = list(pattern.finditer(answer))
    if matches:
        match = matches[-1]
        body = answer[:match.start()].rstrip()
        refs = answer[match.end():].strip()
        if body and refs:
            return body, refs
    return answer, ""

def format_references(citations):
    """List API-provided document names, not tool outputs or inferred sources."""
    names = []
    if not isinstance(citations, list):
        return ""
    for item in citations:
        if not isinstance(item, dict):
            continue
        name = item.get("document_name")
        if isinstance(name, str):
            name = name.strip()
            if name and name.casefold() != "tools" and name not in names:
                names.append(name)
    return "\n".join(names)

def export(rows, source_columns=None, source_rows=None):
    wb = Workbook()
    ws = wb.active
    ws.title = "Results"
    cols = list(source_columns or ["question"]) + ["answer", "references", "status", "reason"]
    ws.append(cols)
    by_source = {r.get("source_index", i): r for i, r in enumerate(rows)}
    originals = source_rows if source_rows is not None else [[r["question"]] for r in rows]
    for i, original in enumerate(originals, 2):
        row = by_source.get(i - 2, {})
        references = "\n".join(dict.fromkeys(line for field in ("references", "source_documents") for line in (row.get(field) or "").splitlines() if line.strip()))
        reason = row.get("error") or ""
        error_type = row.get("error_type") or ""
        if row.get("status") in ("Error", "Fail") and error_type and error_type.casefold() not in reason.casefold():
            reason = f"{error_type}: {reason}" if reason else error_type
        values = list(original) + [row.get("answer", ""), references, row.get("status", ""), reason]
        for j, value in enumerate(values, 1):
            cell = ws.cell(i, j)
            if isinstance(value, str):
                cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)[:32767]
                cell.data_type = "s"
            else:
                cell.value = value
            if row.get("status") == "Review":
                cell.fill = PatternFill("solid", fgColor="FCE4D6")
                cell.font = Font(color="C65911")
            elif row.get("status") == "Fail":
                cell.fill = PatternFill("solid", fgColor="FFF2CC")
                cell.font = Font(color="9C6500")
            elif row.get("status") == "Error":
                cell.fill = PatternFill("solid", fgColor="FFC7CE")
                cell.font = Font(color="9C0006")
            if j == len(cols)-1 and row.get("status") in ("Success", "Fail", "Review", "Error"):
                fill, font = {"Success": ("C6EFCE", "006100"), "Fail": ("FFC7CE", "9C0006"), "Review": ("FFF2CC", "9C6500"), "Error": ("FFC7CE", "9C0006")}[row["status"]]
                cell.fill = PatternFill("solid", fgColor=fill)
                cell.font = Font(color=font, bold=True)
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    ws.freeze_panes = "A2"
    for j in range(1, len(cols)+1):
        ws.column_dimensions[get_column_letter(j)].width = {len(cols)-3: 100, len(cols)-2: 65, len(cols)-1: 16, len(cols): 65}.get(j, 30)
    ws.auto_filter.ref = ws.dimensions
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()

class Job:
    def __init__(self, questions, source_columns, source_rows, source_indices):
        self.rows = [dict(question=q, answer="", references="", source_documents="", raw_answer="", seconds=0, status="Pending", error="") for q in questions]
        for row, idx in zip(self.rows, source_indices):
            row["source_index"] = idx
        self.source_columns = source_columns
        self.source_rows = source_rows
        self.total_elapsed = 0.0
        self.run_started = None
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread = None
        self.failure = ""
        self.run_errors = 0
        self.consecutive_failures = []
        self.request_started = None
        self.request_phase = ""
        self.path = Path("results") / (uuid.uuid4().hex + ".xlsx")

    def snapshot(self):
        with self.lock:
            return [r.copy() for r in self.rows]

    def save(self):
        self.path.parent.mkdir(exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_bytes(export(self.snapshot(), self.source_columns, self.source_rows))
        tmp.replace(self.path)

    def run(self, url, key, model, timeout, delay, mode, identity, streaming, policy=None):
        self.failure = ""
        self.run_errors = 0
        self.consecutive_failures.clear()
        policy = policy or dict(max_retries=2,delay=5,backoff=True,repair=True)
        for question_number, row in enumerate(self.rows, 1):
            if self.stop.is_set():
                break
            if row["status"] != "Pending":
                continue
            start = time.monotonic()
            with self.lock:
                row.update(status="Running",error="",error_type="",retry_count=0,retry_history=[])
                self.request_started = start
                self.request_phase = "Waiting for AI response…"
            http_status = None
            history = []
            repairs = 0
            attempt = 0
            last_answer = ""
            last_raw_answer = ""
            last_references = ""
            try:
                headers = {"Authorization": "Bearer " + key} if key else {}
                if mode == "Softnix Default API":
                    payload = dict(identity_key=identity, inputs={}, files=[], query=row["question"], conversation_id="", citation=True, response_mode="streaming" if streaming else "blocking")
                else:
                    payload = dict(model=model, messages=[{"role": "user", "content": row["question"]}], stream=False)
                attempt_stream = streaming
                for attempt in range(policy["max_retries"]+1):
                    try:
                        http_status = None
                        if mode == "Softnix Default API":
                            payload["response_mode"] = "streaming" if attempt_stream else "blocking"
                        with requests.post(url, headers=headers, json=payload, timeout=timeout, allow_redirects=False, stream=attempt_stream) as response:
                            http_status = response.status_code
                            if http_status != 200:
                                raise RetryHTTPError(http_status,response.headers.get("Retry-After"))
                            if attempt_stream and "text/event-stream" in response.headers.get("Content-Type", "").lower():
                                data = read_stream(response)
                            else:
                                data = response.json()
                        check_api_error(data)
                        answer = data["answer"] if mode == "Softnix Default API" else data["choices"][0]["message"]["content"]
                        if not isinstance(answer, str):
                            raise ValueError("Response content is not text")
                        if answer.strip():
                            last_raw_answer = answer
                            last_answer, last_references = split_answer(clean_status_text(answer))
                        failure = response_failure(answer)
                        if failure:
                            raise AIResponseError(failure)
                        break
                    except Exception as exc:
                        kind = retry_kind(exc)
                        detail = safe_error(exc,key)
                        wait = retry_delay(exc,attempt,policy,repairs)
                        if wait is not None and kind in ("JSON Error","Schema Error","Count Mismatch","Key Point Error"):
                            repairs += 1
                        history.append(dict(attempt=attempt+1,error_type=kind,error=detail,retry_in=wait))
                        with self.lock:
                            row.update(error=detail,error_type=kind,retry_count=attempt,retry_history=list(history))
                            self.request_phase = f"{kind}: {detail}"
                        if wait is None or self.stop.is_set():
                            raise
                        with self.lock:
                            self.request_phase = f"Retry {attempt+1}/{policy['max_retries']} in {wait:.0f}s — {kind}: {detail}"
                        if self.stop.wait(wait):
                            raise
                        with self.lock:
                            self.request_phase = f"Retrying {attempt+1}/{policy['max_retries']} — {kind}: {detail}"
                clean_answer, references = split_answer(clean_status_text(answer))
                failure_reason = response_failure(clean_answer)
                review = review_reason(clean_answer) if not failure_reason else ""
                usage = data.get("usage_metadata") or data.get("usage") or {}
                update = dict(answer=clean_answer, raw_answer=answer, references=references, source_documents=format_references(data.get("citations", [])), status="Fail" if failure_reason else "Review" if review else "Success", error=failure_reason or review, service_name=data.get("service_name", ""), model_name=data.get("model_name", data.get("model", "")), citations=json.dumps(data.get("citations", []), ensure_ascii=False), conversation_id=data.get("conversation_id", ""), message_id=data.get("message_id", ""), input_tokens=usage.get("input_tokens", usage.get("prompt_tokens")), output_tokens=usage.get("output_tokens", usage.get("completion_tokens")), total_tokens=usage.get("total_tokens"))
            except Exception as exc:
                update = dict(status="Error", error=safe_error(exc,key), error_type=retry_kind(exc), answer=last_answer, raw_answer=last_raw_answer, references=last_references, source_documents="")
            with self.lock:
                row.update(update, http_status=http_status, seconds=round(time.monotonic()-start, 2), retry_count=attempt, retry_history=list(history))
                if update["status"] != "Error":
                    row["error_type"] = "AI Response Failure" if update["status"] == "Fail" else ""
                self.request_started = None
            try:
                self.save()
            except OSError:
                self.failure = "Checkpoint failed. Export results before closing."
                break
            with self.lock:
                if update["status"] in ("Fail", "Error"):
                    self.run_errors += 1
                    self.consecutive_failures.append((question_number, row["status"] + ": " + row["error"]))
                    if self.run_errors >= 4:
                        self.failure = "Auto-stopped: 4 consecutive questions failed."
                        self.stop.set()
                else:
                    self.run_errors = 0
                    self.consecutive_failures.clear()
            if self.stop.is_set():
                break
            if self.stop.wait(delay):
                break

logo = Path(__file__).with_name("softnix-logo.png")
if logo.exists():
    st.image(str(logo), width=150)
else:
    st.caption("SOFTNIX")
st.title("GenAI Testing Studio")
st.caption("Batch question testing · Local workspace · V1.8.8")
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
    model = st.text_input("Model / expert ID", disabled=active) if not default else ""
    streaming = st.checkbox("Experimental streaming (Softnix)", value=False, disabled=active) if default else False
    timeout = st.number_input("Request timeout (seconds)", 5, 600, 300, disabled=active)
    delay = st.number_input("Delay between requests (seconds)", 0.0, 60.0, 1.0, disabled=active)
    st.subheader("Retry settings")
    gen_policy = retry_config("gen_retry",active)
    st.caption("Each question starts a new conversation. Credentials are not saved to disk.")

uploaded = st.file_uploader("Upload question workbook", type=["xlsx"], disabled=active)
questions = []
source_columns, source_rows, source_indices = [], [], []
if uploaded:
    try:
        book = pd.ExcelFile(uploaded, engine="openpyxl")
        sheet = st.selectbox("Worksheet", book.sheet_names, disabled=active)
        df = book.parse(sheet)
        if len(df.columns):
            column = st.selectbox("Question column", list(df.columns), disabled=active)
            source_columns = [str(c) for c in df.columns]
            source_rows = df.astype(object).where(pd.notna(df), None).values.tolist()
            source_indices = [i for i, q in enumerate(df[column]) if pd.notna(q) and str(q).strip()]
            questions = [str(df[column].iloc[i]).strip() for i in source_indices]
            st.caption(f"{len(questions)} questions loaded")
            st.dataframe(df.head(5), use_container_width=True)
    except Exception as exc:
        st.error("Cannot read workbook: " + type(exc).__name__)

def launch(job):
    job.stop.clear()
    job.service_label = model or "Waiting for service name from API"
    job.run_started = time.monotonic()
    def worker():
        try:
            job.run(url, key, model, timeout, delay, mode, identity, streaming, gen_policy)
        finally:
            with job.lock:
                job.total_elapsed += time.monotonic() - job.run_started
                job.run_started = None
    job.thread = threading.Thread(target=worker, daemon=True)
    job.thread.start()

ready = url.startswith(("https://", "http://localhost:", "http://127.0.0.1:")) and bool(key.strip()) and bool((identity if default else model).strip())
a,b,c,d,e,f,g = st.columns(7)
if a.button("Start new test", disabled=active or not questions or not ready, type="primary"):
    job = Job(questions, source_columns, source_rows, source_indices)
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
cat_path = Path(__file__).with_name("fat-cat.gif")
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
    if len(streak) >= 4:
        with st.container(border=True):
            st.markdown("## :red[🚨 CRITICAL ERROR — TESTING STOPPED]")
            st.error("4 consecutive questions failed. Check the API before resuming.")
            for number, detail in streak:
                st.text(f"Question {number}: {detail}")
    elif len(streak) == 3:
        st.warning("3 consecutive unsuccessful questions (Fail or Error). One more will stop testing.")
    service = next((r["service_name"] for r in reversed(rows) if r.get("service_name")), job.service_label)
    st.markdown("**Active service:** " + service)
    finished = [r for r in rows if r["status"] in ("Success", "Review", "Fail", "Error")]
    t1, t2 = st.columns(2)
    t1.metric("Total elapsed time", f"{int(total_elapsed)//3600:02d}:{int(total_elapsed)//60%60:02d}:{int(total_elapsed)%60:02d}")
    t2.metric("Average time / completed question", f"{sum(r['seconds'] for r in finished)/len(finished):.2f} s" if finished else "—")
    running = next(((i, r) for i, r in enumerate(rows, 1) if r["status"] == "Running"), None)
    if running and request_started is not None:
        elapsed = max(0, int(time.monotonic() - request_started))
        with st.container(border=True):
            st.markdown(f"**🔄 Processing question {running[0]} of {len(rows)}**")
            st.metric("Elapsed time", f"{elapsed // 60:02d}:{elapsed % 60:02d}")
            st.write(running[1]["question"])
            st.caption(request_phase + " Timer updates every second.")
            if running[1].get("retry_history"):
                st.warning(request_phase)
                st.dataframe(pd.DataFrame(running[1]["retry_history"]),hide_index=True)
    elif job.thread and job.thread.is_alive():
        st.info("🔄 Working — saving results or preparing the next question…")
    elif job.failure:
        st.caption("Testing stopped.")
    elif all(r["status"] in ("Success", "Review", "Fail", "Error") for r in rows):
        st.success("Testing finished. Results are ready to export.")
    else:
        st.caption("Testing paused. Resume pending questions to continue.")
    ok = sum(r["status"]=="Success" for r in rows)
    errors = sum(r["status"]=="Error" for r in rows)
    fails = sum(r["status"]=="Fail" for r in rows)
    reviews = sum(r["status"]=="Review" for r in rows)
    done = ok + errors + fails + reviews
    cols = st.columns(6)
    for col, label, value in zip(cols, ["Total", "Success", "Review", "Failed", "Errors", "Remaining"], [len(rows), ok, reviews, fails, errors, len(rows)-done]):
        col.metric(label, value)
    st.progress(done / len(rows))
    if done:
        rate1, rate2, rate3 = st.columns(3)
        rate3.metric("Review rate", f"{reviews/done:.2%}")
        rate1.metric("Success rate", f"{ok/done:.2%}")
        rate2.metric("Failure rate (Fail + Error)", f"{(fails+errors)/done:.2%}")
    if failure and len(streak) < 4:
        st.error(failure)
    failed = [{"Question no.": i, "Excel row": r["source_index"] + 2, "Question": r["question"], "Status": r["status"], "Error": r["error"], "Seconds": r["seconds"]} for i, r in enumerate(rows, 1) if r["status"] in ("Fail", "Error")]
    if failed:
        st.error("Failed questions: " + ", ".join(str(r["Question no."]) for r in failed))
        st.dataframe(pd.DataFrame(failed), hide_index=True, use_container_width=True)
    review_rows = [{"Question no.": i, "Excel row": r["source_index"] + 2, "Question": r["question"], "Reason": r["error"]} for i,r in enumerate(rows,1) if r["status"] == "Review"]
    if review_rows:
        st.warning("Questions requiring review: " + ", ".join(str(r["Question no."]) for r in review_rows))
        st.dataframe(pd.DataFrame(review_rows), hide_index=True, use_container_width=True)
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
        st.markdown("**Raw citations (including tools)**")
        st.text(rows[selected].get("citations", ""))
    st.download_button("Export Excel", export(rows, job.source_columns, job.source_rows), "test_results.xlsx")
    st.caption("Local checkpoint: " + str(job.path))
    if active and not job.thread.is_alive():
        st.rerun()
dashboard()
