"""End-to-end pipeline: ingest -> matching -> clustering.

Used by the Reconciliation page's "Run ingest + matching" button and by
scripts/run_pipeline.py. Safe to rerun at any time: derived tables are rebuilt,
manual review decisions (review_log) are kept and re-applied.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable

from dealrecon.clustering import build_deals_and_companies
from dealrecon.config import AppConfig, load_config
from dealrecon.db import connection
from dealrecon.decisions_file import export_review_decisions
from dealrecon.ingest import ingest
from dealrecon.matching import run_matching
from dealrecon.final_scan import add_final_scan_candidates
from dealrecon.tranches import add_tranche_candidates
from dealrecon.undated import attach_undated

log = logging.getLogger(__name__)


def run_all(cfg: AppConfig | None = None,
            progress: Callable[[float, str], None] = lambda f, m: None) -> dict[str, Any]:
    """Run the whole pipeline; returns a summary dict (also logged)."""
    cfg = cfg or load_config()
    t0 = time.perf_counter()
    with connection(cfg) as con:
        progress(0.02, f"Ingesting '{cfg.data_source}' data from {cfg.data_dir}")
        ingest_stats = ingest(con, cfg, progress)
        match_stats = run_matching(con, cfg, progress)
        progress(0.85, "Clustering deals and companies")
        build_stats = build_deals_and_companies(con, cfg)
        # Undated PitchBook rows matching one deal by company + amount join it -> rebuild.
        undated = attach_undated(con, cfg)
        match_stats.update(undated)
        if undated["undated_attached"]:
            build_stats = build_deals_and_companies(con, cfg)
        # Rows that may be an un-merged tranche of a merged total deal -> top of the review queue.
        match_stats.update(add_tranche_candidates(con, cfg))
        # Final duplicate scan over the built deals -> undecided pairs flagged "final scan".
        scan = add_final_scan_candidates(con, cfg)
        not_a_match = scan.pop("not_a_match")
        match_stats.update(scan)
        match_stats["final_scan_not_a_match_pairs"] = not_a_match[["id_a", "id_b", "rule"]].to_dict("records")
        # Keep the committed decisions file in sync (e.g. decisions made before it existed).
        n_exported = export_review_decisions(con, cfg.review_decisions)
    progress(1.0, "Done")
    summary = {
        "data_source": cfg.data_source,
        "database": str(cfg.database),
        "seconds": round(time.perf_counter() - t0, 2),
        "review_decisions_file": {"path": str(cfg.review_decisions), "rows": n_exported},
        "ingest": ingest_stats,
        "matching": match_stats,
        "clustering": build_stats,
    }
    log.info("pipeline finished in %.1fs: %s", summary["seconds"], build_stats)
    return summary
