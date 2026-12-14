"""ui / controls."""

import json
import requests
import streamlit as st
from studio.core.api import openai_endpoint

def retry_config(prefix, disabled=False):
    enabled = st.checkbox("Enable automatic retry",True,key=prefix+"_enabled",disabled=disabled)
    count = st.number_input("Maximum retries",0,5,2,key=prefix+"_count",disabled=disabled or not enabled)
    delay = st.number_input("Initial retry delay (seconds)",1,60,5,key=prefix+"_delay",disabled=disabled or not enabled)
    backoff = st.checkbox("Exponential backoff",True,key=prefix+"_backoff",disabled=disabled or not enabled)
    repair = st.checkbox("Retry JSON / schema errors",True,key=prefix+"_repair",disabled=disabled or not enabled)
    return dict(max_retries=int(count) if enabled else 0,delay=int(delay),backoff=backoff,repair=repair)

def model_picker(base_url, key, prefix, disabled=False):
    model_key = prefix + "_model"
    model = st.text_input("Model ID", key=model_key, placeholder="Enter model ID", disabled=disabled)
    if st.button("Fetch available models", key=prefix+"_fetch", disabled=disabled or not key.strip() or not base_url.startswith("https://")):
        try:
            with requests.get(openai_endpoint(base_url,"models"), headers={"Authorization":"Bearer "+key.strip(),"Content-Type":"application/json"}, timeout=20, allow_redirects=False) as response:
                if response.status_code != 200:
                    raise ValueError("HTTP "+str(response.status_code))
                data = response.json()
            items = data.get("data",[]) if isinstance(data,dict) else data
            st.session_state[prefix+"_models"] = [x["id"] for x in items if isinstance(x,dict) and isinstance(x.get("id"),str)]
        except Exception as exc:
            st.error("Cannot fetch models: "+str(exc).replace(key,"[REDACTED]")[:300])
    available = st.session_state.get(prefix+"_models",[])
    if available:
        st.caption("Available model IDs — copy a value into Model ID.")
        st.code("\n".join(available),language=None)
    return model.strip()
