"""reports / excel."""

import io
import pandas as pd
from openpyxl.styles import PatternFill, Font, Alignment
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from studio.reports.data import dashboard_export_data

def report_excel_bytes(sheets, trend_charts=False):
    from openpyxl.chart import LineChart, BarChart, Reference
    from openpyxl.chart.label import DataLabelList
    buf=io.BytesIO()
    with pd.ExcelWriter(buf,engine="openpyxl") as writer:
        for title,frame in sheets.items():
            frame.to_excel(writer,sheet_name=title,index=False)
            ws=writer.sheets[title]
            ws.freeze_panes="A2"
            ws.auto_filter.ref=ws.dimensions
            for cell in ws[1]:
                cell.fill=PatternFill("solid",fgColor="66518F")
                cell.font=Font(color="FFFFFF",bold=True)
                cell.alignment=Alignment(wrap_text=True,vertical="center")
            for col in ws.columns:
                letter=col[0].column_letter
                width=max(14,min(55,max((len(str(c.value or "")) for c in col),default=0)+2))
                ws.column_dimensions[letter].width=width
                for cell in col[1:]:
                    if isinstance(cell.value,str):
                        cell.value=ILLEGAL_CHARACTERS_RE.sub("",cell.value)[:32767]
                        cell.data_type="s"
                        cell.alignment=Alignment(wrap_text=True,vertical="top")
                    elif isinstance(cell.value,float):
                        cell.number_format="0.00"
        if trend_charts and "Trends" in writer.sheets:
            ws=writer.sheets["Trends"]
            if ws.max_row>1:
                for i,label,color in ((2,"Precision","3979C3"),(3,"Recall","169B76"),(4,"F1 Score","8155BC")):
                    ch=LineChart()
                    ch.title=label+" Trend"
                    ch.y_axis.title="Score (%)"
                    ch.y_axis.scaling.min=0
                    ch.y_axis.scaling.max=100
                    ch.x_axis.title="Question No."
                    ch.add_data(Reference(ws,min_col=i,min_row=1,max_row=ws.max_row),titles_from_data=True)
                    ch.set_categories(Reference(ws,min_col=1,min_row=2,max_row=ws.max_row))
                    ch.series[0].graphicalProperties.line.solidFill=color
                    ch.legend=None
                    ch.width=22
                    ch.height=8
                    ws.add_chart(ch,"F"+str(2+(i-2)*17))
    return buf.getvalue()

def dashboard_excel(report, engine, include_reference, threshold, scope, smooth, weights):
    summary,trend=dashboard_export_data(report,scope,smooth)
    config={"Engine":engine,"Include reference":include_reference,"Passing score":threshold,"Trend range":scope,"Moving average":smooth,**weights}
    return report_excel_bytes({"Dashboard":pd.DataFrame(list(summary.items()),columns=["Metric","Value"]),
        "Trends":trend.rename(columns={"number":"Question No.","precision":"Precision (%)","recall":"Recall (%)","f1_score":"F1 Score (%)"}),
        "Configuration":pd.DataFrame(list(config.items()),columns=["Setting","Value"]),
        "Evaluation Results":report},trend_charts=True)

def cards_excel(cards, weights):
    rows=[card for card,_ in cards]
    sheets={"Report Cards":pd.DataFrame(rows),"Weights":pd.DataFrame(list(weights.items()),columns=["Criterion","Weight (%)"])}
    for field,title in (("ground_truth_key_points","Ground Truth Key Points"),("ai_key_points","AI Key Points"),("point_by_point_analysis","Point-by-Point Analysis")):
        items=[]
        for card,details in cards:
            for point in (details.get("evaluation_process") or {}).get(field,[]):
                items.append(dict(number=card.get("number"),**point))
        sheets[title]=pd.DataFrame(items) if items else pd.DataFrame(columns=["number","id","text"])
    return report_excel_bytes(sheets)
