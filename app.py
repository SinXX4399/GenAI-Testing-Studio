import io
from datetime import datetime, timezone, timedelta
from urllib.parse import urlsplit
from email.utils import parsedate_to_datetime
import base64
from PIL import Image
import json
import re
import time
import uuid
import hashlib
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

def redact_debug(value, key=""):
    text = str(value)
    if key:
        text = text.replace(key,"[REDACTED]")
    text = re.sub(r"(?i)\bBearer\s+[^\s,\"']+", "Bearer [REDACTED]", text)
    text = re.sub(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b", "[REDACTED]", text)
    text = re.sub(r'(?i)("?(?:api[_-]?key|authorization|access[_-]?token|password|secret)"?\s*[:=]\s*)("[^"]*"|[^\s,}]+)', r'\1"[REDACTED]"', text)
    return text

FATAL_API_ERRORS = ("Authentication Error","Permission Error","Token Quota Exceeded")

class RetryHTTPError(ValueError):
    def __init__(self, status, retry_after=None, body="", content_type="", endpoint="", seconds=None, key=""):
        self.status = status
        self.retry_after = retry_after
        self.body = redact_debug(body,key)[:2000]
        self.content_type = redact_debug(content_type,key)
        parts = urlsplit(endpoint)
        self.endpoint = redact_debug((parts.hostname or "") + parts.path,key)
        self.seconds = seconds
        try:
            data = json.loads(body)
        except (ValueError,TypeError):
            data = {}
        if not isinstance(data,dict):
            data = {}
        nested = data.get("error") if isinstance(data.get("error"),dict) else {}
        self.error_code = redact_debug(data.get("code") or nested.get("code") or "",key)[:120]
        self.server_message = redact_debug(data.get("message") or nested.get("message") or data.get("detail") or data.get("error") or self.body or "",key)[:500]
        self.reset_at = redact_debug(data.get("resetAt") or nested.get("resetAt") or "",key)[:100]
        signal = (self.error_code+" "+self.server_message).lower()
        if "period_limit_exceeded" in signal or "daily token limit" in signal or "insufficient_quota" in signal or "monthly token limit" in signal:
            self.kind = "Token Quota Exceeded"
        elif status == 401 or "unauthorized" in signal or "invalid_api_key" in signal or "invalid api key" in signal:
            self.kind = "Authentication Error"
        elif status == 403 or "forbidden" in signal or "permission_denied" in signal:
            self.kind = "Permission Error"
        else:
            self.kind = "Gateway Timeout" if status in (504,524) else "Rate Limit" if status == 429 else "API Error"
        reset_display = self.reset_at
        if self.reset_at:
            try:
                dt = datetime.fromisoformat(self.reset_at.replace("Z","+00:00"))
                if dt.tzinfo is not None:
                    reset_display = dt.astimezone(timezone(timedelta(hours=7))).strftime("%Y-%m-%d %H:%M:%S GMT+7")
            except (ValueError,OverflowError):
                pass
        detail = f"HTTP {status}"
        if self.error_code:
            detail += " | " + self.error_code
        if self.server_message:
            detail += " | " + self.server_message
        if reset_display:
            detail += " | Reset: " + reset_display
        super().__init__(detail)

    @classmethod
    def from_response(cls,response,key):
        try:
            body = response.text
        except requests.exceptions.RequestException:
            body = "[Could not read error response body]"
        return cls(response.status_code,response.headers.get("Retry-After"),body,
                   response.headers.get("Content-Type",""),response.url,
                   response.elapsed.total_seconds(),key)

def retry_diagnostics(exc):
    if not isinstance(exc,RetryHTTPError):
        return {}
    return dict(http_status=exc.status,error_code=exc.error_code,server_message=exc.server_message,
                response_body=exc.body,content_type=exc.content_type,endpoint=exc.endpoint,
                response_seconds=exc.seconds,reset_at=exc.reset_at)


class AIResponseError(ValueError):
    pass

class EvaluationJSONError(ValueError):
    def __init__(self, stage, exc, raw=None):
        self.stage = stage
        shape = ("empty" if not raw.strip() else "HTML-like" if raw.lstrip().startswith("<") else "object-like" if raw.lstrip().startswith("{") else "other text") if isinstance(raw,str) else "unknown"
        super().__init__(f"{stage}: {exc}; chars={len(raw) if isinstance(raw,str) else 'unknown'}; shape={shape}")

def parse_evaluation_json(raw):
    raw = raw.strip().lstrip("\ufeff").strip()
    try:
        result = json.loads(raw)
    except json.JSONDecodeError as original:
        fence = chr(96)*3
        matches = re.findall(fence+r"(?:json)?\s*(.*?)"+fence, raw, flags=re.I|re.S)
        if raw.startswith(("{","[")):
            raise EvaluationJSONError("Evaluator output JSON",original,raw) from original
        if len(matches)==1 and not raw[:raw.index(fence)].strip().startswith(("{","[")):
            candidate = matches[0].strip()
            try:
                result = json.loads(candidate)
            except json.JSONDecodeError as exc:
                raise EvaluationJSONError("Evaluator output JSON",exc,candidate) from exc
        elif not matches and fence not in raw and "{" in raw:
            start = raw.index("{")
            if any(c in raw[:start] for c in "{}[]"):
                raise EvaluationJSONError("Evaluator output JSON",original,raw) from original
            try:
                result,end = json.JSONDecoder().raw_decode(raw,start)
            except json.JSONDecodeError as exc:
                raise EvaluationJSONError("Evaluator output JSON",exc,raw) from exc
            if any(c in raw[end:] for c in "{}[]"):
                raise EvaluationJSONError("Evaluator output JSON (extra data)",original,raw) from original
        else:
            raise EvaluationJSONError("Evaluator output JSON",original,raw) from original
    if not isinstance(result,dict):
        raise ValueError("Evaluator JSON must be an object")
    return result

def retry_kind(exc):
    if isinstance(exc, RetryHTTPError):
        return exc.kind
    if isinstance(exc, EvaluationJSONError):
        return "JSON Error"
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
    detail = redact_debug(exc,key)
    return type(exc).__name__ + ": " + detail[:1000]

def retry_delay(exc, attempt, policy, repairs=0):
    if attempt >= policy["max_retries"]:
        return None
    code = getattr(exc,"status",None)
    kind = retry_kind(exc)
    if kind in FATAL_API_ERRORS:
        return None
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

def read_stream(response, on_progress=None, on_chunk=None):
    """Experimental SSE adapter; require an explicit completion event."""
    chunks = []
    metadata = {}
    complete = False
    response.encoding = "utf-8"
    for line in response.iter_lines(decode_unicode=True):
        if line and on_progress:
            on_progress("Receiving stream", sum(map(len, chunks)))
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
            if on_chunk:
                on_chunk(event["answer"])
            if on_progress:
                on_progress("Receiving answer", sum(map(len, chunks)))
        if kind in ("message_end", "done"):
            if isinstance(event.get("answer"), str) and event["answer"]:
                chunks = [event["answer"]]
            complete = True
            break
    if not complete or not chunks:
        raise ValueError("Incomplete or unsupported streaming response; try Blocking mode")
    metadata["answer"] = "".join(chunks)
    if on_progress:
        on_progress("Validating JSON", len(metadata["answer"]))
    return metadata

def openai_endpoint(url, resource="chat/completions"):
    url = url.strip().rstrip("/")
    for suffix in ("/chat/completions", "/models"):
        if url.endswith(suffix):
            url = url[:-len(suffix)]
            break
    return url + "/" + resource

def read_openai_stream(response, on_progress=None, on_chunk=None):
    response.encoding = "utf-8"
    chunks = []
    model = ""
    usage = {}
    complete = False
    chars = 0
    for line in response.iter_lines(decode_unicode=True):
        if not line or not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            complete = True
            break
        event = json.loads(payload)
        if event.get("error"):
            raise AIResponseError(str(event["error"])[:1000])
        model = event.get("model") or model
        usage = event.get("usage") or usage
        if on_progress:
            on_progress("Receiving stream", chars)
        for choice in event.get("choices") or []:
            if choice.get("index", 0) != 0:
                continue
            delta = choice.get("delta") or {}
            content = delta.get("content")
            if isinstance(content, str):
                chunks.append(content)
                if on_chunk:
                    on_chunk(content)
                chars += len(content)
                if on_progress:
                    on_progress("Receiving answer", chars)
            finish = choice.get("finish_reason")
            if finish == "stop":
                complete = True
            elif finish is not None:
                raise ValueError("OpenAI response ended with finish_reason=" + str(finish))
    if not complete or not chunks:
        raise ValueError("Incomplete or unsupported OpenAI streaming response")
    return {"model":model,"usage":usage,"choices":[{"message":{"content":"".join(chunks)}}]}

def openai_messages(prompt, system_prompt=""):
    messages = []
    if system_prompt.strip():
        messages.append({"role":"system","content":system_prompt})
    messages.append({"role":"user","content":prompt})
    return messages

def model_picker(base_url, key, prefix, disabled=False):
    model_key = prefix + "_model"
    model = st.text_input("Model ID", key=model_key, placeholder="Enter model ID", disabled=disabled)
    if st.button("Fetch available models", key=prefix+"_fetch", disabled=disabled or not key.strip() or not base_url.startswith("https://")):
        try:
            with requests.get(openai_endpoint(base_url,"models"), headers={"Authorization":"Bearer "+key.strip(),"Content-Type":"application/json"}, timeout=20, allow_redirects=False) as response:
                if response.status_code != 200:
                    raise ValueError("HTTP "+str(response.status_code))
                data = response.json()
            items = data.get("data",[]) if isinstance(data,dict) else data
            st.session_state[prefix+"_models"] = [x["id"] for x in items if isinstance(x,dict) and isinstance(x.get("id"),str)]
        except Exception as exc:
            st.error("Cannot fetch models: "+str(exc).replace(key,"[REDACTED]")[:300])
    available = st.session_state.get(prefix+"_models",[])
    if available:
        st.caption("Available model IDs — copy a value into Model ID.")
        st.code("\n".join(available),language=None)
    return model.strip()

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

RESULT_ALIASES = {
    "answer": ("answer","ai answer","generated answer","คำตอบ ai"),
    "references": ("references","reference","ai references","generated reference","อ้างอิง"),
    "status": ("status","testing status","generation status","สถานะ"),
    "reason": ("reason","error detail","error reason","เหตุผล"),
}

def column_key(value):
    return re.sub(r"[_\s-]+"," ",str(value).strip().casefold())

def find_column(columns, aliases):
    keys = [column_key(c) for c in columns]
    return next((keys.index(column_key(a)) for a in aliases if column_key(a) in keys),None)

def cell_text(value):
    return "" if value is None or pd.isna(value) else str(value)

def imported_testing_row(columns, original):
    values = {}
    for name,aliases in RESULT_ALIASES.items():
        idx = find_column(columns,aliases)
        values[name] = cell_text(original[idx]) if idx is not None else ""
    answer = values["answer"]
    status = values["status"].strip().casefold()
    known = {"success":"Success","fail":"Fail","failed":"Fail","error":"Error","review":"Review","review required":"Review"}
    if not answer.strip():
        resolved = "Pending"
    elif status in known:
        resolved = known[status]
    else:
        resolved = "Fail" if response_failure(answer) else "Review" if review_reason(answer) else "Success"
    return dict(answer=answer,references=values["references"],status=resolved,error=values["reason"])

def export(rows, source_columns=None, source_rows=None):
    wb = Workbook()
    ws = wb.active
    ws.title = "Results"
    cols = list(source_columns or ["question"])
    positions = {}
    for name,aliases in RESULT_ALIASES.items():
        idx = find_column(cols,aliases)
        if idx is None:
            idx = len(cols)
            cols.append(name)
        positions[name] = idx
    ws.append(cols)
    by_source = {r.get("source_index", i): r for i, r in enumerate(rows)}
    originals = source_rows if source_rows is not None else [[r["question"]] for r in rows]
    for i, original in enumerate(originals, 2):
        row = by_source.get(i - 2, {})
        references = row.get("references") or ""
        reason = row.get("error") or ""
        error_type = row.get("error_type") or ""
        if row.get("status") in ("Error", "Fail") and error_type and error_type.casefold() not in reason.casefold():
            reason = f"{error_type}: {reason}" if reason else error_type
        values = list(original) + [""] * (len(cols)-len(original))
        if row:
            for name,value in dict(answer=row.get("answer",""),references=references,status=row.get("status",""),reason=reason).items():
                values[positions[name]] = value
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
            if j == positions["status"]+1 and row.get("status") in ("Success", "Fail", "Review", "Error"):
                fill, font = {"Success": ("C6EFCE", "006100"), "Fail": ("FFC7CE", "9C0006"), "Review": ("FFF2CC", "9C6500"), "Error": ("FFC7CE", "9C0006")}[row["status"]]
                cell.fill = PatternFill("solid", fgColor=fill)
                cell.font = Font(color=font, bold=True)
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    ws.freeze_panes = "A2"
    for j in range(1, len(cols)+1):
        ws.column_dimensions[get_column_letter(j)].width = {positions["answer"]+1:100,positions["references"]+1:65,positions["status"]+1:16,positions["reason"]+1:65}.get(j,30)
    ws.auto_filter.ref = ws.dimensions
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()

class Job:
    def __init__(self, questions, source_columns, source_rows, source_indices, resume=False, retry_statuses=()):
        self.rows = [dict(question=q, answer="", references="", source_documents="", raw_answer="", seconds=0, status="Pending", error="") for q in questions]
        for row, idx in zip(self.rows, source_indices):
            row["source_index"] = idx
            if resume:
                row.update(imported_testing_row(source_columns,source_rows[idx]))
                if row["status"] in retry_statuses:
                    row["status"] = "Pending"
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

    def run(self, url, key, model, timeout, delay, mode, identity, streaming, system_prompt="", policy=None):
        self.failure = ""
        self.run_errors = 0
        self.consecutive_failures.clear()
        policy = policy or dict(max_retries=2,delay=5,backoff=True,repair=True)
        batch_stream = streaming
        for question_number, row in enumerate(self.rows, 1):
            if self.stop.is_set():
                break
            if row["status"] != "Pending":
                continue
            start = time.monotonic()
            with self.lock:
                row.update(status="Running",error="",error_type="",retry_count=0,retry_history=[],partial_response="",attempt_started=None,retry_at=None,response_mode="streaming" if batch_stream else "blocking",received_chars=0)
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
                    payload = dict(model=model, messages=openai_messages(row["question"], system_prompt), stream=streaming)
                attempt_stream = batch_stream
                for attempt in range(policy["max_retries"]+1):
                    attempt_started = time.monotonic()
                    partial_chunks = []
                    def on_chunk(chunk):
                        partial_chunks.append(chunk)
                        with self.lock:
                            row["received_chars"] += len(chunk)
                            self.request_phase = "Receiving answer…"
                    with self.lock:
                        row.update(retry_count=attempt,attempt_started=attempt_started,retry_at=None,response_mode="streaming" if attempt_stream else "blocking",received_chars=0)
                        self.request_phase = ("Retrying "+str(attempt)+"/"+str(policy["max_retries"])+" — " if attempt else "") + "Waiting for AI response ("+row["response_mode"]+")"
                    try:
                        http_status = None
                        if mode == "Softnix Default API":
                            payload["response_mode"] = "streaming" if attempt_stream else "blocking"
                        else:
                            payload["stream"] = attempt_stream
                        with requests.post(url, headers=headers, json=payload, timeout=timeout, allow_redirects=False, stream=attempt_stream) as response:
                            http_status = response.status_code
                            if http_status != 200:
                                raise RetryHTTPError.from_response(response,key)
                            if attempt_stream and "text/event-stream" in response.headers.get("Content-Type", "").lower():
                                data = read_stream(response,on_chunk=on_chunk) if mode == "Softnix Default API" else read_openai_stream(response,on_chunk=on_chunk)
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
                        fallback = bool(wait is not None and attempt_stream and policy.get("stream_fallback",True) and kind in ("Interrupted Stream","Streaming Error","Connection Error","Timeout","JSON Error"))
                        next_stream = False if fallback else attempt_stream
                        partial = "".join(partial_chunks)
                        if partial.strip():
                            last_raw_answer = partial
                            last_answer,last_references = split_answer(clean_status_text(partial))
                        history.append(dict(attempt=attempt+1,error_type=kind,error=detail,retry_in=wait,response_mode="streaming" if attempt_stream else "blocking",next_response_mode="streaming" if next_stream else "blocking",attempt_seconds=round(time.monotonic()-attempt_started,2),partial_chars=len(partial),**retry_diagnostics(exc)))
                        with self.lock:
                            row.update(error=detail,error_type=kind,retry_count=attempt,retry_history=list(history),partial_response=partial or row.get("partial_response",""),attempt_started=None,retry_at=time.monotonic()+wait if wait is not None else None)
                            self.request_phase = f"{kind}: {detail}"
                        if wait is None or self.stop.is_set():
                            raise
                        with self.lock:
                            self.request_phase = f"Waiting for Retry {attempt+1}/{policy['max_retries']} ({'blocking' if not next_stream else 'streaming'}) — {kind}: {detail}"
                        if self.stop.wait(wait):
                            raise
                        attempt_stream = next_stream
                if streaming and not attempt_stream and policy.get("keep_blocking",False):
                    batch_stream = False
                clean_answer, references = split_answer(clean_status_text(answer))
                failure_reason = response_failure(clean_answer)
                review = review_reason(clean_answer) if not failure_reason else ""
                usage = data.get("usage_metadata") or data.get("usage") or {}
                update = dict(answer=clean_answer, raw_answer=answer, references=references, source_documents=format_references(data.get("citations", [])), status="Fail" if failure_reason else "Review" if review else "Success", error=failure_reason or review, service_name=data.get("service_name", ""), model_name=data.get("model_name") or data.get("model") or model, citations=json.dumps(data.get("citations", []), ensure_ascii=False), conversation_id=data.get("conversation_id", ""), message_id=data.get("message_id", ""), input_tokens=usage.get("input_tokens", usage.get("prompt_tokens")), output_tokens=usage.get("output_tokens", usage.get("completion_tokens")), total_tokens=usage.get("total_tokens"))
            except Exception as exc:
                update = dict(status="Error", error=safe_error(exc,key), error_type=retry_kind(exc), answer=last_answer, raw_answer=last_raw_answer, references=last_references, source_documents="")
            with self.lock:
                row.update(update, http_status=http_status, seconds=round(time.monotonic()-start, 2), retry_count=attempt, retry_history=list(history),attempt_started=None,retry_at=None)
                if update["status"] == "Error" and row.get("partial_response"):
                    row["error"] += " | Incomplete streaming response retained; not a completed answer."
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
                    if update.get("error_type") in FATAL_API_ERRORS:
                        self.failure = "Auto-stopped: " + row["error_type"] + " — " + row["error"]
                        self.stop.set()
                    elif self.run_errors >= 4:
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
st.caption("Batch question testing · Local workspace · V2.3.7")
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
        book = pd.ExcelFile(uploaded, engine="openpyxl")
        sheet = st.selectbox("Worksheet", book.sheet_names, disabled=active)
        df = book.parse(sheet)
        if len(df.columns):
            column = st.selectbox("Question column", list(df.columns), disabled=active)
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
            st.dataframe(df.head(5), use_container_width=True)
    except Exception as exc:
        st.error("Cannot read workbook: " + type(exc).__name__)

def launch(job):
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

REFERENCE_DISABLED_INSTRUCTION = (
    "REFERENCE EVALUATION DISABLED / ไม่ประเมินเอกสารอ้างอิง: "
    "Ignore expected/generated references and citation-only differences, including missing citations, "
    "for all scores, key points, critical_mismatch, review_required, missing_points, incorrect_points, reasons and summary. "
    "Evaluate substantive answer content against Ground Truth only. "
    "Legal provisions or document requirements that are substantive parts of the expected answer still count. "
    "Exclude citation-only points from Ground Truth key points. If a citation-only AI point is extracted, classify it REF with gt_id=null, never omit its AI ID. "
    "Every declared GT and AI ID must appear exactly once in point_by_point_analysis, including REF and NEUTRAL. "
    "Set reference_accuracy to null. "
    "Keep the remaining JSON schema unchanged."
)

def build_evaluation_request(row, endpoint, api_type, model="", response_mode="blocking", engine="Hybrid NLG", system_prompt="", repair_note="", include_reference=True):
    fields = ("number","question","expected_answer","generated_answer",
              "expected_reference","generated_reference","generation_status")
    values = {field: "" if row.get(field) is None else str(row[field]) for field in fields}
    for field in ("expected_reference","generated_reference"):
        if not values[field].strip():
            values[field] = "ไม่มี"
    if not include_reference:
        # Keep the seven-field Softnix API contract; never transmit reference field contents.
        values["expected_reference"] = "ไม่มี"
        values["generated_reference"] = "ไม่มี"
    if api_type == "OpenAI Compatible API":
        prompt = (
            f"Number: {values['number']}\n\n"
            f"Question:\n{values['question']}\n\n"
            f"Expected Answer:\n{values['expected_answer']}\n\n"
            f"Generated Answer:\n{values['generated_answer']}\n\n"
            f"Expected Reference:\n{values['expected_reference']}\n\n"
            f"Generated Reference:\n{values['generated_reference']}\n\n"
            f"Generation Status:\n{values['generation_status']}"
        )
        # The remote evaluator owns the system prompt. Do not repeat it.
        if engine != "Hybrid NLG":
            prompt += "\n\nReturn independent correctness, completeness, reference_accuracy, relevance and consistency scores, flags, reason, missing_points and incorrect_points."
        if not include_reference:
            prompt += "\n\n" + REFERENCE_DISABLED_INSTRUCTION
        if repair_note:
            prompt += "\n\nReturn a fresh complete valid JSON object; the previous output failed validation.\nValidation error: " + str(repair_note)[:500]
            if engine == "Hybrid NLG":
                prompt += "\nTP/PARTIAL require both IDs; FN requires GT ID and null AI ID; FP/REF/NEUTRAL require null GT ID and an AI ID. Classify every declared GT and AI ID exactly once. Do not invent IDs or change the ground truth to pass validation."
        return openai_endpoint(endpoint), {"model":model.strip(),"messages":[{"role":"user","content":prompt}],"stream":response_mode=="streaming"}
    values["generation_status"] = "running"
    # Structured Softnix requests have no separate instruction field. Put control
    # instructions outside the answer text and clearly distinguish them from the question.
    instructions = []
    if not include_reference:
        instructions.append(REFERENCE_DISABLED_INSTRUCTION)
    if repair_note:
        instructions.append("Return a fresh complete valid JSON object. Previous validation error: " + str(repair_note)[:1000])
        if engine == "Hybrid NLG":
            instructions.append("Classify every declared GT and AI ID exactly once. TP/PARTIAL require both IDs; FN requires GT ID and null AI ID; FP/REF/NEUTRAL require null GT ID and AI ID. Do not invent IDs or change substantive ground truth.")
    if instructions:
        values["question"] += "\n\n[Evaluator control instructions — not part of the question or ground truth]\n" + "\n".join(instructions)
    request_url = endpoint.strip().rstrip("/")
    if request_url.endswith("/chat-messages"):
        request_url = request_url[:-len("/chat-messages")] + "/completion-messages"
    return request_url, {"inputs":values,"response_mode":"streaming"}

def evaluate_one(row, engine, endpoint, key, timeout, response_mode="blocking", on_progress=None, api_type="Softnix Default API", model="", system_prompt="", repair_note="", include_reference=True):
    names = ["correctness", "completeness", "reference_accuracy", "relevance", "consistency"]
    request_url, payload = build_evaluation_request(row, endpoint, api_type, model, response_mode, engine, system_prompt, repair_note, include_reference)
    is_openai = api_type == "OpenAI Compatible API"
    streaming = payload.get("stream",False) if is_openai else payload["response_mode"] == "streaming"
    key = key.strip()
    headers = {"Authorization":"Bearer "+key,"Content-Type":"application/json"}
    body = json.dumps(payload,ensure_ascii=False,allow_nan=False).encode("utf-8")
    with requests.post(request_url, headers=headers, data=body, timeout=timeout, stream=streaming, allow_redirects=False) as response:
        response.encoding = "utf-8"
        if response.status_code != 200:
            raise RetryHTTPError.from_response(response,key)
        content_type = response.headers.get("Content-Type","").lower()
        if streaming and "application/json" not in content_type and "html" not in content_type:
            try:
                data = read_openai_stream(response,on_progress) if is_openai else read_stream(response,on_progress=on_progress)
            except json.JSONDecodeError as exc:
                raise EvaluationJSONError("Streaming event JSON",exc,exc.doc) from exc
        else:
            try:
                data = response.json()
            except json.JSONDecodeError as exc:
                raise EvaluationJSONError("API response JSON",exc,exc.doc) from exc
        check_api_error(data)
        if is_openai:
            answer = data["choices"][0]["message"]["content"]
        elif isinstance(data,dict):
            answer = data.get("answer")
            if answer is None and isinstance(data.get("data"),dict):
                answer = data["data"].get("answer")
            if answer is None and ("counts" in data or "correctness" in data):
                answer = data
            if isinstance(answer,dict):
                answer = json.dumps(answer,ensure_ascii=False)
            if answer is None:
                raise ValueError("Completion API response has no answer field; check response schema")
        else:
            raise ValueError("Completion API response must be a JSON object")
        if not isinstance(answer,str):
            raise ValueError("Evaluator response content is not text")
        if on_progress:
            on_progress("Validating JSON", len(answer))
        raw = clean_status_text(answer).strip()
        failure = response_failure(raw)
        if failure:
            raise AIResponseError(failure)
    result = parse_evaluation_json(raw)
    if engine == "Hybrid NLG":
        result = validate_hybrid(result, row)
    for n in names:
        if n == "reference_accuracy" and (not include_reference or not row["expected_reference"].strip()):
            result[n] = None
            continue
        v = result.get(n)
        if type(v) not in (int,float) or not 0 <= v <= 100:
            raise ValueError("Invalid score: "+n)
    for n in ("critical_mismatch","review_required"):
        if type(result.get(n)) is not bool:
            raise ValueError("Invalid flag: "+n)
    if not isinstance(result.get("reason"),str):
        raise ValueError("Invalid reason")
    for n in ("missing_points","incorrect_points"):
        if not isinstance(result.get(n),list) or not all(isinstance(x,str) for x in result[n]):
            raise ValueError("Invalid list: "+n)
    result["evaluator_model"] = data.get("model_name") or data.get("model") or model
    return result

def evaluation_error_type(exc):
    if isinstance(exc, (RetryHTTPError, AIResponseError)):
        return retry_kind(exc)
    if isinstance(exc, requests.exceptions.Timeout):
        return "Timeout"
    if isinstance(exc, requests.exceptions.ConnectionError):
        return "Connection Error"
    if isinstance(exc, json.JSONDecodeError):
        return "JSON Error"
    msg = str(exc).lower()
    if msg in ("http 524", "http 504"):
        return "Gateway Timeout"
    if "incomplete or unsupported streaming response" in msg or "streaming api returned" in msg:
        return "Streaming Error"
    if msg.startswith("http "):
        return "API Error"
    if "counts" in msg:
        return "Count Mismatch"
    if any(x in msg for x in ("key point", "gt match", "ai match", "gt id", "ai id", "classification")):
        return "Key Point Error"
    if isinstance(exc, (ValueError, KeyError, TypeError)):
        return "Schema Error"
    return type(exc).__name__

class EvaluationWorker:
    def __init__(self):
        self.lock = threading.RLock()
        self.cache = {}
        self.thread = None
        self.stop = threading.Event()
        self.paused = False
        self.current = None
        self.started = None
        self.elapsed = 0.0
        self.run_started = None
        self.path = Path("evaluation_checkpoints") / (uuid.uuid4().hex + ".json")
        self.checkpoint_error = ""
        self.error_streak = []
        self.critical_stop = False
        self.response_phase = ""
        self.received_chars = 0
        self.first_response_seconds = None
        self.response_mode = "blocking"

    def save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_suffix(".tmp")
            temp.write_text(json.dumps(self.cache, ensure_ascii=False), encoding="utf-8")
            temp.replace(self.path)
        except Exception as exc:
            self.checkpoint_error = str(exc)

    def launch(self, work, engine, endpoint, key, timeout, response_mode="blocking", api_type="Softnix Default API", model="", system_prompt="", policy=None, include_reference=True):
        policy = policy or dict(max_retries=2,delay=5,backoff=True,repair=True)
        if api_type != "OpenAI Compatible API":
            response_mode = "streaming"
        if self.thread and self.thread.is_alive():
            return
        self.stop.clear()
        self.paused = False
        with self.lock:
            self.error_streak = []
            self.critical_stop = False
            self.response_mode = response_mode
        def run():
            with self.lock:
                self.run_started = time.monotonic()
            try:
                for token,row in work:
                    if self.stop.is_set():
                        break
                    started = time.monotonic()
                    with self.lock:
                        self.current = row["number"]
                        self.started = started
                        self.cache[token] = dict(status="Running")
                        self.response_phase = "Waiting for first response"
                        self.received_chars = 0
                        self.first_response_seconds = None
                    def on_progress(phase, chars):
                        with self.lock:
                            if self.first_response_seconds is None:
                                self.first_response_seconds = time.monotonic() - started
                            self.response_phase = phase
                            self.received_chars = chars
                    history = []
                    repairs = 0
                    repair_note = ""
                    actual_mode = response_mode
                    for attempt in range(policy["max_retries"]+1):
                        try:
                            result = evaluate_one(row, engine, endpoint, key, timeout, actual_mode, on_progress, api_type, model, system_prompt, repair_note, include_reference)
                            entry = dict(status="Evaluated", result=result)
                            break
                        except Exception as exc:
                            kind = retry_kind(exc)
                            detail = safe_error(exc,key)
                            wait = retry_delay(exc,attempt,policy,repairs)
                            if wait is not None and kind in ("JSON Error","Schema Error","Count Mismatch","Key Point Error"):
                                repairs += 1
                                repair_note = detail
                            fallback = api_type == "OpenAI Compatible API" and wait is not None and actual_mode == "streaming" and (kind in ("Interrupted Stream","Streaming Error") or isinstance(exc,EvaluationJSONError) and exc.stage == "Streaming event JSON")
                            next_mode = "blocking" if fallback else actual_mode
                            history.append(dict(attempt=attempt+1,error_type=kind,error=detail,retry_in=wait,response_mode=actual_mode,next_response_mode=next_mode,**retry_diagnostics(exc)))
                            entry = dict(status="Evaluation Error",error_type=kind,error=detail)
                            with self.lock:
                                self.cache[token] = dict(status="Running",retry_count=attempt,retry_history=list(history),error_type=kind,error=detail,retry_phase="Waiting for Retry" if wait is not None else "Finalizing Error",retry_at=time.monotonic()+wait if wait is not None else None,response_mode=actual_mode)
                                self.response_phase = f"{kind}: {detail}"
                            if wait is None or self.stop.is_set():
                                break
                            with self.lock:
                                self.response_phase = f"Retry {attempt+1}/{policy['max_retries']} in {wait:.0f}s — {kind}: {detail}"
                            if self.stop.wait(wait):
                                break
                            with self.lock:
                                actual_mode = next_mode
                                self.response_mode = actual_mode
                                self.cache[token].update(retry_phase=f"Retrying {attempt+1}/{policy['max_retries']}",retry_count=attempt+1,retry_at=None,response_mode=actual_mode)
                                self.response_phase = f"Retrying {attempt+1}/{policy['max_retries']} ({actual_mode}) — {kind}: {detail}"
                                self.received_chars = 0
                                self.first_response_seconds = None
                    entry.update(retry_count=attempt,retry_history=list(history))
                    with self.lock:
                        entry["seconds"] = time.monotonic()-started
                        entry["first_response_seconds"] = self.first_response_seconds
                        entry["received_chars"] = self.received_chars
                        entry["response_mode"] = actual_mode
                        entry["api_type"] = api_type
                        entry["evaluator_model"] = entry.get("result",{}).get("evaluator_model") or model
                        self.cache[token] = entry
                        if entry["status"] == "Evaluation Error":
                            self.error_streak.append((row["number"], entry["error_type"], entry["error"]))
                            if entry["error_type"] in FATAL_API_ERRORS or len(self.error_streak) >= 4:
                                self.critical_stop = True
                                self.paused = True
                                self.stop.set()
                        else:
                            self.error_streak.clear()
                        self.current = None
                        self.started = None
                        self.save()
            finally:
                with self.lock:
                    self.elapsed += time.monotonic()-self.run_started
                    self.run_started = None
                    self.current = None
                    self.started = None
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

@st.fragment(run_every=1)
def evaluation_live_dashboard(worker, tokens, imported):
    now = time.monotonic()
    with worker.lock:
        entries = [dict(status="Evaluation Error" if imported[t][1] else "Evaluated") if t in imported else dict(worker.cache.get(t,{})) for t in tokens]
        current = worker.current
        started = worker.started
        elapsed = worker.elapsed + (now-worker.run_started if worker.run_started is not None else 0)
        phase = worker.response_phase or ""
        mode = worker.response_mode
        chars = worker.received_chars
        first = worker.first_response_seconds
        paused = worker.paused
        stopped = worker.critical_stop
        streak = list(worker.error_streak)
        checkpoint_error = worker.checkpoint_error
        busy = bool(worker.thread and worker.thread.is_alive())
    total = len(entries)
    evaluated = sum(e.get("status") == "Evaluated" for e in entries)
    errors = sum(e.get("status") == "Evaluation Error" for e in entries)
    running = sum(e.get("status") == "Running" for e in entries) if busy else 0
    finished = [e for e in entries if e.get("status") in ("Evaluated","Evaluation Error") and e.get("seconds") is not None]
    current_entry = next((e for e in entries if e.get("status") == "Running"),{}) if busy else {}
    retry_at = current_entry.get("retry_at")
    retry_phase = current_entry.get("retry_phase","")
    status = "Idle — start or resume evaluation."
    retry_status = "No retry pending."
    if busy:
        status = f"Evaluating question No. {current} | {mode}" if current is not None else "Preparing next question"
        if retry_at is not None and retry_phase == "Waiting for Retry":
            remaining = max(0,int(retry_at-now+0.999))
            attempt = current_entry.get("retry_count",0)+1
            retry_status = f"Waiting for Retry {attempt} — {remaining}s" if remaining else "Retry due — preparing request"
            retry_status += " | " + current_entry.get("error_type","") + ": " + current_entry.get("error","")
        elif retry_phase.startswith("Retrying"):
            retry_status = retry_phase + " — Sending API request"
        else:
            retry_status = phase or "Waiting for response"
    elif stopped:
        status = "STOPPED — " + (streak[-1][2] if streak else "Critical error")
    elif paused:
        status = "Evaluation paused. Resume to continue."
    elif total and evaluated+errors == total:
        status = "Evaluation finished."
    st.subheader("Live Evaluation Dashboard")
    for col,label,value in zip(st.columns(5),("Eligible","Evaluated","Pending","Running","Errors"),(total,evaluated,max(0,total-evaluated-errors-running),running,errors)):
        col.metric(label,value)
    st.progress(min(1.0,(evaluated+errors)/total) if total else 0.0)
    t1,t2,t3 = st.columns(3)
    t1.metric("Total elapsed",f"{int(elapsed)//3600:02d}:{int(elapsed)//60%60:02d}:{int(elapsed)%60:02d}")
    t2.metric("Average / request",f"{sum(e['seconds'] for e in finished)/len(finished):.2f} s" if finished else "—")
    t3.metric("Current request",f"{max(0,now-started):.0f} s" if busy and started is not None else "—")
    st.info(status)
    m1,m2 = st.columns(2)
    m1.metric("Received answer characters",chars if busy else 0)
    m2.metric("First response",f"{first:.2f} s" if busy and first is not None else "—")
    st.text(retry_status)
    st.caption("Local checkpoint: "+str(worker.path))
    st.caption(("Checkpoint error: "+checkpoint_error) if checkpoint_error else "Live status updates every second.")

def card_value(value):
    return value is not None and pd.notna(value) and str(value).strip().lower() not in ("", "nan", "none", "null")

def card_text(value):
    return str(value) if card_value(value) else "—"

def card_number(value):
    try:
        n = float(value)
        return n if pd.notna(n) and abs(n) != float("inf") else None
    except (TypeError, ValueError):
        return None

def reference_urls(value):
    # Conservative matching: preserve path, query, fragment and scheme.
    # Extract literal HTTP(S) links, including Markdown links.
    if not card_value(value):
        return {}
    found = {}
    for match in re.finditer(r"""https?://[^\s<>"'\x00-\x1f]+""", str(value), re.I):
        url = match.group().rstrip(".,;!?。，”’、")
        while url.endswith(")") and url.count(")") > url.count("("):
            url = url[:-1]
        while url.endswith("]") and url.count("]") > url.count("["):
            url = url[:-1]
        try:
            p = urlsplit(url)
            if not p.hostname or p.username or p.password:
                continue
            port = p.port
            host = p.hostname.lower()
            if ":" in host:
                host = "[" + host + "]"
            scheme = p.scheme.lower()
            if port is not None and (scheme, port) not in (("http",80),("https",443)):
                host += ":" + str(port)
            normalized = p._replace(scheme=scheme,netloc=host,path=p.path or "/").geturl()
            found.setdefault(normalized,url)
        except ValueError:
            continue
    return found

def render_reference_comparison(card):
    st.subheader("Reference Comparison")
    score = card_number(card.get("reference_accuracy"))
    st.metric("Reference Accuracy (AI)",f"{score:.2f}%" if score is not None else "N/A")
    if card.get("include_reference") is False:
        st.caption("Reference excluded from final score. URL comparison below is informational only.")
    left,right = st.columns(2)
    for col,label,field in ((left,"Expected Reference","expected_reference"),(right,"Generated Reference","generated_reference")):
        with col:
            with st.container(border=True):
                st.markdown("**"+label+"**")
                st.text(card_text(card.get(field)))
    expected = reference_urls(card.get("expected_reference"))
    generated = reference_urls(card.get("generated_reference"))
    if not expected and not generated:
        st.caption("URL comparison: N/A — no HTTP(S) URLs found in reference fields.")
        return
    st.markdown("**Reference URL Comparison**")
    if not expected:
        st.caption("N/A — no expected URL is available. Generated URLs are shown without judging their accuracy.")
        st.dataframe(pd.DataFrame([{"Generated URL":u} for u in generated.values()]),hide_index=True,use_container_width=True)
        return
    matched = sorted(expected.keys() & generated.keys())
    missing = sorted(expected.keys() - generated.keys())
    extra = sorted(generated.keys() - expected.keys())
    precision = len(matched)/len(generated) if generated else 0.0
    recall = len(matched)/len(expected)
    f1 = 2*precision*recall/(precision+recall) if precision+recall else 0.0
    for col,label,value in zip(st.columns(3),("Matched URLs","Missing URLs","Extra URLs"),(len(matched),len(missing),len(extra))):
        col.metric(label,value)
    for col,label,value in zip(st.columns(3),("URL Precision","URL Recall","URL F1"),(precision,recall,f1)):
        col.metric(label,f"{value:.2%}")
    rows = [{"Expected URL":expected[k],"Generated URL":generated[k],"Result":"Matched"} for k in matched]
    rows += [{"Expected URL":expected[k],"Generated URL":"","Result":"Missing"} for k in missing]
    rows += [{"Expected URL":"","Generated URL":generated[k],"Result":"Extra"} for k in extra]
    st.dataframe(pd.DataFrame(rows),hide_index=True,use_container_width=True,column_config={"Expected URL":st.column_config.LinkColumn("Expected URL"),"Generated URL":st.column_config.LinkColumn("Generated URL")})
    st.caption("Unique literal URLs compared locally. Extra does not mean invalid. No link verification or score changes.")

def local_pdf_browser():
    import os
    import shutil
    candidates = []
    for root in (os.environ.get("PROGRAMFILES(X86)"), os.environ.get("PROGRAMFILES"), os.environ.get("LOCALAPPDATA")):
        if root:
            candidates.extend([Path(root)/"Microsoft/Edge/Application/msedge.exe", Path(root)/"Google/Chrome/Application/chrome.exe"])
    for command in ("msedge", "microsoft-edge", "google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(command)
        if found:
            candidates.append(Path(found))
    candidates.extend([Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"), Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")])
    return next((str(p) for p in candidates if p.is_file()), None)

def print_report_html(html):
    """Render self-contained local HTML without requiring Playwright on Windows."""
    import tempfile
    import subprocess
    browser = local_pdf_browser()
    errors = []
    if browser:
        with tempfile.TemporaryDirectory(prefix="genai_report_") as tmp:
            root = Path(tmp)
            src, dest = root/"report.html", root/"report.pdf"
            src.write_text(html.replace("<head>", "<head><meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:\">",1), encoding="utf-8")
            try:
                proc = subprocess.run([browser, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--disable-background-networking", "--no-pdf-header-footer", "--user-data-dir="+str(root/"profile"), "--print-to-pdf="+str(dest), src.as_uri()], capture_output=True, timeout=180, check=False)
                if dest.is_file():
                    data = dest.read_bytes()
                    if data.startswith(b"%PDF"):
                        return data
                errors.append("Installed browser did not produce a PDF (exit code "+str(proc.returncode)+").")
            except (OSError, subprocess.TimeoutExpired) as exc:
                errors.append(type(exc).__name__)
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            instance = pw.chromium.launch()
            try:
                page = instance.new_page()
                page.route("**/*", lambda route: route.abort())
                page.set_content(html, wait_until="load")
                page.evaluate("document.fonts.ready")
                return page.pdf(format="A4", print_background=True, prefer_css_page_size=True)
            finally:
                instance.close()
    except Exception as exc:
        raise RuntimeError("PDF export requires an installed Microsoft Edge or Google Chrome, or Playwright with Chromium. " + " ".join(errors) + " " + type(exc).__name__) from exc

def dashboard_export_data(report, scope="All evaluated questions", smooth=False):
    metrics = ("precision","recall","f1_score")
    evaluated = report[report["evaluation_status"]=="Evaluated"].copy()
    scores = pd.to_numeric(evaluated["evaluation_score"], errors="coerce").dropna()
    summary = {"Total questions":len(report), "Evaluated":len(evaluated), "Average score (%)":float(scores.mean()) if len(scores) else None,
               "Pass rate (%)":float((evaluated.loc[scores.index,"evaluation_result"]=="Pass").mean()*100) if len(scores) else None}
    for label in ("Pass","Not pass","Review required"):
        summary[label] = int((evaluated["evaluation_result"]==label).sum())
    summary["Evaluation errors"] = int((report["evaluation_status"]=="Evaluation Error").sum())
    summary["Pending"] = int((report["evaluation_status"]=="Pending").sum())
    for field in metrics:
        values = pd.to_numeric(evaluated[field],errors="coerce").dropna()
        summary["Average "+field+" (%)"] = float(values.mean()*100) if len(values) else None
    trend = evaluated[["number",*metrics]].copy()
    for field in metrics:
        trend[field] = pd.to_numeric(trend[field],errors="coerce")*100
    trend = trend.dropna(subset=list(metrics))
    trend["_sort"] = pd.to_numeric(trend["number"],errors="coerce")
    trend = trend.sort_values("_sort",kind="stable",na_position="last").drop(columns="_sort")
    if smooth:
        trend[list(metrics)] = trend[list(metrics)].rolling(10,min_periods=1).mean()
    if scope == "Latest 100 questions":
        trend = trend.tail(100)
    return summary, trend

def dashboard_pdf(report, engine, include_reference, threshold, scope, smooth, weights):
    from html import escape
    summary, trend = dashboard_export_data(report,scope,smooth)
    def display(value):
        return "N/A" if value is None else f"{value:.2f}" if isinstance(value,float) else str(value)
    def chart(field,label,color):
        if trend.empty:
            return "<h2>"+label+"</h2><p>No evaluated metric data.</p>"
        n=len(trend)
        xs=[48+640*i/max(1,n-1) for i in range(n)]
        ys=[170-140*max(0,min(100,float(v)))/100 for v in trend[field]]
        parts=['<section><h2>'+label+' Trend</h2><svg viewBox="0 0 720 210" width="100%" xmlns="http://www.w3.org/2000/svg">']
        for value in (0,25,50,75,100):
            y=170-1.4*value
            parts.append(f'<line x1="48" x2="688" y1="{y}" y2="{y}" stroke="#ddd"/><text x="42" y="{y+4}" text-anchor="end" font-size="11">{value}%</text>')
        points=" ".join(f"{x:.2f},{y:.2f}" for x,y in zip(xs,ys))
        parts.append(f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="2"/>')
        if n<=100:
            parts.extend(f'<circle cx="{x}" cy="{y}" r="2" fill="{color}"/>' for x,y in zip(xs,ys))
        for i in sorted(set(round(j*(n-1)/min(8,max(1,n-1))) for j in range(min(8,max(1,n-1))+1))):
            parts.append(f'<text x="{xs[i]}" y="188" text-anchor="middle" font-size="10">{escape(str(trend.iloc[i]["number"]))}</text>')
        parts.append('<text x="360" y="205" text-anchor="middle" font-size="11">Question No.</text></svg></section>')
        return "".join(parts)
    html=['<!doctype html><html><head><meta charset="utf-8"><style>@page{size:A4;margin:14mm}body{font-family:"Leelawadee UI",Tahoma,Arial,sans-serif;color:#302841;font-size:11pt}h1,h2{color:#66518f}h2{font-size:14pt}table{border-collapse:collapse;width:100%}td,th{padding:6px;border:1px solid #ded5ec;text-align:left}th{background:#f1edf8}section{break-inside:avoid;border:1px solid #ded5ec;padding:8px;margin:10px 0} .kpi{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}.kpi div{background:#f1edf8;padding:10px;border-radius:6px}.kpi b{display:block;font-size:18pt}</style></head><body>']
    html.append("<h1>Evaluation Overview Dashboard</h1><p>Softnix GenAI Testing Studio · "+escape(engine)+" · "+escape(datetime.now().strftime("%Y-%m-%d %H:%M"))+"</p>")
    html.append("<p>Reference: "+("Enabled" if include_reference else "Disabled")+" · Passing score: "+str(threshold)+"% · "+escape(scope)+" · "+("Moving average (10)" if smooth else "Individual scores")+"</p>")
    html.append('<div class="kpi">'+''.join(f'<div>{escape(k)}<b>{escape(display(v))}</b></div>' for k,v in summary.items())+'</div>')
    evaluated=report[report["evaluation_status"]=="Evaluated"]
    if engine!="Key Point F1":
        html.append("<h2>Quality Assessment</h2><table><tr><th>Criterion</th><th>Average score (%)</th><th>Weight (%)</th></tr>")
        for field,weight in weights.items():
            if weight>0:
                values=pd.to_numeric(evaluated[field],errors="coerce").dropna()
                html.append(f"<tr><td>{escape(field.replace('_',' ').title())}</td><td>{display(float(values.mean()) if len(values) else None)}</td><td>{weight:.2f}</td></tr>")
        html.append("</table>")
    if engine!="Weighted only":
        for field,label,color in (("precision","Precision","#3979C3"),("recall","Recall","#169B76"),("f1_score","F1 Score","#8155BC")):
            html.append(chart(field,label,color))
        html.append("<h2>Key Point Distribution</h2><table><tr>"+"".join(f"<th>{k.upper()}</th>" for k in ("tp","partial","fp","fn","ref","neutral"))+"</tr><tr>"+"".join(f"<td>{int(pd.to_numeric(evaluated[k],errors='coerce').sum())}</td>" for k in ("tp","partial","fp","fn","ref","neutral"))+"</tr></table>")
    html.append("</body></html>")
    return print_report_html("".join(html))

def report_excel_bytes(sheets, trend_charts=False):
    from openpyxl.chart import LineChart, BarChart, Reference
    from openpyxl.chart.label import DataLabelList
    buf=io.BytesIO()
    with pd.ExcelWriter(buf,engine="openpyxl") as writer:
        for title,frame in sheets.items():
            frame.to_excel(writer,sheet_name=title,index=False)
            ws=writer.sheets[title]
            ws.freeze_panes="A2"
            ws.auto_filter.ref=ws.dimensions
            for cell in ws[1]:
                cell.fill=PatternFill("solid",fgColor="66518F")
                cell.font=Font(color="FFFFFF",bold=True)
                cell.alignment=Alignment(wrap_text=True,vertical="center")
            for col in ws.columns:
                letter=col[0].column_letter
                width=max(14,min(55,max((len(str(c.value or "")) for c in col),default=0)+2))
                ws.column_dimensions[letter].width=width
                for cell in col[1:]:
                    if isinstance(cell.value,str):
                        cell.value=ILLEGAL_CHARACTERS_RE.sub("",cell.value)[:32767]
                        cell.data_type="s"
                        cell.alignment=Alignment(wrap_text=True,vertical="top")
                    elif isinstance(cell.value,float):
                        cell.number_format="0.00"
        if trend_charts and "Trends" in writer.sheets:
            ws=writer.sheets["Trends"]
            if ws.max_row>1:
                for i,label,color in ((2,"Precision","3979C3"),(3,"Recall","169B76"),(4,"F1 Score","8155BC")):
                    ch=LineChart()
                    ch.title=label+" Trend"
                    ch.y_axis.title="Score (%)"
                    ch.y_axis.scaling.min=0
                    ch.y_axis.scaling.max=100
                    ch.x_axis.title="Question No."
                    ch.add_data(Reference(ws,min_col=i,min_row=1,max_row=ws.max_row),titles_from_data=True)
                    ch.set_categories(Reference(ws,min_col=1,min_row=2,max_row=ws.max_row))
                    ch.series[0].graphicalProperties.line.solidFill=color
                    ch.legend=None
                    ch.width=22
                    ch.height=8
                    ws.add_chart(ch,"F"+str(2+(i-2)*17))
    return buf.getvalue()

def dashboard_excel(report, engine, include_reference, threshold, scope, smooth, weights):
    summary,trend=dashboard_export_data(report,scope,smooth)
    config={"Engine":engine,"Include reference":include_reference,"Passing score":threshold,"Trend range":scope,"Moving average":smooth,**weights}
    return report_excel_bytes({"Dashboard":pd.DataFrame(list(summary.items()),columns=["Metric","Value"]),
        "Trends":trend.rename(columns={"number":"Question No.","precision":"Precision (%)","recall":"Recall (%)","f1_score":"F1 Score (%)"}),
        "Configuration":pd.DataFrame(list(config.items()),columns=["Setting","Value"]),
        "Evaluation Results":report},trend_charts=True)

def cards_excel(cards, weights):
    rows=[card for card,_ in cards]
    sheets={"Report Cards":pd.DataFrame(rows),"Weights":pd.DataFrame(list(weights.items()),columns=["Criterion","Weight (%)"])}
    for field,title in (("ground_truth_key_points","Ground Truth Key Points"),("ai_key_points","AI Key Points"),("point_by_point_analysis","Point-by-Point Analysis")):
        items=[]
        for card,details in cards:
            for point in (details.get("evaluation_process") or {}).get(field,[]):
                items.append(dict(number=card.get("number"),**point))
        sheets[title]=pd.DataFrame(items) if items else pd.DataFrame(columns=["number","id","text"])
    return report_excel_bytes(sheets)

def build_card_pdf(cards, weights):
    # Installed Edge/Chrome or optional Playwright renders Thai and paginated HTML.
    from html import escape
    from math import pi
    def esc(v):
        return escape(card_text(v),quote=True)
    def percent(v, scale=1):
        n = card_number(v)
        return f"{n*scale:.2f}%" if n is not None else "N/A"
    def section(title, value):
        return f"<h3>{escape(title)}</h3><div class='text'>{esc(value)}</div>"
    def table(rows, fields):
        if not rows:
            return "<p>N/A</p>"
        return "<table><thead><tr>"+"".join(f"<th>{escape(f)}</th>" for f in fields)+"</tr></thead><tbody>"+"".join("<tr>"+"".join(f"<td>{esc(row.get(f))}</td>" for f in fields)+"</tr>" for row in rows)+"</tbody></table>"
    logo = Path(__file__).with_name("softnix-logo.png")
    brand = "<strong>Softnix · GenAI Testing Studio</strong>"
    if logo.is_file():
        brand = "<img class='logo' src='data:image/png;base64,"+base64.b64encode(logo.read_bytes()).decode("ascii")+"'>"+brand
    html = ["""<!doctype html><html><head><meta charset="utf-8"><style>
    @page {size:A4;margin:15mm 13mm} *{box-sizing:border-box} body{font-family:'Noto Sans Thai','Leelawadee UI','Tahoma','Arial',sans-serif;font-size:11pt;color:#302841;line-height:1.55;margin:0} h1{font-size:22pt;margin:12px 0} h2{font-size:15pt;color:#66518f;margin:20px 0 8px} h3{font-size:11pt;color:#66518f;margin:12px 0 4px} .brand{display:flex;align-items:center;gap:12px;color:#66518f;border-bottom:2px solid #ddd2ed;padding-bottom:10px}.logo{max-width:105px;max-height:40px}.card+.card{break-before:page}.metrics{display:flex;gap:8px;break-inside:avoid}.metric{flex:1;background:#f1edf8;border-radius:8px;padding:10px}.metric b{display:block;font-size:17pt;color:#66518f}.charts{display:flex;gap:16px;break-inside:avoid}.chart{flex:1;border:1px solid #ddd2ed;padding:10px;border-radius:8px;min-width:0}.bar{height:9px;background:#eee9f8;border-radius:4px;overflow:hidden}.bar span{display:block;height:100%;background:#a18acb}.text,td{white-space:pre-wrap;overflow-wrap:anywhere;word-break:break-word} .text{border:1px solid #e7e2ef;padding:9px;border-radius:6px} table{border-collapse:collapse;width:100%;table-layout:fixed;font-size:9pt}th,td{border:1px solid #ddd2ed;padding:5px;vertical-align:top}th{background:#f1edf8;text-align:left}thead{display:table-header-group}tr{break-inside:avoid}h2,h3{break-after:avoid}.muted{color:#746b82;font-size:9pt}.status{font-weight:bold;color:#66518f}svg{display:block;margin:auto} .legend{font-size:9pt} </style></head><body>"""]
    labels = ["TP","PARTIAL","FP","FN","REF","NEUTRAL"]
    colors = ["#45AA80","#E8BB53","#DF6B79","#EB975C","#779BD8","#A5A5B4"]
    for card, details in cards:
        html.append("<article class='card'><div class='brand'>"+brand+"</div><h1>Question Report Card — No. "+esc(card.get("number"))+"</h1><p class='status'>"+esc(card.get("display_result"))+"</p>")
        html.append("<div class='metrics'>"+"".join(f"<div class='metric'>{label}<b>{percent(card.get(key),scale)}</b></div>" for label,key,scale in (("Overall Score","evaluation_score",1),("Precision","precision",100),("Recall","recall",100),("F1 Score","f1_score",100)))+"</div>")
        html.append("<h2>Evaluation charts</h2><div class='charts'><div class='chart'><strong>Key Point Distribution</strong>")
        counts = [card_number(card.get(k.lower())) for k in labels]
        if all(v is not None and v>=0 for v in counts) and sum(counts)>0:
            total = sum(counts)
            circumference = 2*pi*54
            offset = 0
            html.append("<svg width='160' height='145' viewBox='0 0 160 145'>")
            for n,c in zip(counts,colors):
                length = n/total*circumference
                if n:
                    html.append(f"<circle cx='80' cy='72' r='54' fill='none' stroke='{c}' stroke-width='22' stroke-dasharray='{length} {circumference-length}' stroke-dashoffset='{-offset}' transform='rotate(-90 80 72)'/>")
                offset += length
            html.append(f"<text x='80' y='79' text-anchor='middle' font-size='24'>{int(total)}</text></svg><div class='legend'>")
            html.append(" · ".join(f"<span style='color:{c}'>&#9632;</span> {k}: {int(n)}" for k,n,c in zip(labels,counts,colors))+"</div>")
        else:
            html.append("<p>N/A</p>")
        if card.get("scoring_engine") == "Key Point F1":
            html.append("</div><div class='chart'><strong>Key Point Metrics</strong>")
            for label,field in (("Precision","precision"),("Recall","recall"),("F1 Score","f1_score")):
                value = card_number(card.get(field))
                n = value*100 if value is not None else None
                html.append(f"<div>{label} — {percent(n)}</div><div class='bar'><span style='width:{max(0,min(100,n or 0))}%'></span></div>")
            html.append("<p>Final score = F1 × 100</p>")
        else:
            html.append("</div><div class='chart'><strong>Quality Assessment</strong>")
        for name,weight in weights.items():
            if weight <= 0:
                continue
            n = card_number(card.get(name))
            html.append(f"<div>{escape(name.replace('_',' ').title())} — {percent(n)} <span class='muted'>(Weight {weight}%)</span></div><div class='bar'><span style='width:{max(0,min(100,n or 0))}%'></span></div>")
        html.append("</div></div><h2>Question &amp; Answer Comparison</h2>")
        for title,key in (("Question","question"),("Expected Answer","expected_answer"),("Generated Answer","generated_answer")):
            html.append(section(title,card.get(key)))
        html.append("<h2>Reference Comparison — "+percent(card.get("reference_accuracy"))+"</h2>")
        if card.get("include_reference") is False:
            html.append("<p>Reference excluded from final score. URL comparison is informational only.</p>")
        for title,key in (("Expected Reference","expected_reference"),("Generated Reference","generated_reference")):
            html.append(section(title,card.get(key)))
        expected,generated = reference_urls(card.get("expected_reference")),reference_urls(card.get("generated_reference"))
        if expected:
            m = sorted(expected.keys() & generated.keys())
            missing = sorted(expected.keys()-generated.keys())
            extra = sorted(generated.keys()-expected.keys())
            p = len(m)/len(generated) if generated else 0
            recall = len(m)/len(expected)
            f1 = 2*p*recall/(p+recall) if p+recall else 0
            html.append(f"<h3>URL Matching</h3><p>Matched: {len(m)} · Missing: {len(missing)} · Extra: {len(extra)}<br>Precision: {p:.2%} · Recall: {recall:.2%} · F1: {f1:.2%}</p>")
            rows = [{"Expected URL":expected[k],"Generated URL":generated[k],"Result":"Matched"} for k in m]
            rows += [{"Expected URL":expected[k],"Generated URL":"","Result":"Missing"} for k in missing]
            rows += [{"Expected URL":"","Generated URL":generated[k],"Result":"Extra"} for k in extra]
            html.append(table(rows,["Expected URL","Generated URL","Result"]))
        else:
            html.append("<p class='muted'>URL comparison: N/A — no expected URLs.</p>")
        html.append("<h2>Evaluation Summary</h2>")
        for title,key in (("Summary","summary"),("Reason","evaluation_reason"),("Missing Points","missing_points"),("Incorrect / Unverified Points","incorrect_points"),("Critical Mismatch","critical_mismatch"),("Human Review","review_required"),("Precision Reason","precision_reason"),("Recall Reason","recall_reason"),("F1 Reason","f1_reason")):
            html.append(section(title,card.get(key)))
        process = details.get("evaluation_process") or {}
        html.append("<h2>Detailed Key Point Analysis</h2>")
        for key,title,fields in (("ground_truth_key_points","Ground Truth Key Points",["id","text"]),("ai_key_points","AI Key Points",["id","text"]),("point_by_point_analysis","Point-by-Point Analysis",["gt_id","ai_id","classification","reason"])):
            html.append("<h3>"+title+"</h3>"+table(process.get(key,[]),fields))
        if card_value(card.get("error_detail")):
            html.append(section("Error Detail",card.get("error_detail")))
        if card_value(card.get("retry_history")) and card.get("retry_history")!="[]":
            html.append(section("Retry History",card.get("retry_history")))
        html.append("</article>")
    html.append("</body></html>")
    return print_report_html("".join(html))

def render_evaluation_card(card, weights, names, details):
    import altair as alt
    st.subheader("Question Report Card — No. "+card_text(card.get("number")))
    status = card_text(card.get("display_result"))
    if status == "Pass":
        st.success(status)
    elif status in ("Not pass","Error") or card.get("evaluation_status") == "Evaluation Error":
        st.error(status+" | "+card_text(card.get("error_detail")) if card.get("evaluation_status") == "Evaluation Error" else status)
    elif status == "Review required":
        st.warning(status)
    else:
        st.info(status)
    for col,label,key,scale in zip(st.columns(4),("Overall Score","Precision","Recall","F1 Score"),("evaluation_score","precision","recall","f1_score"),(1,100,100,100)):
        value = card_number(card.get(key))
        col.metric(label,f"{value*scale:.2f}%" if value is not None else "—")
    left,right = st.columns(2)
    labels = ["TP","PARTIAL","FP","FN","REF","NEUTRAL"]
    colors = ["#45AA80","#E8BB53","#DF6B79","#EB975C","#779BD8","#A5A5B4"]
    counts = [card_number(card.get(k.lower())) for k in labels]
    with left:
        with st.container(border=True):
            st.markdown("**Key Point Distribution**")
            if all(v is not None and v >= 0 for v in counts) and sum(counts)>0:
                frame = pd.DataFrame({"Classification":labels,"Count":counts,"Order":range(6)})
                base = alt.Chart(frame).mark_arc(innerRadius=65,outerRadius=100).encode(theta=alt.Theta("Count:Q"),color=alt.Color("Classification:N",scale=alt.Scale(domain=labels,range=colors),legend=alt.Legend(orient="bottom",columns=3)),order="Order:Q",tooltip=["Classification:N","Count:Q"])
                center = alt.Chart(pd.DataFrame({"Total":[str(int(sum(counts)))]})).mark_text(fontSize=30,fontWeight="bold",color="#66518F").encode(text="Total:N")
                st.altair_chart((base+center).properties(height=275),use_container_width=True)
                for col,label,value in zip(st.columns(3),labels[:3],counts[:3]):
                    col.metric(label,int(value))
                for col,label,value in zip(st.columns(3),labels[3:],counts[3:]):
                    col.metric(label,int(value))
            else:
                st.caption("No key point classification data available.")
    with right:
        with st.container(border=True):
            st.markdown("**Key Point Metrics**" if card.get("scoring_engine") == "Key Point F1" else "**Quality Assessment**")
            if card.get("scoring_engine") == "Key Point F1":
                for label, field in (("Precision","precision"),("Recall","recall"),("F1 Score","f1_score")):
                    metric = card_number(card.get(field))
                    st.caption(label)
                    if metric is not None:
                        st.progress(max(0.0,min(1.0,metric)), text=f"{metric*100:.2f}%")
                st.caption("Final score is F1 × 100. Weighted criteria are not used.")
            rows = [{"Criterion":n.replace("_"," ").title(),"Score":card_number(card.get(n)),"Weight":weights[n]} for n in names if weights[n] > 0]
            valid_rows = [x for x in rows if x["Score"] is not None]
            if valid_rows:
                frame = pd.DataFrame(valid_rows)
                chart = alt.Chart(frame).mark_bar(color="#A18ACB",cornerRadiusEnd=4).encode(x=alt.X("Score:Q",scale=alt.Scale(domain=[0,100]),title="Score (%)"),y=alt.Y("Criterion:N",sort=[x["Criterion"] for x in rows],title=None),tooltip=["Criterion:N",alt.Tooltip("Score:Q",format=".2f"),"Weight:Q"])
                st.altair_chart(chart.properties(height=240),use_container_width=True)
            for item in rows:
                st.caption(f"{item['Criterion']} · Weight {item['Weight']}% · " + (f"{item['Score']:.2f}%" if item["Score"] is not None else "N/A"))
    st.subheader("Question & Answer Comparison")
    st.write(card_text(card.get("question")))
    for col,label,field in zip(st.columns(2),("Expected Answer","Generated Answer"),("expected_answer","generated_answer")):
        with col:
            with st.container(border=True):
                st.markdown("**"+label+"**")
                st.write(card_text(card.get(field)))
    render_reference_comparison(card)
    st.subheader("Evaluation Summary")
    st.write(card_text(card.get("summary") if card_value(card.get("summary")) else card.get("evaluation_reason")))
    for field,label in (("critical_mismatch","Critical mismatch"),("review_required","Human review required")):
        value = card.get(field)
        if card_value(value) and str(value).lower() in ("true","1","1.0","yes"):
            st.warning(label)
    with st.expander("Missing points / Incorrect or unverified points"):
        st.markdown("**Missing points**")
        st.write(card_text(card.get("missing_points")))
        st.markdown("**Incorrect / unverified points**")
        st.write(card_text(card.get("incorrect_points")))
        st.markdown("**Evaluation reason**")
        st.write(card_text(card.get("evaluation_reason")))
    if details.get("validation_repairs"):
        with st.expander("Smart Repair — validation passed",expanded=False):
            st.success("Structural repair passed strict validation. Classifications were not changed.")
            for change in details["validation_repairs"]:
                st.text(change)
    with st.expander("Scoring Breakdown"):
        if details.get("counts_recalculated") is True:
            st.info("Classification counts were recalculated locally from validated key points; no extra API call was needed.")
        st.dataframe(pd.DataFrame(rows),hide_index=True,use_container_width=True)
        for n in ("precision_reason","recall_reason","f1_reason"):
            st.markdown("**"+n.replace("_"," ").title()+"**")
            st.write(card_text(details.get(n,card.get(n))))
    with st.expander("Detailed Key Point Analysis"):
        process = details.get("evaluation_process") or {}
        if process:
            st.write(card_text(process.get("generated_instructions")))
            for field,label in (("ground_truth_key_points","Ground Truth Key Points"),("ai_key_points","AI Key Points"),("point_by_point_analysis","Point-by-Point Analysis")):
                st.markdown("**"+label+"**")
                st.dataframe(pd.DataFrame(process.get(field,[])),hide_index=True,use_container_width=True)
        else:
            st.caption("Detailed point-by-point data unavailable for this row.")
    if card_value(card.get("retry_history")) and card.get("retry_history") != "[]":
        with st.expander("Retry History"):
            try:
                st.dataframe(pd.DataFrame(json.loads(card["retry_history"])),hide_index=True)
            except (TypeError,ValueError):
                st.text(str(card["retry_history"]))
    st.caption("Report snapshot — use Refresh reports for current results.")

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
    <div class="evaluation-studio-heading"><span class="evaluation-studio-icon">✦</span>AI Evaluation Studio · V2.4.6</div>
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

@st.fragment(run_every=2)
def live_status(auto_tick=None):
    # Fixed component tree: no full app rerun, tables, charts or Excel generation.
    if auto_tick is not None:
        auto_tick()
    j = st.session_state.get("job")
    w = st.session_state.get("evaluation_worker")
    test_status = "Idle"
    test_detail = ""
    test_time = 0.0
    test_progress = 0.0
    if j is not None:
        with j.lock:
            rows = list(j.rows)
            done = sum(r["status"] in ("Success","Review","Fail","Error") for r in rows)
            test_progress = done / len(rows) if rows else 0.0
            test_status = f"{done}/{len(rows)} complete"
            test_detail = j.failure or j.request_phase or ""
            test_time = time.monotonic()-j.request_started if j.request_started is not None else 0.0
    eval_status = "Idle"
    eval_detail = ""
    eval_time = 0.0
    if w is not None:
        with w.lock:
            done = sum(e.get("status") == "Evaluated" for e in w.cache.values())
            failed = sum(e.get("status") == "Evaluation Error" for e in w.cache.values())
            eval_status = f"{done} evaluated · {failed} errors"
            eval_detail = (f"Question {w.current} · " if w.current is not None else "") + (w.response_phase or "")
            if w.critical_stop and w.error_streak:
                eval_detail = "STOPPED: " + w.error_streak[-1][2]
            eval_time = time.monotonic()-w.started if w.started is not None else 0.0
    st.subheader("Live status · refreshes every 2 seconds")
    left,right = st.columns(2)
    with left:
        st.metric("Testing",test_status)
        st.progress(test_progress)
        st.text(f"Current request: {test_time:.0f}s")
        st.text(test_detail[:1000])
    with right:
        st.metric("Evaluation",eval_status)
        st.text(f"Current request: {eval_time:.0f}s")
        st.text(eval_detail[:1000])
        if st.button("Stop live evaluation",key="ev_live_stop",disabled=not bool(w and w.thread and w.thread.is_alive())):
            w.paused = True
            w.stop.set()

st.button("Refresh reports",key="refresh_reports",help="Refresh tables, configuration, charts and Excel exports without restarting jobs.")
dashboard()
testing_export()
with st.expander("AI Evaluation Studio", expanded=False):
    auto_tick = evaluation_workspace()
live_status(auto_tick)

