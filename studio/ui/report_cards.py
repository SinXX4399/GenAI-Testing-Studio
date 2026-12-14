"""ui / report_cards."""

import json
import pandas as pd
import streamlit as st
from studio.reports.formatting import card_value, card_text, card_number, reference_urls

def render_reference_comparison(card):
    st.subheader("Reference Comparison")
    score = card_number(card.get("reference_accuracy"))
    st.metric("Reference Accuracy (AI)",f"{score:.2f}%" if score is not None else "N/A")
    if card.get("include_reference") is False:
        st.caption("Reference excluded from final score. URL comparison below is informational only.")
    left,right = st.columns(2)
    for col,label,field in ((left,"Expected Reference","expected_reference"),(right,"Generated Reference","generated_reference")):
        with col:
            with st.container(border=True):
                st.markdown("**"+label+"**")
                st.text(card_text(card.get(field)))
    expected = reference_urls(card.get("expected_reference"))
    generated = reference_urls(card.get("generated_reference"))
    if not expected and not generated:
        st.caption("URL comparison: N/A — no HTTP(S) URLs found in reference fields.")
        return
    st.markdown("**Reference URL Comparison**")
    if not expected:
        st.caption("N/A — no expected URL is available. Generated URLs are shown without judging their accuracy.")
        st.dataframe(pd.DataFrame([{"Generated URL":u} for u in generated.values()]),hide_index=True,use_container_width=True)
        return
    matched = sorted(expected.keys() & generated.keys())
    missing = sorted(expected.keys() - generated.keys())
    extra = sorted(generated.keys() - expected.keys())
    precision = len(matched)/len(generated) if generated else 0.0
    recall = len(matched)/len(expected)
    f1 = 2*precision*recall/(precision+recall) if precision+recall else 0.0
    for col,label,value in zip(st.columns(3),("Matched URLs","Missing URLs","Extra URLs"),(len(matched),len(missing),len(extra))):
        col.metric(label,value)
    for col,label,value in zip(st.columns(3),("URL Precision","URL Recall","URL F1"),(precision,recall,f1)):
        col.metric(label,f"{value:.2%}")
    rows = [{"Expected URL":expected[k],"Generated URL":generated[k],"Result":"Matched"} for k in matched]
    rows += [{"Expected URL":expected[k],"Generated URL":"","Result":"Missing"} for k in missing]
    rows += [{"Expected URL":"","Generated URL":generated[k],"Result":"Extra"} for k in extra]
    st.dataframe(pd.DataFrame(rows),hide_index=True,use_container_width=True,column_config={"Expected URL":st.column_config.LinkColumn("Expected URL"),"Generated URL":st.column_config.LinkColumn("Generated URL")})
    st.caption("Unique literal URLs compared locally. Extra does not mean invalid. No link verification or score changes.")

