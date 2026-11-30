"""Page 2 - Company Explorer (placeholder). See README "Roadmap"."""

import _bootstrap  # noqa: F401
import streamlit as st

st.set_page_config(page_title="Company Explorer", page_icon=":material/apartment:", layout="wide")
st.title("Company Explorer")
st.info("Coming next. This page is a placeholder.")
st.markdown("""
**Planned:**
- Search companies (`companies` table) by name or domain
- Latest classification: primary sub-industry plus secondary tags
- Round history from `deals`, each with its Block and PitchBook source values from `deal_sources`
- How the company's classification changed over time (`deal_classification_history`)

The tables already exist in the database, so this page needs no schema changes.
""")
