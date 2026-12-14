"""evaluation / client."""

import json
import requests
from studio.core.errors import RetryHTTPError, AIResponseError, EvaluationJSONError, parse_evaluation_json, retry_kind
from studio.core.api import read_stream, openai_endpoint, read_openai_stream
from studio.core.answers import clean_status_text, response_failure, check_api_error
from studio.evaluation.validation import validate_hybrid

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

def evaluate_one(row, engine, endpoint, key, timeout, response_mode="blocking", on_progress=None, api_type="Softnix Default API", model="", system_prompt="", repair_note="", include_reference=True, debug=None, attempt=1):
    names = ["correctness", "completeness", "reference_accuracy", "relevance", "consistency"]
    request_url, payload = build_evaluation_request(row, endpoint, api_type, model, response_mode, engine, system_prompt, repair_note, include_reference)
    is_openai = api_type == "OpenAI Compatible API"
    streaming = payload.get("stream",False) if is_openai else payload["response_mode"] == "streaming"
    key = key.strip()
    headers = {"Authorization":"Bearer "+key,"Content-Type":"application/json"}
    body = json.dumps(payload,ensure_ascii=False,allow_nan=False).encode("utf-8")
    trace = debug.begin(row['number'],attempt,request_url,headers,payload,key) if debug else None
    with requests.post(request_url, headers=headers, data=body, timeout=timeout, stream=streaming, allow_redirects=False) as response:
        response.encoding = "utf-8"
        if trace:
            trace.set(status=response.status_code)
            if response.status_code != 200:
                trace.set(response=response.text[:200000])
        if response.status_code != 200:
            raise RetryHTTPError.from_response(response,key)
        content_type = response.headers.get("Content-Type","").lower()
        if streaming and "application/json" not in content_type and "html" not in content_type:
            try:
                data = read_openai_stream(response,on_progress,on_event=trace.event if trace else None) if is_openai else read_stream(response,on_progress=on_progress,on_event=trace.event if trace else None)
            except json.JSONDecodeError as exc:
                raise EvaluationJSONError("Streaming event JSON",exc,exc.doc) from exc
        else:
            try:
                if trace:
                    trace.set(response=response.text[:200000])
                data = response.json()
            except json.JSONDecodeError as exc:
                raise EvaluationJSONError("API response JSON",exc,exc.doc) from exc
        if trace:
            trace.set(response=data)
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
        if trace:
            trace.set(answer=answer,metadata={k:data.get(k) for k in ('model','model_name','service_name','usage','usage_metadata','citations','conversation_id')})
        raw = clean_status_text(answer).strip()
    try:
        result = parse_evaluation_json(raw)
    except (ValueError, TypeError):
        failure = response_failure(raw)
        if failure and not raw.lstrip().startswith(("{","[" ,"```")):
            raise AIResponseError(failure)
        raise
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
    if trace:
        trace.set(parsed=result)
        trace.finish()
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
