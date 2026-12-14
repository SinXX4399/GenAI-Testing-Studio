"""reports / pdf."""

from datetime import datetime, timezone, timedelta
import base64
from pathlib import Path
import pandas as pd
from studio.config import PROJECT_ROOT
from studio.generation.workbook import export
from studio.reports.formatting import card_value, card_text, card_number, reference_urls
from studio.reports.data import dashboard_export_data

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

def print_report_html(html, timeout=180):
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
                proc = subprocess.run([browser, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--disable-background-networking", "--no-pdf-header-footer", "--user-data-dir="+str(root/"profile"), "--print-to-pdf="+str(dest), src.as_uri()], capture_output=True, timeout=timeout, check=False)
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
                page.set_content(html, wait_until="load", timeout=timeout*1000)
                page.evaluate("document.fonts.ready")
                return page.pdf(format="A4", print_background=True, prefer_css_page_size=True)
            finally:
                instance.close()
    except Exception as exc:
        raise RuntimeError("PDF export requires an installed Microsoft Edge or Google Chrome, or Playwright with Chromium. " + " ".join(errors) + " " + type(exc).__name__) from exc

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

def build_card_pdf(cards, weights, compact=False):
    if compact:
        from studio.reports.compact_pdf import build_compact_card_html, verify_page_count
        cards = list(cards)
        if not cards:
            raise ValueError("No cards selected for PDF export.")
        from studio.reports.native_pdf import find_thai_font, render_compact_pdf
        font = find_thai_font()
        if font:
            return render_compact_pdf(cards, weights, font)
        data = print_report_html(build_compact_card_html(cards, weights), timeout=max(180, len(cards)*2))
        return verify_page_count(data, len(cards))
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
    logo = PROJECT_ROOT / "softnix-logo.png"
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
