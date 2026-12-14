"""reports / data."""

import pandas as pd

def dashboard_export_data(report, scope="All evaluated questions", smooth=False):
    metrics = ("precision","recall","f1_score")
    evaluated = report[report["evaluation_status"]=="Evaluated"].copy()
    scores = pd.to_numeric(evaluated["evaluation_score"], errors="coerce").dropna()
    summary = {"Total questions":len(report), "Evaluated":len(evaluated), "Average score (%)":float(scores.mean()) if len(scores) else None,
               "Pass rate (%)":float((evaluated.loc[scores.index,"evaluation_result"]=="Pass").mean()*100) if len(scores) else None}
    for label in ("Pass","Not pass","Review required"):
        summary[label] = int((evaluated["evaluation_result"]==label).sum())
    summary["Evaluation errors"] = int((report["evaluation_status"]=="Evaluation Error").sum())
    summary["Pending"] = int((report["evaluation_status"]=="Pending").sum())
    for field in metrics:
        values = pd.to_numeric(evaluated[field],errors="coerce").dropna()
        summary["Average "+field+" (%)"] = float(values.mean()*100) if len(values) else None
    trend = evaluated[["number",*metrics]].copy()
    for field in metrics:
        trend[field] = pd.to_numeric(trend[field],errors="coerce")*100
    trend = trend.dropna(subset=list(metrics))
    trend["_sort"] = pd.to_numeric(trend["number"],errors="coerce")
    trend = trend.sort_values("_sort",kind="stable",na_position="last").drop(columns="_sort")
    if smooth:
        trend[list(metrics)] = trend[list(metrics)].rolling(10,min_periods=1).mean()
    if scope == "Latest 100 questions":
        trend = trend.tail(100)
    return summary, trend
