"""Bounded, opt-in, session-memory API diagnostics. Never serialized to reports."""
import copy
import json
import re
import threading
import time
from urllib.parse import urlsplit

LIMIT = 200_000

def redact(value, secret=""):
    if isinstance(value, dict):
        return {str(k): "[REDACTED]" if re.search(r"authorization|cookie|token$|api[_-]?key|password|secret",str(k),re.I) else redact(v,secret) for k,v in value.items()}
    if isinstance(value, (list,tuple)):
        return [redact(v,secret) for v in value]
    if isinstance(value,str):
        if secret:
            value = value.replace(secret,"[REDACTED]")
        return re.sub(r"(?i)Bearer\s+[A-Za-z0-9._~+/=-]+","Bearer [REDACTED]",value)
    return value

def bounded(value, secret=""):
    text = json.dumps(redact(value,secret),ensure_ascii=False,default=str,indent=2)
    return text[:LIMIT] + ("\n[TRUNCATED]" if len(text)>LIMIT else "")

class DebugStore:
    def __init__(self):
        self.lock = threading.RLock()
        self.records = []
        self.enabled = False

    def configure(self, enabled):
        with self.lock:
            self.enabled = bool(enabled)

    def clear(self):
        with self.lock:
            self.records.clear()

    def snapshot(self):
        with self.lock:
            return copy.deepcopy(self.records)

    def begin(self, number, attempt, url, headers, payload, key):
        with self.lock:
            if not self.enabled:
                return None
            parts = urlsplit(url)
            endpoint = parts.scheme+"://"+(parts.hostname or "")+(":"+str(parts.port) if parts.port else "")+parts.path
            record = dict(number=str(number),attempt=attempt,endpoint=redact(endpoint,key),headers=bounded(headers,key),payload=bounded(payload,key),started=time.monotonic(),status=None,events="",response="",answer="",parsed="",error="",truncated=False)
            self.records.append(record)
            self.records[:] = self.records[-100:]
            return DebugAttempt(self,record,key)

class DebugAttempt:
    def __init__(self, store, record, key):
        self.store,self.record,self.key = store,record,key

    def set(self, **fields):
        with self.store.lock:
            for name,value in fields.items():
                self.record[name] = bounded(value,self.key) if name in ("response","answer","parsed","metadata") else redact(value,self.key)

    def event(self,line):
        with self.store.lock:
            if self.record["truncated"]:
                return
            try:
                value = line[5:].strip() if line.startswith("data:") else line
                value = bounded(json.loads(value),self.key) if value.startswith(("{","[")) and value!="[DONE]" else redact(value,self.key)
            except (ValueError,TypeError):
                value = redact(line,self.key)
            combined = self.record["events"] + value + "\n"
            self.record["events"] = combined[:LIMIT]
            self.record["truncated"] = len(combined)>LIMIT

    def finish(self,error=""):
        self.set(seconds=round(time.monotonic()-self.record["started"],2),error=error)
