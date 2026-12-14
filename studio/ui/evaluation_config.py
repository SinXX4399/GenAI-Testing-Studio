"""Streamlit evaluator settings widgets."""
import streamlit as st
from studio.ui.controls import retry_config, model_picker
from studio.evaluation.models import EvaluationSettings


def render_configuration(existing_worker) -> EvaluationSettings:
    engine = st.radio("Evaluation engine", ["Hybrid NLG", "Weighted only", "Key Point F1"], key="ev_engine", help="Key Point F1 uses Precision, Recall and F1 only.")
    pure_f1 = engine == "Key Point F1"
    evaluator_engine = "Hybrid NLG" if pure_f1 else engine
    names = ["correctness", "completeness", "reference_accuracy", "relevance", "consistency"]
    profiles = {"Default":[40,25,20,10,5], "Legal":[45,20,30,3,2], "RAG":[35,25,25,10,5], "Customer Service":[30,25,5,30,10]}
    with st.container(border=True):
        st.markdown("**Scoring configuration**")
        if pure_f1:
            profile = "Key Point F1"
            include_reference = False
            weights = {n: 0 for n in names}
            valid = True
            st.markdown("**Final Score = F1 Score × 100**")
            st.caption("Precision · Recall · F1 Score | Partial credit: 0.5 | No weighted criteria or reference score")
            st.info("REFERENCE EVALUATION — DISABLED. Only substantive answer content is evaluated. References remain visible for inspection.")
        else:
            profile = st.selectbox("Evaluation profile", list(profiles), key="ev_profile")
                with st.container(border=True):
                st.markdown('<div class="reference-scoring-banner">REFERENCE EVALUATION</div><div class="reference-scoring-detail">Choose whether reference evidence is evaluated at all.</div>', unsafe_allow_html=True)
                include_reference = st.toggle("Include Reference in Evaluation", value=True, key="ev_include_reference", help="When disabled, references are excluded from evaluator inputs and must not affect scores or review flags.")
                if include_reference:
                    st.markdown('<div style="background:#ded1f5;color:#40305d;border-radius:8px;padding:10px 14px;font-weight:700;">● ENABLED — Answer + Reference scoring</div>', unsafe_allow_html=True)
                else:
                    st.markdown('<div style="background:#fff;color:#40305d;border:1px solid #a18acb;border-radius:8px;padding:10px 14px;font-weight:700;">○ DISABLED — Answer only · Reference weight 0%</div>', unsafe_allow_html=True)
            weight_columns = st.columns(5)
            raw_weights = {n: weight_columns[i].number_input(n.replace("_"," ").title(), 0, 100, profiles[profile][i], key="ev_weight_"+profile+n, disabled=(n == "reference_accuracy" and not include_reference)) for i,n in enumerate(names)}
            weights = dict(raw_weights)
            if not include_reference:
                weights["reference_accuracy"] = 0
                total = sum(weights.values())
                valid = total > 0
                if valid:
                    # Normalize to 100 while preserving the relative answer weights.
                    weights = {n: round(w * 100 / total, 8) for n,w in weights.items()}
                st.caption("Reference evaluation disabled. Answer weights are automatically normalized to 100%.")
                st.caption("Effective weights: " + " · ".join(f"{n.replace('_',' ').title()}: {w:.2f}%" for n,w in weights.items()))
                if not valid:
                    st.error("At least one answer criterion must have a positive weight.")
            else:
                valid = sum(weights.values()) == 100
                st.caption("Total weight: " + str(sum(weights.values())) + "%")
                if not valid:
                    st.error("Total weight must equal 100%.")
        threshold = st.slider("Passing score", 0, 100, 80, key="ev_threshold")
        critical = st.checkbox("Critical mismatch override", True, key="ev_critical")
    connection_col, execution_col = st.columns(2)
    with connection_col:
        with st.container(border=True):
            st.markdown("**Evaluator connection**")
            api_type = st.radio("Evaluator API type", ["Softnix Default API","OpenAI Compatible API"],key="ev_api_type")
            is_openai = api_type == "OpenAI Compatible API"
            if not is_openai:
                st.caption("Structured Inputs Mode · 7 evaluator fields sent directly through inputs.")
            if not is_openai and st.session_state.get("ev_url","").rstrip("/").endswith("/chat-messages"):
                st.session_state["ev_url"] = st.session_state["ev_url"].rstrip("/")[:-len("/chat-messages")] + "/completion-messages"
            endpoint = st.text_input("Evaluator base URL / endpoint" if is_openai else "Evaluator endpoint", "https://genai.softnix.ai/external/openai" if is_openai else "https://genai.softnix.ai/external/api/completion-messages", key="ev_url_openai" if is_openai else "ev_url")
            key = st.text_input("Evaluator API key", type="password", key="ev_key_openai" if is_openai else "ev_key")
            model = model_picker(endpoint,key,"ev_openai") if is_openai else ""
            system_prompt = ""
            if is_openai:
                st.caption("Plain Text Mode · Use a remote evaluator service with its own system prompt and no required structured inputs.")
                if not model:
                    st.caption("Enter a Model ID to enable evaluation.")
            timeout = st.number_input("Evaluator timeout (seconds)", 5, 600, 300, key="ev_timeout")
            if is_openai:
                response_mode = st.radio("Evaluator response mode", ["blocking", "streaming"], format_func=lambda v: "Blocking (recommended)" if v == "blocking" else "Streaming", key="ev_response_mode_v225")
            else:
                response_mode = "streaming"
                st.caption("Evaluator response mode: Streaming (Playground-compatible)")
            st.caption("Streaming requires incremental server responses; gateway timeouts can still occur before the first event.")
    with execution_col:
        with st.container(border=True):
            st.subheader("Evaluator retry settings")
            ev_policy = retry_config("ev_retry_policy",bool(existing_worker and existing_worker.thread and existing_worker.thread.is_alive()))
            mode = st.radio("Evaluation mode", ["Manual", "Automatic after batch", "Automatic per answer"], key="ev_mode")
    return EvaluationSettings(engine=engine, pure_f1=pure_f1, evaluator_engine=evaluator_engine, names=names, profile=profile, include_reference=include_reference, weights=weights, valid=valid, threshold=threshold, critical=critical, api_type=api_type, is_openai=is_openai, endpoint=endpoint, key=key, model=model, system_prompt=system_prompt, timeout=timeout, response_mode=response_mode, ev_policy=ev_policy, mode=mode)
