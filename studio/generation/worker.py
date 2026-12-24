"""generation / worker."""

from studio.core.debug import DebugStore
import json
import time
import uuid
import threading
from pathlib import Path
import requests
from studio.core.errors import FATAL_API_ERRORS, RetryHTTPError, retry_diagnostics, AIResponseError, retry_kind, safe_error, retry_delay
from studio.core.api import read_stream, read_openai_stream, openai_messages
from studio.core.answers import answer_error_reason, clean_status_text, response_failure, check_api_error, review_reason, split_answer, format_references
from studio.generation.workbook import imported_testing_row, export

import logging
logger = logging.getLogger(__name__)

class Job:
    def __init__(self, questions, source_columns, source_rows, source_indices, resume=False, retry_statuses=()):
        self.debug = DebugStore()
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
        logger.info("Generation batch started; questions=%d", len(self.rows))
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
                    trace = None
                    try:
                        http_status = None
                        if mode == "Softnix Default API":
                            payload["response_mode"] = "streaming" if attempt_stream else "blocking"
                        else:
                            payload["stream"] = attempt_stream
                        trace = self.debug.begin(question_number,attempt+1,url,headers,payload,key)
                        with requests.post(url, headers=headers, json=payload, timeout=timeout, allow_redirects=False, stream=attempt_stream) as response:
                            http_status = response.status_code
                            if trace:
                                trace.set(status=http_status)
                                if http_status != 200:
                                    trace.set(response=response.text[:200000])
                            if http_status != 200:
                                raise RetryHTTPError.from_response(response,key)
                            if attempt_stream and "text/event-stream" in response.headers.get("Content-Type", "").lower():
                                data = read_stream(response,on_chunk=on_chunk,on_event=trace.event if trace else None) if mode == "Softnix Default API" else read_openai_stream(response,on_chunk=on_chunk,on_event=trace.event if trace else None)
                            else:
                                if trace:
                                    trace.set(response=response.text[:200000])
                                data = response.json()
                        if trace:
                            trace.set(response=data)
                        check_api_error(data)
                        answer = data["answer"] if mode == "Softnix Default API" else data["choices"][0]["message"]["content"]
                        if not isinstance(answer, str):
                            raise ValueError("Response content is not text")
                        if answer.strip():
                            last_raw_answer = answer
                            last_answer, last_references = split_answer(clean_status_text(answer))
                        if trace:
                            trace.set(answer=answer,parsed=dict(answer=last_answer,references=last_references),metadata={k:data.get(k) for k in ('model','model_name','service_name','usage','usage_metadata','citations','conversation_id')})
                        error_reason = answer_error_reason(answer)
                        if error_reason:
                            raise AIResponseError(error_reason)
                        failure = response_failure(answer)
                        if failure:
                            raise AIResponseError(failure)
                        if trace:
                            trace.finish()
                        break
                    except Exception as exc:
                        if trace:
                            trace.finish(safe_error(exc,key))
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
