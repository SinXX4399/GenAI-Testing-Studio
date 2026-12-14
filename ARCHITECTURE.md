# Modular architecture (2.5.0)

Run from the repository root: `python -m streamlit run app.py`.

- `app.py`: composition root and Streamlit page setup.
- `studio/core`: shared API protocol, answer parsing, retry and error handling.
- `studio/generation`: workbook import/export and batch generation worker.
- `studio/evaluation`: key-point validation, evaluator requests and background worker.
- `studio/reports`: report formatting, summary data, PDF and Excel exporters.
- `studio/ui`: Streamlit widgets, generation controls, evaluation workspace, report cards and live status.
- `tests`: offline regression tests.

Existing UI keys, scoring formulas, API payloads and checkpoint locations are intentionally retained. The evaluation workspace remains a controller for its nested UI fragments; further decomposition can be done independently once regression coverage is established.

## Local checks

```powershell
python -m pip install -r requirements.txt
python -m compileall -q app.py studio tests
python -m unittest discover -s tests -v
python -m streamlit run app.py
```

Validate real API generation and evaluation, Excel resume, live UI refresh and both PDF/Excel exports before merging. No live API credentials are needed for the unit tests.
