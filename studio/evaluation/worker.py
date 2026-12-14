"""evaluation / worker."""

from studio.core.debug import DebugStore
import json
import time
import uuid
import threading
from pathlib import Path
from studio.core.errors import FATAL_API_ERRORS, retry_diagnostics, EvaluationJSONError, retry_kind, safe_error, retry_delay
from studio.evaluation.client import evaluate_one

import logging
logger = logging.getLogger(__name__)

class EvaluationWorker:
    def __init__(self):
        self.lock = threading.RLock()
        self.cache = {}
        self.debug = DebugStore()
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
        logger.info("Evaluation batch started; questions=%d", len(work))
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
                            result = evaluate_one(row, engine, endpoint, key, timeout, actual_mode, on_progress, api_type, model, system_prompt, repair_note, include_reference, self.debug, attempt+1)
                            entry = dict(status="Evaluated", result=result)
                            break
                        except Exception as exc:
                            kind = retry_kind(exc)
                            detail = safe_error(exc,key)
                            with self.debug.lock:
                                if self.debug.enabled and self.debug.records:
                                    record = self.debug.records[-1]
                                    if record['number'] == str(row['number']) and record['attempt'] == attempt+1:
                                        record.update(error=detail,seconds=round(time.monotonic()-record['started'],2))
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
