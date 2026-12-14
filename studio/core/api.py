"""core / api."""

import json
from studio.core.errors import AIResponseError

def read_stream(response, on_progress=None, on_chunk=None, on_event=None):
    """Experimental SSE adapter; require an explicit completion event."""
    chunks = []
    metadata = {}
    complete = False
    response.encoding = "utf-8"
    for line in response.iter_lines(decode_unicode=True):
        if on_event and line:
            on_event(line)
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

def read_openai_stream(response, on_progress=None, on_chunk=None, on_event=None):
    response.encoding = "utf-8"
    chunks = []
    model = ""
    usage = {}
    complete = False
    chars = 0
    for line in response.iter_lines(decode_unicode=True):
        if on_event and line:
            on_event(line)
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
