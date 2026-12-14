"""core / errors."""

from datetime import datetime, timezone, timedelta
from urllib.parse import urlsplit
from email.utils import parsedate_to_datetime
import json
import re
import time
import requests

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
