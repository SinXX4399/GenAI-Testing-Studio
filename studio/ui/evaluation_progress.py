"""ui / evaluation_progress."""

import time
import streamlit as st

@st.fragment(run_every=1)
def evaluation_live_dashboard(worker, tokens, imported):
    now = time.monotonic()
    with worker.lock:
        entries = [dict(status="Evaluation Error" if imported[t][1] else "Evaluated") if t in imported else dict(worker.cache.get(t,{})) for t in tokens]
        current = worker.current
        started = worker.started
        elapsed = worker.elapsed + (now-worker.run_started if worker.run_started is not None else 0)
        phase = worker.response_phase or ""
        mode = worker.response_mode
        chars = worker.received_chars
        first = worker.first_response_seconds
        paused = worker.paused
        stopped = worker.critical_stop
        streak = list(worker.error_streak)
        checkpoint_error = worker.checkpoint_error
        busy = bool(worker.thread and worker.thread.is_alive())
    total = len(entries)
    evaluated = sum(e.get("status") == "Evaluated" for e in entries)
    errors = sum(e.get("status") == "Evaluation Error" for e in entries)
    running = sum(e.get("status") == "Running" for e in entries) if busy else 0
    finished = [e for e in entries if e.get("status") in ("Evaluated","Evaluation Error") and e.get("seconds") is not None]
    current_entry = next((e for e in entries if e.get("status") == "Running"),{}) if busy else {}
    retry_at = current_entry.get("retry_at")
    retry_phase = current_entry.get("retry_phase","")
    status = "Idle — start or resume evaluation."
    retry_status = "No retry pending."
    if busy:
        status = f"Evaluating question No. {current} | {mode}" if current is not None else "Preparing next question"
        if retry_at is not None and retry_phase == "Waiting for Retry":
            remaining = max(0,int(retry_at-now+0.999))
            attempt = current_entry.get("retry_count",0)+1
            retry_status = f"Waiting for Retry {attempt} — {remaining}s" if remaining else "Retry due — preparing request"
            retry_status += " | " + current_entry.get("error_type","") + ": " + current_entry.get("error","")
        elif retry_phase.startswith("Retrying"):
            retry_status = retry_phase + " — Sending API request"
        else:
            retry_status = phase or "Waiting for response"
    elif stopped:
        status = "STOPPED — " + (streak[-1][2] if streak else "Critical error")
    elif paused:
        status = "Evaluation paused. Resume to continue."
    elif total and evaluated+errors == total:
        status = "Evaluation finished."
    st.subheader("Live Evaluation Dashboard")
    for col,label,value in zip(st.columns(5),("Eligible","Evaluated","Pending","Running","Errors"),(total,evaluated,max(0,total-evaluated-errors-running),running,errors)):
        col.metric(label,value)
    st.progress(min(1.0,(evaluated+errors)/total) if total else 0.0)
    t1,t2,t3 = st.columns(3)
    t1.metric("Total elapsed",f"{int(elapsed)//3600:02d}:{int(elapsed)//60%60:02d}:{int(elapsed)%60:02d}")
    t2.metric("Average / request",f"{sum(e['seconds'] for e in finished)/len(finished):.2f} s" if finished else "—")
    t3.metric("Current request",f"{max(0,now-started):.0f} s" if busy and started is not None else "—")
    st.info(status)
    m1,m2 = st.columns(2)
    m1.metric("Received answer characters",chars if busy else 0)
    m2.metric("First response",f"{first:.2f} s" if busy and first is not None else "—")
    st.text(retry_status)
    st.caption("Local checkpoint: "+str(worker.path))
    st.caption(("Checkpoint error: "+checkpoint_error) if checkpoint_error else "Live status updates every second.")
