"""One-page A4 report card summaries for bulk PDF exports."""
from html import escape
from studio.reports.formatting import card_text, card_number


def build_compact_card_html(cards, weights):
    """Bound each card to one printable page; full text remains in Excel."""
    def text(value):
        return escape(card_text(value), quote=True)

    def excerpt(value, limit):
        raw = " ".join(card_text(value).split())
        return escape(raw[:limit] + (" … [excerpt]" if len(raw) > limit else ""), quote=True)

    def pct(value, scale=1):
        number = card_number(value)
        return f"{number*scale:.2f}%" if number is not None else "N/A"

    def block(title, value, limit, css=""):
        return f'<section class="{css}"><h3>{title}</h3><div class="excerpt">{excerpt(value, limit)}</div></section>'

    html = ["""<!doctype html><html lang="th"><head><meta charset="utf-8"><style>
    @page { size:A4; margin:10mm; }
    * { box-sizing:border-box; }
    body { margin:0; font-family:'Noto Sans Thai','Leelawadee UI',Tahoma,Arial,sans-serif; color:#302841; font-size:10pt; line-height:1.35; }
    .page { height:273mm; width:100%; overflow:hidden; position:relative; break-inside:avoid; }
    .page+.page { break-before:page; }
    .brand { color:#66518f; font-weight:bold; border-bottom:1px solid #ded5ec; padding-bottom:2mm; }
    h1 { font-size:17pt; margin:2mm 0; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
    h3 { font-size:10pt; margin:0 0 1mm; color:#66518f; }
    .status { font-weight:bold; margin:1mm 0 2mm; }
    .metrics { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:2mm; margin-bottom:2mm; }
    .metric { background:#f1edf8; padding:2mm; border-radius:2mm; font-size:9pt; }
    .metric b { display:block; font-size:16pt; color:#66518f; }
    .counts { font-size:9pt; padding:2mm; border:1px solid #ded5ec; margin-bottom:2mm; overflow:hidden; white-space:nowrap; }
    .pair { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:2mm; }
    section { border:1px solid #ded5ec; border-radius:2mm; padding:2mm; margin-bottom:2mm; min-width:0; overflow:hidden; }
    .excerpt { overflow:hidden; overflow-wrap:anywhere; word-break:break-word; display:-webkit-box; -webkit-box-orient:vertical; -webkit-line-clamp:4; }
    .question .excerpt { -webkit-line-clamp:3; }
    .answer .excerpt { -webkit-line-clamp:12; }
    .reason .excerpt { -webkit-line-clamp:5; }
    .reference .excerpt { -webkit-line-clamp:3; }
    .flag { font-size:9pt; overflow:hidden; white-space:nowrap; }
    footer { position:absolute; bottom:0; left:0; right:0; border-top:1px solid #ded5ec; padding-top:1mm; font-size:8pt; color:#746b82; }
    </style></head><body>"""]
    total = len(cards)
    for page, (card, details) in enumerate(cards, 1):
        status = card_text(card.get("display_result") or card.get("evaluation_result"))
        color = {"Pass":"#16803c","Not pass":"#b91c1c","Review required":"#b45309","Error":"#b91c1c"}.get(status,"#66518f")
        html.append(f'<article class="page"><div class="brand">Softnix · GenAI Testing Studio | Compact Report Card</div><h1>Question No. {text(card.get("number"))}</h1><div class="status" style="color:{color}">{escape(status)}</div>')
        html.append('<div class="metrics">'+"".join(f'<div class="metric">{label}<b>{pct(card.get(key),scale)}</b></div>' for label,key,scale in (("Overall Score","evaluation_score",1),("Precision","precision",100),("Recall","recall",100),("F1 Score","f1_score",100)))+'</div>')
        counts = []
        for key in ("tp","partial","fp","fn","ref","neutral"):
            n = card_number(card.get(key))
            counts.append(key.upper()+": "+(str(int(n)) if n is not None else "N/A"))
        html.append('<div class="counts">'+" &nbsp; | &nbsp; ".join(counts)+'</div>')
        quality = [escape(k.replace("_"," ").title())+": "+pct(card.get(k)) for k,w in weights.items() if w>0]
        if quality:
            html.append('<div class="counts">'+" &nbsp; | &nbsp; ".join(quality)+'</div>')
        html.append(block("Question",card.get("question"),450,"question"))
        html.append('<div class="pair">'+block("Expected Answer",card.get("expected_answer"),1100,"answer")+block("Generated Answer",card.get("generated_answer"),1100,"answer")+'</div>')
        reason = card.get("evaluation_reason") or card.get("summary") or card.get("error_detail")
        html.append(block("Evaluation Reason",reason,650,"reason"))
        html.append('<div class="pair">'+block("Missing Points",card.get("missing_points"),400)+block("Incorrect / Unverified Points",card.get("incorrect_points"),400)+'</div>')
        html.append('<div class="pair">'+block("Expected Reference",card.get("expected_reference"),300,"reference")+block("Generated Reference",card.get("generated_reference"),300,"reference")+'</div>')
        html.append('<div class="flag">Reference evaluation: '+("Disabled" if card.get("include_reference") is False else "Enabled")+' | Critical mismatch: '+text(card.get("critical_mismatch"))+' | Human review: '+text(card.get("review_required"))+'</div>')
        html.append(f'<footer>Compact excerpts may omit text. Full answers and key-point details: Excel / Detailed PDF. &nbsp; | &nbsp; Card {page} / {total}</footer></article>')
    html.append("</body></html>")
    return "".join(html)


def verify_page_count(pdf_bytes, expected):
    """Reject a malformed bulk export rather than silently returning extra pages."""
    from io import BytesIO
    from pypdf import PdfReader
    actual = len(PdfReader(BytesIO(pdf_bytes)).pages)
    if actual != expected:
        raise ValueError(f"Compact PDF page count mismatch: expected {expected}, got {actual}.")
    return pdf_bytes
