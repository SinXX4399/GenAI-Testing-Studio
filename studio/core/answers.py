"""core / answers."""

import re
from studio.core.errors import AIResponseError

INPUT_TOO_LONG_PATTERN = re.compile(
    r"(?:ข้อความ(?:\s*หรือ\s*ข้อมูล)?|ข้อมูล)\s*ที่คุณส่ง\s*"
    r"(?:(?:เข้า(?:มา|ไป|(?:สู่)?ระบบ)|进去|มา|ไป)\s*)?"
    r"(?:มี(?:ความ|ขนาด)\s*)?ยาว\s*(?:มาก\s*)?เกินไป"
)


def answer_error_reason(answer):
    # Keep the specific warning ahead of any generic support instruction.
    length_error = INPUT_TOO_LONG_PATTERN.search(re.sub(r"[\u200b\ufeff*_]", "", answer))
    if length_error:
        return length_error.group(0)
    if re.search(r"(?<![a-z0-9])timeout(?![a-z0-9])", answer, re.I):
        return "TIMEOUT"
    if "ไม่สามารถประมวลผลได้" in answer:
        return "ไม่สามารถประมวลผลได้"
    for phrase in ("กรุณาติดต่อผู้ดูแลระบบ", "ให้ติดต่อผู้ดูแลระบบ"):
        if phrase in answer:
            return phrase
    if "ระบบเกิดข้อผิดพลาด" in answer:
        return "ระบบเกิดข้อผิดพลาด"
    return ""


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
    # Match service notices at the start, preserving explanatory answers.
    compact = re.sub(r"[\s*_#\u200b\ufeff]+", "", text).lower()
    if re.match(
        r"^(?:ขออภัย(?:ครับ|ค่ะ)?[,.!]?)?(?:ขณะนี้|ตอนนี้)?(?:"
        r"ไม่สามารถเชื่อมต่อบริการaiได้ชั่วคราว|"
        r"ระบบ(?:กำลัง)?(?:ขัดข้อง(?:ชั่วคราว|เล็กน้อย)|"
        r"มีปัญหา(?:การตั้งค่าภายใน|ภายในชั่วคราว|เล็กน้อยจากฝั่งของเรา)|"
        r"มีการตั้งค่าซ้ำกันทำให้ใช้งานไม่ได้)|"
        r"กรุณาลอง(?:ส่งข้อความ)?ใหม่อีกครั้ง(?:ในอีกสักครู่|สักครู่|ในภายหลัง)"
        r"(?:หากยัง(?:ใช้งาน|ใช้)ไม่ได้กรุณา|หรือ)ติดต่อผู้ดูแลระบบ)",
        compact,
    ):
        return answer.strip()[:1000]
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
