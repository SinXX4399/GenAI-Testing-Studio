"""Live overview dashboard and trend charts."""
import pandas as pd
import streamlit as st
from studio.reports.pdf import dashboard_pdf
from studio.reports.excel import dashboard_excel


@st.fragment(run_every=5)
def live_overview_report(build_report, pure_f1, names, weights, evaluator_engine):
    report, _, _ = build_report()
    scored = report[report["evaluation_score"].notna()]
    a,b,c = st.columns(3)
    a.metric("Evaluated", str(sum(report["evaluation_status"]=="Evaluated"))+" / "+str(len(report)))
    b.metric("Average score", f"{scored['evaluation_score'].mean():.2f}" if len(scored) else "—")
    c.metric("Pass rate", f"{(scored['evaluation_result']=='Pass').mean():.2%}" if len(scored) else "—")
    st.subheader("Overall Evaluation Report")
    verdict_cols = st.columns(3)
    for col, label in zip(verdict_cols, ("Pass","Not pass","Review required")):
        col.metric(label, int((report["evaluation_result"]==label).sum()))
    if len(scored):
        if pure_f1:
            means = scored[["precision","recall","f1_score"]].mean().dropna() * 100
        else:
            means = scored[[n for n in names if weights[n] > 0]].mean().dropna()
        if not means.empty:
            st.bar_chart(means, horizontal=True)
    verdict_counts = report["evaluation_result"].value_counts().reindex(["Pass","Not pass","Review required"], fill_value=0)
    st.bar_chart(verdict_counts)
    if evaluator_engine == "Hybrid NLG":
        cols = st.columns(3)
        for col,n in zip(cols,("precision","recall","f1_score")):
            avg = report[n].dropna()
            col.metric("Average "+n, f"{avg.mean():.2%}" if len(avg) else "—")
        st.dataframe(pd.DataFrame([{n:report[n].sum() for n in ("tp","partial","fp","fn","ref","neutral")}]), hide_index=True)
    if evaluator_engine == "Hybrid NLG":
        import altair as alt
        st.subheader("Precision, Recall & F1 Score Trend")
        metrics = ["precision", "recall", "f1_score"]
        trend = report.loc[report["evaluation_status"] == "Evaluated", ["number", *metrics]].copy()
        for field in metrics:
            trend[field] = pd.to_numeric(trend[field], errors="coerce")
        trend = trend.dropna(subset=metrics)
        trend["_number_sort"] = pd.to_numeric(trend["number"], errors="coerce")
        trend = trend.sort_values("_number_sort", kind="stable", na_position="last")
        controls = st.columns(2)
        with controls[0]:
            scope = st.selectbox("Trend range", ["All evaluated questions", "Latest 100 questions"], key="ev_trend_scope")
        with controls[1]:
            smooth = st.checkbox("Moving average (10 evaluated questions)", value=False, key="ev_trend_smooth")
        if trend.empty:
            st.info("The trend will appear when the first question is evaluated.")
        else:
            trend[metrics] = trend[metrics] * 100
            if smooth:
                trend[metrics] = trend[metrics].rolling(10, min_periods=1).mean()
            if scope == "Latest 100 questions":
                trend = trend.tail(100)
            trend["_position"] = range(len(trend))
            trend["Question"] = trend["number"].astype(str)
            labels = {"precision":"Precision", "recall":"Recall", "f1_score":"F1 Score"}
            colors = {"precision":"#3979C3", "recall":"#169B76", "f1_score":"#8155BC"}
            for field in metrics:
                label = labels[field]
                with st.container(border=True):
                    st.markdown(f"**{label} Trend**")
                    plot = trend[["_position", "Question", field]].rename(columns={field:"Score"})
                    line = alt.Chart(plot).mark_line(color=colors[field], point=len(trend) <= 100).encode(
                        x=alt.X("Question:O", sort=alt.SortField(field="_position", order="ascending"), title="Question No.", axis=alt.Axis(labelOverlap=True)),
                        y=alt.Y("Score:Q", scale=alt.Scale(domain=[0,100]), title="Score (%)"),
                        order=alt.Order("_position:Q"),
                        tooltip=["Question:O", alt.Tooltip("Score:Q", title=label+" (%)", format=".2f")]
                    ).properties(height=260)
                    st.altair_chart(line.interactive(bind_y=False), use_container_width=True, key=f"ev_trend_chart_{field}")
            st.caption(f"{len(trend)} evaluated questions · Updates every 5 seconds · " + ("10-question moving average" if smooth else "Individual scores"))
    else:
        st.caption("Precision / Recall / F1 trend is available for Hybrid NLG and Key Point F1 only.")


def render_overview(build_report, engine, include_reference, threshold, weights, pure_f1, names, evaluator_engine):
    with st.container(border=True):
        st.markdown("**Export Overview Dashboard**")
        st.caption("Exports a fresh snapshot of the evaluation summary and metric trends.")
        def export_overview(format):
            latest, _, _ = build_report()
            scope = st.session_state.get("ev_trend_scope","All evaluated questions")
            smooth = st.session_state.get("ev_trend_smooth",False)
            export = dashboard_pdf if format == "pdf" else dashboard_excel
            return export(latest,engine,include_reference,threshold,scope,smooth,weights)
        pdf_col,xlsx_col = st.columns(2)
        pdf_col.download_button("Export Dashboard PDF",data=lambda: export_overview("pdf"),file_name="evaluation_dashboard.pdf",mime="application/pdf",key="ev_overview_pdf",on_click="ignore")
        xlsx_col.download_button("Export Dashboard Excel",data=lambda: export_overview("xlsx"),file_name="evaluation_dashboard.xlsx",mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",key="ev_overview_xlsx",on_click="ignore")
    live_overview_report(build_report, pure_f1, names, weights, evaluator_engine)
