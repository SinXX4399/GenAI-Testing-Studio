"""Report card navigation and export selection."""
import streamlit as st
from studio.reports.pdf import build_card_pdf
from studio.reports.excel import cards_excel
from studio.ui.report_cards import render_evaluation_card


def render_cards(output, cache, fingerprint, records, build_report, weights, names):
    if st.session_state.get("ev_inspect",0) not in range(len(output)):
        st.session_state["ev_inspect"] = 0
    def move_card(delta):
        st.session_state["ev_inspect"] = max(0,min(len(output)-1,st.session_state.get("ev_inspect",0)+delta))
    prev, position, nxt = st.columns([1,4,1])
    prev.button("Previous", key="ev_prev", on_click=move_card, args=(-1,), disabled=st.session_state.get("ev_inspect",0)==0)
    nxt.button("Next", key="ev_next", on_click=move_card, args=(1,), disabled=st.session_state.get("ev_inspect",0)==len(output)-1)
    selected = position.selectbox("Inspect evaluation", range(len(output)), format_func=lambda i: str(output[i]["number"])+". "+output[i]["question"][:80], key="ev_inspect")
    details = cache.get(fingerprint(records[selected]),{}).get("result",{})
    with st.expander("Export Report Cards (PDF / Excel)",expanded=True):
        pdf_mode = st.selectbox("Export scope",["Current card","All evaluated cards","Selected cards","By result"],key="ev_pdf_mode")
        pdf_indices = [selected]
        if pdf_mode == "All evaluated cards":
            pdf_indices = [i for i,c in enumerate(output) if c.get("evaluation_status") == "Evaluated"]
        elif pdf_mode == "Selected cards":
            pdf_indices = st.multiselect("Select questions",range(len(output)),format_func=lambda i: str(output[i]["number"])+". "+output[i]["question"][:70],key="ev_pdf_selected")
        elif pdf_mode == "By result":
            verdicts = st.multiselect("Results",["Pass","Not pass","Review required","Error"],default=["Pass"],key="ev_pdf_verdicts")
            pdf_indices = [i for i,c in enumerate(output) if c.get("display_result") in verdicts]
        if pdf_mode == "All evaluated cards":
            compact = True
            st.info("Compact PDF: exactly one A4 page per card. Long text is excerpted; export Excel or individual Detailed PDF for full content.")
        else:
            compact = st.radio("PDF layout", ["Detailed", "Compact (1 page per card)"], index=0 if pdf_mode=="Current card" else 1, key="ev_pdf_layout_"+pdf_mode) != "Detailed"
            if compact:
                st.caption("Compact PDF uses excerpts; full content is available in Excel or Detailed PDF.")
        st.caption(f"{len(pdf_indices)} card(s) · A4 PDF / Excel · local processing")
        if pdf_indices:
            def selected_export_cards():
                _, latest, fresh_cache = build_report()
                indices = list(pdf_indices)
                if pdf_mode == "All evaluated cards":
                    indices = [i for i,c in enumerate(latest) if c.get("evaluation_status") == "Evaluated"]
                def order(i):
                    try:
                        return (0, float(latest[i]["number"]))
                    except (TypeError, ValueError):
                        return (1, str(latest[i]["number"]))
                return [(latest[i],fresh_cache.get(fingerprint(records[i]),{}).get("result",{})) for i in sorted(indices,key=order)]
            pdf_col,xlsx_col = st.columns(2)
            pdf_col.download_button("Export PDF",data=lambda: build_card_pdf(selected_export_cards(),weights,compact=compact),file_name="evaluation_report_cards.pdf",mime="application/pdf",key="ev_pdf_export",on_click="ignore")
            xlsx_col.download_button("Export Excel",data=lambda: cards_excel(selected_export_cards(),weights),file_name="evaluation_report_cards.xlsx",mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",key="ev_cards_excel",on_click="ignore")
            st.caption("Compact PDF renders directly in Python when a local Thai font is available. Detailed PDF uses Edge/Chrome or Playwright.")
        else:
            st.info("No matching cards to export.")
    render_evaluation_card(output[selected],weights,names,details)
