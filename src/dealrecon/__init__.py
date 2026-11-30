"""dealrecon: reconcile The Block and PitchBook digital-asset deal data.

Module map (in pipeline order):
    config      load YAML config into an AppConfig object
    validate    check an export's headers against config/column_map.yaml
    ingest      read CSV/XLSX -> Parquet -> raw_deals + normalized_deals (with $1M filter)
    normalize   company name / website / round type / amount / date / investor rules
    db          DuckDB connection + schema (all tables for all 3 app pages)
    blocking    generate candidate pairs cheaply (no all-vs-all comparison)
    scoring     feature scores, hard rules, thresholds -> status per pair
    matching    run blocking + scoring, apply manual decisions -> match_candidates
    clustering  pairs -> deals (deal_sources) -> companies, with stable ids
    review      record a manual decision and rebuild deals immediately
    pipeline    run everything end to end
    queries     read helpers used by the Streamlit pages
"""

__version__ = "0.1.0"
