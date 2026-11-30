"""Page 3 - Taxonomy Explorer (placeholder). See README "Roadmap"."""

import _bootstrap  # noqa: F401
import streamlit as st

st.set_page_config(page_title="Taxonomy Explorer", page_icon=":material/account_tree:", layout="wide")
st.title("Taxonomy Explorer")
st.info("Coming next. This page is a placeholder.")
st.markdown("""
**Planned:**
- A 4-level GICS-style taxonomy (`taxonomy`): sector > industry group > industry > sub-industry,
  built by clustering the raw source category labels (`deal_sources.source_category`)
- A crosswalk from each raw Block / PitchBook label to a sub-industry (`category_crosswalk`)
- A sunburst of the hierarchy sized by deal count or $ raised, with year and round filters
""")
