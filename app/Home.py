"""Streamlit entry point:  streamlit run app/Home.py

Pages live in app/pages/ (Streamlit picks them up automatically, ordered by filename).
"""

import _bootstrap  # noqa: F401
import streamlit as st

from dealrecon.config import load_config
from dealrecon.db import connection
from dealrecon.queries import has_data, summary_stats

st.set_page_config(page_title="Raptor Digital - Deal Reconciliation", page_icon=":material/join:", layout="wide")

st.title("Digital-asset deal database")
st.write(
    "Reconciles **The Block** and **PitchBook** deal exports into one master database of "
    "deals and companies. Use the pages in the sidebar:"
)
st.markdown(
    "1. **Reconciliation**: ingest, match, review uncertain pairs, inspect discrepancies\n"
    "2. **Company Explorer**: *coming next*: company profiles, round history, classifications\n"
    "3. **Taxonomy Explorer**: *coming next*: sector > sub-industry hierarchy with deal counts and $ raised"
)

cfg = load_config()
st.caption(f"Data source: **{cfg.data_source}** ({cfg.data_dir})  ·  Database: {cfg.database}")

try:
    with connection(cfg) as con:
        if has_data(con):
            s = summary_stats(con)
            c = st.columns(4)
            c[0].metric("Master deals", f"{s['deals']:,}")
            c[1].metric("Companies", f"{s['companies']:,}")
            c[2].metric("Matched across sources", f"{s['matched']:,}")
            c[3].metric("Waiting for review", f"{s['needs_review']:,}")
        else:
            st.info("No data yet: open **Reconciliation** and click *Run ingest + matching*.")
except Exception as exc:  # e.g. database locked by another process
    st.warning(f"Could not open the database: {exc}")
