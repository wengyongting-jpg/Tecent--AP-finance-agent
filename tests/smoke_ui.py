"""UI smoke test WITHOUT Streamlit installed: runs app.py against a stub `streamlit` module
to catch NameError/KeyError/TypeError in every page and for every invoice.
Run: python tests/smoke_ui.py"""
import os, sys, tempfile, types
from unittest.mock import MagicMock
os.environ["AP_DATA_DIR"] = tempfile.mkdtemp()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

class SS(dict):
    __getattr__ = lambda s, k: s[k]
    def __setattr__(s, k, v): s[k] = v

st = MagicMock()
st.session_state = SS()
class Col:
    """Column/tab stand-in: forwards widget calls to the st stub and works as a context manager."""
    def __getattr__(self, k): return getattr(st, k)
    def __getitem__(self, i): return self
    def __enter__(self): return self
    def __exit__(self, *a): return False
st.columns.side_effect = lambda spec, **k: [Col() for _ in range(spec if isinstance(spec, int) else len(spec))]
st.tabs.side_effect = lambda labels: [Col() for _ in labels]
st.button.return_value = False
st.form_submit_button.return_value = False
st.checkbox.return_value = False
st.text_input.side_effect = lambda label, value="", **k: st.session_state.get("reviewer", value) if label.startswith("Reviewer") else value
st.text_area.return_value = ""
st.file_uploader.return_value = []
st.multiselect.side_effect = lambda label, options, default=None, **k: default
st.selectbox.side_effect = lambda label, options, index=0, **k: options[index]
st.data_editor.side_effect = lambda df, **k: df
st.radio.side_effect = lambda *a, **k: st.session_state["nav"]
for name in ("streamlit", "streamlit.components", "streamlit.components.v1"):
    sys.modules[name] = st
st.components = MagicMock(); st.components.v1 = MagicMock()
sys.modules["streamlit.components.v1"] = st.components.v1
st.components.v1.html = MagicMock()

from core import db, mock_data, ingest, pipeline
code = open(os.path.join(ROOT, "app.py")).read()

def run(nav, sel=None):
    st.session_state["nav"] = nav
    if sel: st.session_state["sel"] = sel
    exec(compile(code, "app.py", "exec"), {"__name__": "__main__"})

PAGES = ["📥 Invoice Queue", "🔍 Invoice Review", "🏦 Mock ERP", "🧾 Audit Trail", "⚙️ Master Data & Settings"]
run(PAGES[0])                                    # empty queue
conn = db.connect(); db.init_db(conn); mock_data.seed_master(conn)
ingest.ingest_folder(conn); pipeline.process_new(conn)
run(PAGES[0])
for i in range(1, 10):
    run(PAGES[1], i)
pipeline.apply_decision(conn, 1, "approve", "t", ""); pipeline.apply_decision(conn, 5, "reject", "t", "dup")
for i in (1, 5): run(PAGES[1], i)
for p in PAGES[2:]: run(p)
print("UI smoke test OK: all pages rendered for all 9 invoices")
