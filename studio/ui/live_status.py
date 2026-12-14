"""ui / live_status."""

import time
import streamlit as st

@st.fragment(run_every=2)
def live_status(auto_tick=None):
    # Fixed component tree: no full app rerun, tables, charts or Excel generation.
    if auto_tick is not None:
        auto_tick()
    j = st.session_state.get("job")
    w = st.session_state.get("evaluation_worker")
    test_status = "Idle"
    test_detail = ""
    test_time = 0.0
    test_progress = 0.0
    if j is not None:
        with j.lock:
            rows = list(j.rows)
            done = sum(r["status"] in ("Success","Review","Fail","Error") for r in rows)
            test_progress = done / len(rows) if rows else 0.0
            test_status = f"{done}/{len(rows)} complete"
            test_detail = j.failure or j.request_phase or ""
            test_time = time.monotonic()-j.request_started if j.request_started is not None else 0.0
    eval_status = "Idle"
    eval_detail = ""
    eval_time = 0.0
    if w is not None:
        with w.lock:
            done = sum(e.get("status") == "Evaluated" for e in w.cache.values())
            failed = sum(e.get("status") == "Evaluation Error" for e in w.cache.values())
            eval_status = f"{done} evaluated · {failed} errors"
            eval_detail = (f"Question {w.current} · " if w.current is not None else "") + (w.response_phase or "")
            if w.critical_stop and w.error_streak:
                eval_detail = "STOPPED: " + w.error_streak[-1][2]
            eval_time = time.monotonic()-w.started if w.started is not None else 0.0
    st.subheader("Live status · refreshes every 2 seconds")
    left,right = st.columns(2)
    with left:
        st.metric("Testing",test_status)
        st.progress(test_progress)
        st.text(f"Current request: {test_time:.0f}s")
        st.text(test_detail[:1000])
    with right:
        st.metric("Evaluation",eval_status)
        st.text(f"Current request: {eval_time:.0f}s")
        st.text(eval_detail[:1000])
        if st.button("Stop live evaluation",key="ev_live_stop",disabled=not bool(w and w.thread and w.thread.is_alive())):
            w.paused = True
            w.stop.set()
