"""Fill GHO-launch placeholder plans the HPC API has not published yet.

Reads plan- and cluster-level PiN, targeted and requirements from the GHO
country-plans dashboard (src/gho_launch.py) and writes them into hpc.plans /
hpc.plan_caseloads with data_source = 'gho_dashboard', but ONLY for plans the
HPC API has not yet published with figures. Once it has, refresh_hpc.py's
upsert overwrites the placeholder by plan_id and this script leaves the plan
alone from then on, so no clean-up step is needed.

Runs after refresh_hpc in the daily job as a leaf task: a failure here (the
dashboard is a scrape) never blocks the site export.

    uv run python scripts/refresh_gho_launch.py --dry-run
    uv run python scripts/refresh_gho_launch.py
"""

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from dotenv import load_dotenv

load_dotenv()

from src import gho_launch, storage  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true",
                        help="fetch and summarise; write nothing")
    args = parser.parse_args()

    raw = gho_launch.fetch()
    plan_rows, caseload_rows = gho_launch.to_rows(
        raw, source_updated_at=gho_launch.refreshed_at())

    # write=True for the read too: the job carries only the write credentials
    # (see refresh_monitoring.attach_iso3).
    published = storage.hpc_published_plan_ids(write=not args.dry_run)
    # A placeholder only leaves when HPC publishes the same plan_id; one that
    # drops off the dashboard first would sit here forever, so say so.
    stale = (storage.placeholder_plan_ids(year=gho_launch.GHO_YEAR, write=not args.dry_run)
             - {p["plan_id"] for p in plan_rows})
    if stale:
        logger.warning("Placeholders no longer on the dashboard (left as they are; "
                       "delete by hand if withdrawn): %s", sorted(stale))
    todo = [p for p in plan_rows if p["plan_id"] not in published]
    done = sorted(p["plan_id"] for p in plan_rows if p["plan_id"] in published)
    logger.info("%s GHO %s plans on the dashboard: %s already published by HPC %s, "
                "%s to hold as placeholders", len(plan_rows), gho_launch.GHO_YEAR,
                len(done), done, len(todo))
    for p in todo:
        n = sum(1 for c in caseload_rows if c["plan_id"] == p["plan_id"])
        logger.info("  %s %-8s %-40.40s PiN %12s  targeted %12s  req %15s  clusters %s",
                    p["plan_id"], p["code"], p["short_name"], p["in_need"],
                    p["targeted"], p["revised_requirements"], n)
    if args.dry_run or not todo:
        return
    storage.ensure_tables()
    keep = {p["plan_id"] for p in todo}
    storage.write_placeholders(todo, [c for c in caseload_rows if c["plan_id"] in keep])


if __name__ == "__main__":
    main()
