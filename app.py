"""Streamlit entry point. Run: python -m streamlit run app.py."""
import streamlit as st


def main():
    st.set_page_config(page_title="GenAI Testing Studio", page_icon="🧪", layout="wide")
    from studio.core.logging import configure_logging
    configure_logging()
    from studio.ui.generation import render_generation_controls, dashboard, testing_export
    from studio.ui.evaluation import evaluation_workspace
    from studio.ui.live_status import live_status

    render_generation_controls()
    st.button("Refresh reports", key="refresh_reports", help="Refresh tables, configuration, charts and Excel exports without restarting jobs.")
    dashboard()
    testing_export()
    with st.expander("AI Evaluation Studio", expanded=False):
        auto_tick = evaluation_workspace()
    from studio.ui.debug_inspector import render_debug_inspector
    render_debug_inspector()
    live_status(auto_tick)


if __name__ == "__main__":
    main()