def render_evaluation_card(card, weights, names, details):
    import altair as alt
    st.subheader("Question Report Card — No. "+card_text(card.get("number")))
    status = card_text(card.get("display_result"))
    if status == "Pass":
        st.success(status)
    elif status in ("Not pass","Error") or card.get("evaluation_status") == "Evaluation Error":
        st.error(status+" | "+card_text(card.get("error_detail")) if card.get("evaluation_status") == "Evaluation Error" else status)
    elif status == "Review required":
        st.warning(status)
    else:
        st.info(status)
    for col,label,key,scale in zip(st.columns(4),("Overall Score","Precision","Recall","F1 Score"),("evaluation_score","precision","recall","f1_score"),(1,100,100,100)):
        value = card_number(card.get(key))
        col.metric(label,f"{value*scale:.2f}%" if value is not None else "—")
    left,right = st.columns(2)
    labels = ["TP","PARTIAL","FP","FN","REF","NEUTRAL"]
    colors = ["#45AA80","#E8BB53","#DF6B79","#EB975C","#779BD8","#A5A5B4"]
    counts = [card_number(card.get(k.lower())) for k in labels]
    with left:
        with st.container(border=True):
            st.markdown("**Key Point Distribution**")
            if all(v is not None and v >= 0 for v in counts) and sum(counts)>0:
                frame = pd.DataFrame({"Classification":labels,"Count":counts,"Order":range(6)})
                base = alt.Chart(frame).mark_arc(innerRadius=65,outerRadius=100).encode(theta=alt.Theta("Count:Q"),color=alt.Color("Classification:N",scale=alt.Scale(domain=labels,range=colors),legend=alt.Legend(orient="bottom",columns=3)),order="Order:Q",tooltip=["Classification:N","Count:Q"])
                center = alt.Chart(pd.DataFrame({"Total":[str(int(sum(counts)))]})).mark_text(fontSize=30,fontWeight="bold",color="#66518F").encode(text="Total:N")
                st.altair_chart((base+center).properties(height=275),use_container_width=True)
                for col,label,value in zip(st.columns(3),labels[:3],counts[:3]):
                    col.metric(label,int(value))
                for col,label,value in zip(st.columns(3),labels[3:],counts[3:]):
                    col.metric(label,int(value))
            else:
                st.caption("No key point classification data available.")
    with right:
        with st.container(border=True):
            st.markdown("**Key Point Metrics**" if card.get("scoring_engine") == "Key Point F1" else "**Quality Assessment**")
            if card.get("scoring_engine") == "Key Point F1":
                for label, field in (("Precision","precision"),("Recall","recall"),("F1 Score","f1_score")):
                    metric = card_number(card.get(field))
                    st.caption(label)
                    if metric is not None:
                        st.progress(max(0.0,min(1.0,metric)), text=f"{metric*100:.2f}%")
                st.caption("Final score is F1 × 100. Weighted criteria are not used.")
            rows = [{"Criterion":n.replace("_"," ").title(),"Score":card_number(card.get(n)),"Weight":weights[n]} for n in names if weights[n] > 0]
            valid_rows = [x for x in rows if x["Score"] is not None]
            if valid_rows:
                frame = pd.DataFrame(valid_rows)
                chart = alt.Chart(frame).mark_bar(color="#A18ACB",cornerRadiusEnd=4).encode(x=alt.X("Score:Q",scale=alt.Scale(domain=[0,100]),title="Score (%)"),y=alt.Y("Criterion:N",sort=[x["Criterion"] for x in rows],title=None),tooltip=["Criterion:N",alt.Tooltip("Score:Q",format=".2f"),"Weight:Q"])
                st.altair_chart(chart.properties(height=240),use_container_width=True)
            for item in rows:
                st.caption(f"{item['Criterion']} · Weight {item['Weight']}% · " + (f"{item['Score']:.2f}%" if item["Score"] is not None else "N/A"))
    st.subheader("Question & Answer Comparison")
    st.write(card_text(card.get("question")))
    for col,label,field in zip(st.columns(2),("Expected Answer","Generated Answer"),("expected_answer","generated_answer")):
        with col:
            with st.container(border=True):
                st.markdown("**"+label+"**")
                st.write(card_text(card.get(field)))
    render_reference_comparison(card)
    st.subheader("Evaluation Summary")
    st.write(card_text(card.get("summary") if card_value(card.get("summary")) else card.get("evaluation_reason")))
    for field,label in (("critical_mismatch","Critical mismatch"),("review_required","Human review required")):
        value = card.get(field)
        if card_value(value) and str(value).lower() in ("true","1","1.0","yes"):
            st.warning(label)
    with st.expander("Missing points / Incorrect or unverified points"):
        st.markdown("**Missing points**")
        st.write(card_text(card.get("missing_points")))
        st.markdown("**Incorrect / unverified points**")
        st.write(card_text(card.get("incorrect_points")))
        st.markdown("**Evaluation reason**")
        st.write(card_text(card.get("evaluation_reason")))
    if details.get("validation_repairs"):
        with st.expander("Smart Repair — validation passed",expanded=False):
            st.success("Structural repair passed strict validation. Classifications were not changed.")
            for change in details["validation_repairs"]:
                st.text(change)
    with st.expander("Scoring Breakdown"):
        if details.get("counts_recalculated") is True:
            st.info("Classification counts were recalculated locally from validated key points; no extra API call was needed.")
        st.dataframe(pd.DataFrame(rows),hide_index=True,use_container_width=True)
        for n in ("precision_reason","recall_reason","f1_reason"):
            st.markdown("**"+n.replace("_"," ").title()+"**")
            st.write(card_text(details.get(n,card.get(n))))
    with st.expander("Detailed Key Point Analysis"):
        process = details.get("evaluation_process") or {}
        if process:
            st.write(card_text(process.get("generated_instructions")))
            for field,label in (("ground_truth_key_points","Ground Truth Key Points"),("ai_key_points","AI Key Points"),("point_by_point_analysis","Point-by-Point Analysis")):
                st.markdown("**"+label+"**")
                st.dataframe(pd.DataFrame(process.get(field,[])),hide_index=True,use_container_width=True)
        else:
            st.caption("Detailed point-by-point data unavailable for this row.")
    if card_value(card.get("retry_history")) and card.get("retry_history") != "[]":
        with st.expander("Retry History"):
            try:
                st.dataframe(pd.DataFrame(json.loads(card["retry_history"])),hide_index=True)
            except (TypeError,ValueError):
                st.text(str(card["retry_history"]))
    st.caption("Report snapshot — use Refresh reports for current results.")
