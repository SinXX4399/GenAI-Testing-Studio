# Modular architecture (2.5.1)

Run: `python -m streamlit run app.py`.

- UI: configuration, source, overview, results and cards are separate modules; evaluation.py composes them.
- Evaluation: client, validation, scoring, controller, models, snapshot repository and report builder are separate from Streamlit.
- Reports: PDF, Excel, evaluation workbook, summary data and formatting.
- Core: API protocol, retry/error policy, answer parsing, safe event logging.
- Assets: external evaluation CSS. Existing logo and mascot paths are retained.
- Tests: offline regression checks; CI on Windows/Linux and Python 3.11/3.13.

The snapshot repository retains the existing in-memory cache and checkpoint design; it is not a database implementation. Existing UI keys, request formats, scoring rules and Excel compatibility are intentionally retained. Runtime UI and actual endpoint/PDF tests remain required before production deployment.

```powershell
python -m pip install -r requirements.txt
python -m compileall -q app.py studio tests
python -m unittest discover -s tests -v
python -m streamlit run app.py
```
