"""Live evaluation result table, filtering and pagination."""
import pandas as pd
import streamlit as st


@st.fragment(run_every=10)
def live_results_table(build_report):
    report, _, _ = build_report()
    st.subheader("Testing Results · Live")
    search = st.text_input("Search question / number", key="ev_search")
    status_filter = st.selectbox("Filter status", ["All","Pass","Not pass","Review required","Evaluation Error","Pending","Running","Skipped"], key="ev_filter")
    # Sort numerically (1, 2, 10), not lexicographically (1, 10, 2).
    visible = report.assign(
        _number_sort=pd.to_numeric(report["number"], errors="coerce")
    ).sort_values("_number_sort", kind="stable", na_position="last").drop(columns="_number_sort")
    if search.strip():
        mask = report["question"].astype(str).str.contains(search.strip(),case=False,regex=False) | report["number"].astype(str).str.contains(search.strip(),case=False,regex=False)
        visible = visible[mask]
    if status_filter != "All":
        visible = visible[(visible["evaluation_result"] == status_filter) | (visible["evaluation_status"] == status_filter)]
    matched_count = len(visible)
    page_controls, page_nav = st.columns([1, 2])
    with page_controls:
        page_size = st.selectbox("Rows per page", ["All", 50, 100, 200], key="ev_results_page_size")
    if page_size == "All":
        st.caption(f"Showing all {matched_count} matching questions / {len(report)} total. Sorted by No. (ascending).")
    else:
        page_count = max(1, (matched_count + page_size - 1) // page_size)
        if st.session_state.get("ev_results_page", 1) > page_count:
            st.session_state["ev_results_page"] = page_count
        with page_nav:
            page = st.number_input("Page", min_value=1, max_value=page_count, value=1, step=1, key="ev_results_page")
        start = (int(page) - 1) * page_size
        visible = visible.iloc[start:start+page_size]
        st.caption(f"Showing rows {start+1 if matched_count else 0}–{min(start+page_size, matched_count)} of {matched_count} matching questions / {len(report)} total · Page {page}/{page_count} · Sorted by No. (ascending).")
    st.caption("Updates every 10 seconds. Export includes all questions.")
    first = ["display_result","number","error_type","error_detail","retry_count","evaluation_score","precision","recall","f1_score","question","expected_answer","generated_answer"]
    ordered = first + [c for c in visible.columns if c not in first]
    colors = {"Pass":"#16803c","Not pass":"#dc2626","Error":"#dc2626","Review required":"#d97706","Running":"#2563eb","Pending":"#64748b","Skipped":"#64748b"}
    styled = visible[ordered].style.map(lambda v: "color: "+colors.get(v,"#d97706" if str(v).startswith(("Retrying","Waiting for Retry","Finalizing Error")) else "#64748b")+"; font-weight: bold", subset=["display_result"]).map(lambda v: "color: #dc2626" if v else "", subset=["error_type","error_detail"])
    st.dataframe(styled, hide_index=True, use_container_width=True, height=650, key="ev_results_sorted_v241", column_config={"display_result":st.column_config.TextColumn("Evaluation Result", pinned=True),"number":st.column_config.TextColumn("No.", pinned=True),"error_type":"Error Type","error_detail":"Error Detail"})
