"""Direct compact PDF renderer: fixed A4 geometry and local Unicode fonts."""
import os
from pathlib import Path
from math import isfinite
from studio.reports.formatting import card_text, card_number
from studio.reports.compact_pdf import verify_page_count


def find_thai_font():
    root = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    candidates = [
        os.environ.get("GENAI_PDF_FONT"),
        Path(os.environ.get("LOCALAPPDATA", ".")) / "Microsoft/Windows/Fonts/NotoSansThai-Regular.ttf",
        root / "NotoSansThai-Regular.ttf",
        root / "leelawad.ttf", root / "tahoma.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansThai-Regular.ttf",
        "/usr/share/fonts/truetype/tlwg/Loma.ttf",
        "/Library/Fonts/Arial Unicode.ttf",
    ]
    return next((str(p) for p in candidates if p and Path(p).is_file()), None)


def render_compact_pdf(cards, weights, font_path):
    from fpdf import FPDF
    from fpdf.enums import MethodReturnValue, WrapMode
    pdf = FPDF(format="A4", unit="mm")
    pdf.set_auto_page_break(False)
    pdf.set_margins(10,10,10)
    pdf.add_font("Report", fname=font_path)
    pdf.set_text_shaping(True)
    # Prefer matching bold face when installed, without requiring a new font.
    regular = Path(font_path)
    bold_name = {"notosansthai-regular.ttf":"NotoSansThai-Bold.ttf", "leelawad.ttf":"leelawdb.ttf", "tahoma.ttf":"tahomabd.ttf"}.get(regular.name.lower())
    bold_path = regular.with_name(bold_name) if bold_name else None
    has_bold = bool(bold_path and bold_path.is_file())
    if has_bold:
        pdf.add_font("Report", style="B", fname=str(bold_path))
    pdf.set_font("Report", size=10)
    purple = "#6945A6"
    labels = ("TP","PARTIAL","FP","FN","REF","NEUTRAL")
    colors = ("#45AA80","#E8BB53","#DF6B79","#EB975C","#779BD8","#A5A5B4")

    def rgb(h):
        return tuple(int(h[i:i+2],16) for i in (1,3,5))

    def ink(color):
        pdf.set_text_color(*rgb(color))

    def line(x,y,w,value,size=10,color="#302841",bold=False):
        pdf.set_font("Report",style="B" if bold and has_bold else "",size=size)
        ink(color)
        pdf.set_xy(x,y)
        pdf.cell(w,5,str(value))

    def box(x,y,w,h,fill=None):
        pdf.set_draw_color(*rgb("#DED5EC"))
        if fill:
            pdf.set_fill_color(*rgb(fill))
        pdf.rect(x,y,w,h,style="DF" if fill else "D",round_corners=True,corner_radius=2)

    def pct(value,scale=1):
        n=card_number(value)
        return f"{n*scale:.2f}%" if n is not None else "N/A"

    def block(x,y,w,h,title,value):
        box(x,y,w,h)
        line(x+2,y+1,w-4,title,10,purple,bold=True)
        raw=" ".join(card_text(value).split())
        # Bound shaping work on very large answers; always mark omitted text.
        clipped=len(raw)>1800
        raw=raw[:1800]
        pdf.set_font("Report",size=9)
        pdf.set_xy(x+2,y+7)
        lines=pdf.multi_cell(w-4,4,raw,dry_run=True,output=MethodReturnValue.LINES,wrapmode=WrapMode.CHAR)
        max_lines=max(1,int((h-8)/4))
        if len(lines)>max_lines or clipped:
            lines=lines[:max_lines]
            if lines:
                last=lines[-1]
                while last and pdf.get_string_width(last+"...")>w-6:
                    last=last[:-1]
                lines[-1]=last+"..."
        for i,value in enumerate(lines):
            line(x+2,y+6+i*4,w-4,value,9)

    for index,(card,_) in enumerate(cards,1):
        pdf.add_page()
        line(10,10,190,"Softnix | GenAI Testing Studio - Compact Report Card",11,purple)
        line(10,18,190,"Question No. "+card_text(card.get("number"))[:50],17,"#282039",bold=True)
        status=card_text(card.get("display_result") or card.get("evaluation_result"))
        line(10,26,190,status[:65],11,{"Pass":"#16803C","Not pass":"#B91C1C","Review required":"#B45309","Error":"#B91C1C"}.get(status,purple))
        for i,(title,key,scale) in enumerate((("Overall Score","evaluation_score",1),("Precision","precision",100),("Recall","recall",100),("F1 Score","f1_score",100))):
            x=10+i*48
            box(x,34,46,17,"#F1EDF8")
            line(x+2,35,42,title,9,purple)
            line(x+2,42,42,pct(card.get(key),scale),15,purple,bold=True)
        box(10,54,190,30)
        counts=[card_number(card.get(k.lower())) for k in labels]
        valid=all(n is not None and isfinite(n) and n>=0 for n in counts)
        total=sum(counts) if valid else 0
        pdf.set_fill_color(*rgb("#EEE9F8"))
        pdf.ellipse(14,57,24,24,style="F")
        if total>0:
            angle=0
            for n,color in zip(counts,colors):
                if n:
                    pdf.set_fill_color(*rgb(color))
                    if n==total:
                        pdf.ellipse(14,57,24,24,style="F")
                    else:
                        pdf.solid_arc(14,57,24,angle,angle+n/total*360,style="F")
                    angle+=n/total*360
        pdf.set_fill_color(255,255,255)
        pdf.ellipse(20,63,12,12,style="F")
        pdf.set_font("Report",size=10)
        ink(purple)
        pdf.set_xy(20,66.5)
        pdf.cell(12,5,str(int(total)) if valid else "N/A",align="C")
        line(43,56,150,"Key Point Distribution",11,purple,bold=True)
        for i,(label,color,n) in enumerate(zip(labels,colors,counts)):
            x=43+(i%3)*50
            y=64+(i//3)*8
            pdf.set_fill_color(*rgb(color))
            pdf.rect(x,y+1,3,3,style="F")
            line(x+5,y,44,label+": "+(str(int(n)) if n is not None and n>=0 else "N/A"),9)
        quality=[k.replace("_"," ").title()+": "+pct(card.get(k)) for k,w in weights.items() if w>0]
        if quality:
            line(10,86,190," | ".join(quality[:3]),8,purple)
            if len(quality)>3:
                line(10,91,190," | ".join(quality[3:]),8,purple)
        block(10,98,190,23,"Question",card.get("question"))
        block(10,124,94,43,"Expected Answer",card.get("expected_answer"))
        block(106,124,94,43,"Generated Answer",card.get("generated_answer"))
        block(10,170,190,27,"Evaluation Reason",card.get("evaluation_reason") or card.get("summary") or card.get("error_detail"))
        block(10,200,94,29,"Missing Points",card.get("missing_points"))
        block(106,200,94,29,"Incorrect / Unverified Points",card.get("incorrect_points"))
        block(10,232,94,23,"Expected Reference",card.get("expected_reference"))
        block(106,232,94,23,"Generated Reference",card.get("generated_reference"))
        line(10,258,190,"Reference: "+("Disabled" if card.get("include_reference") is False else "Enabled")+" | Critical mismatch: "+card_text(card.get("critical_mismatch"))+" | Human review: "+card_text(card.get("review_required")),9)
        line(10,273,190,"Compact excerpts; full details in Excel / Detailed PDF.",8,purple)
        line(10,279,190,f"Card {index} / {len(cards)}",9,purple)
    return verify_page_count(bytes(pdf.output()),len(cards))
