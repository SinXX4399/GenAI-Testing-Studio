"""generation / workbook."""

import io
import re
import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import PatternFill, Font, Alignment
from openpyxl.utils import get_column_letter
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from studio.core.answers import answer_error_reason, response_failure, review_reason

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
    error_reason = answer_error_reason(answer)
    failure = response_failure(answer) if answer.strip() and (status == "success" or status not in known) else ""
    if not answer.strip():
        resolved = "Pending"
    elif error_reason:
        resolved = "Error"
        values["reason"] = error_reason
    elif failure:
        resolved = "Fail"
        values["reason"] = values["reason"] or failure
    elif status in known:
        resolved = known[status]
    else:
        resolved = "Review" if review_reason(answer) else "Success"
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
