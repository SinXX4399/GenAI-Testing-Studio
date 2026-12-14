"""Explicitly opened session debug inspector; no extra network requests."""
import difflib
import streamlit as st

def render_debug_inspector():
    with st.expander("API Debug Inspector", expanded=False):
        if not st.checkbox("Show captured API diagnostics",key="debug_show"):
            st.caption("Enable Generator or Evaluator API Debug before starting a request.")
            return
        kind = st.radio("API stage",["Generator","Evaluator"],horizontal=True,key="debug_stage")
        worker = st.session_state.get("job" if kind=="Generator" else "evaluation_worker")
        if not worker or not hasattr(worker,"debug"):
            st.info("No captured requests.")
            return
        store = worker.debug
        if st.button("Clear captured logs",key="debug_clear"):
            store.clear()
        logs = store.snapshot()
        st.caption("Session only · last 100 attempts per worker · 200,000 characters per field · credential fields redacted; review sensitive content before sharing.")
        if not logs:
            st.info("No captured requests. Enable debug before running a new test.")
            return
        index = st.selectbox("Question / API attempt",range(len(logs)),index=len(logs)-1,format_func=lambda i:f"{i+1}. Question {logs[i]['number']} · Attempt {logs[i]['attempt']}",key="debug_attempt_"+kind)
        record = logs[index]
        st.write("HTTP status:",record.get("status"),"| Seconds:",record.get("seconds","Running"))
        if record.get("error"):
            st.error(record["error"])
        request,response,parsed,compare = st.tabs(["Request","Raw response / SSE","Parsed / metadata","Compare"])
        with request:
            st.code("POST "+record["endpoint"])
            st.code(record["headers"],language="json")
            st.code(record["payload"],language="json")
        with response:
            st.code(record.get("response",""),language="json")
            if record.get("events"):
                st.code(record["events"],language="text")
            if record.get("truncated"):
                st.warning("SSE capture truncated.")
        with parsed:
            st.markdown("**Original AI answer**")
            st.code(record.get("answer",""),language="text")
            st.markdown("**Parsed result**")
            st.code(record.get("parsed",""),language="json")
            st.markdown("**API metadata (separate from extracted references)**")
            st.code(record.get("metadata",""),language="json")
        with compare:
            import json
            try:
                answer = json.loads(record.get("answer",""))
            except (ValueError,TypeError):
                answer = record.get("answer","")
            direct = st.text_area("Paste direct Softnix GenAI answer",key="debug_direct",height=180)
            st.text_area("Captured API answer",value=str(answer),height=180,disabled=True,key="debug_answer_"+kind+str(index))
            if direct and answer:
                st.write("Exact match:",direct==answer)
                st.code("\n".join(difflib.unified_diff(direct.splitlines(),str(answer).splitlines(),fromfile="Direct",tofile="API",lineterm=""))[:200000],language="diff")
