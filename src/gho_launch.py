"""GHO launch figures from the GHO country-plans dashboard, as PROVISIONAL plan rows.

OCHA publishes the GHO (7 Dec 2026 for GHO 2027) before the public HPC API
releases the plans: on launch day `/v2/public/plan/year/2027` was empty and
`/v1/public/plan/id/1703` returned 404. The launch figures are public in two
places: the HDX dataset `global-humanitarian-overview-<year>` (a workbook with
plan names but no plan ids) and the GHO country-plans dashboard on
humanitarianaction.info, a publish-to-web Power BI report whose
`G3_1_Global_GHO_Data` table carries HPC plan ids. This module reads the
dashboard table so the mirror can hold plan- and cluster-level PiN, targeted and
requirements for those plans until HPC publishes them; refresh_hpc.py then
overwrites them by plan_id (storage.write_placeholders explains the hand-over).

What is NOT carried: the prioritized target and prioritized requirements the
dashboard also shows. hpc.plans has no column for them and HPC-sourced rows
would blank them on replacement.

Same caveat as the monitoring scrape (src/gho_monitoring.py, whose client this
reuses): this is a scrape, not an API contract, so the schema is checked before
any data query and a change raises.

Cluster rows follow the HPC mirror's shape: one Protection row per plan. The
dashboard lists "Protection - Overall" AND its parts (a "Protection" general
row and the AoRs: Child Protection, GBV, Mine Action, HLP); the parts are
dropped so cluster REQUIREMENTS add up to the plan (checked 2026-12-08: within
$2 for 18 of 20 plans with clusters; Chad's clusters sum above its plan total
and Somalia's clusters carry no requirements yet). Cluster PiN never adds up to
plan PiN (plan PiN is not a sum of sectors).
"""

import logging
import re
import zlib

from src import gho_monitoring as pbi

logger = logging.getLogger(__name__)

GHO_YEAR = 2027
ARTICLE_URL = (
    "https://humanitarianaction.info/document/global-humanitarian-overview-2027"
    "/article/gho-2027-country-plans-interactive-dashboard"
)
ENTITY = "G3_1_Global_GHO_Data"
DIM_COLS = ["planId", "Year", "Plan Name", "planType", "planRefCode", "Country",
            "Cluster", "Total Aggregation Type"]
MEASURE_COLS = ["People in Need", "People Targeted", "Requirements"]
# The plan total is published as a row of its own, alongside the clusters.
PLAN_ROW = "Plan"
PROTECTION_OVERALL = "Protection - Overall"
# `Total Aggregation Type`: "F" on the plan's own figures. "A" marks the two
# regional plans (Sudan RRP 1725, Horn of Africa-Yemen MRP 1728) whose dashboard
# totals sit below the HDX GHO workbook; meaning unconfirmed, so those plans are
# skipped rather than held at a figure known to disagree with the GHO.
FULL_AGGREGATION = "F"

# Dashboard plan-type codes -> the HPC API category names hpc.plans uses.
PLAN_TYPES = {
    "HNRP": "Humanitarian needs and response plan",
    "HRP": "Humanitarian response plan",
    "FA": "Flash appeal",
    "REG": "Regional response plan",
    "OTH": "Other",
}


def validate_schema():
    ents = pbi.published_columns(ARTICLE_URL)
    if ENTITY not in ents:
        raise pbi.SchemaChanged(f"entity {ENTITY!r} is gone from the GHO launch model")
    missing = [c for c in DIM_COLS + MEASURE_COLS if c not in ents[ENTITY]]
    if missing:
        raise pbi.SchemaChanged(f"{ENTITY}: columns no longer published: {missing}")


def fetch():
    """Every plan x cluster row of the dashboard table (all years it shows)."""
    validate_schema()
    rows = pbi.query(ENTITY, cols=DIM_COLS, measures=MEASURE_COLS, article=ARTICLE_URL)
    logger.info("GHO launch dashboard: %s rows (model refreshed %s)",
                len(rows), pbi.dataset_refreshed_at(ARTICLE_URL))
    return rows


def refreshed_at():
    """The model's LastRefreshTime as an ISO timestamp in UTC, or None."""
    t = pbi.dataset_refreshed_at(ARTICLE_URL)
    if not t:
        return None
    return t if re.search(r"(Z|[+-]\d\d:?\d\d)$", t) else t + "+00:00"


def _int(v):
    return None if v is None else round(float(v))


def _iso3(code, type_code):
    """H/F/O plan codes embed the country (HAFG27, FPNG27, OCUB27).

    Regional plans don't (RSDN27 is the Sudan *refugee* plan, hosted by its
    neighbours), so they stay null, as in monitoring_admin.
    """
    if type_code == "REG" or not code:
        return None
    m = re.fullmatch(r"[A-Z]([A-Z]{3})\d{2,4}[a-z]?", code)
    return m.group(1) if m else None


def _entity_id(cluster):
    """Stable negative id per cluster name; HPC entity ids are all positive."""
    return -(zlib.crc32(cluster.encode("utf-8")) & 0x7FFFFFFF) or -1


def to_rows(raw, year=GHO_YEAR, source_updated_at=None):
    """Dashboard rows -> (plan_rows, caseload_rows) in hpc.plans / plan_caseloads shape."""
    rows = []
    for r in raw:
        if r.get("planId") is None or r.get("Year") is None:
            continue
        r = {**r, "planId": int(r["planId"]), "Year": int(r["Year"])}
        if r["Year"] == year:
            rows.append(r)
    if not rows:
        raise pbi.SchemaChanged(f"no {year} rows in {ENTITY} — wrong report or year")

    by_plan = {}
    for r in rows:
        by_plan.setdefault(r["planId"], []).append(r)

    plan_rows, caseload_rows = [], []
    for plan_id, prs in sorted(by_plan.items()):
        totals = [r for r in prs if r.get("Cluster") == PLAN_ROW]
        if len(totals) != 1:
            raise pbi.SchemaChanged(
                f"plan {plan_id}: expected one {PLAN_ROW!r} total row, got {len(totals)}")
        t = totals[0]
        if t.get("Total Aggregation Type") != FULL_AGGREGATION:
            logger.warning("Plan %s (%s): aggregation type %r, not the plan's own total "
                           "— skipped", plan_id, t.get("Country"),
                           t.get("Total Aggregation Type"))
            continue
        type_code = t.get("planType")
        if type_code not in PLAN_TYPES:
            logger.warning("Plan %s: unknown plan type %r kept as-is", plan_id, type_code)
        req = _int(t.get("Requirements"))
        plan_rows.append({
            "plan_id": plan_id,
            "code": t.get("planRefCode"),
            "name": t.get("Plan Name"),
            "short_name": t.get("Country"),
            "plan_type": PLAN_TYPES.get(type_code, type_code),
            "iso3": _iso3(t.get("planRefCode"), type_code),
            "year": year,
            "start_date": None,
            "end_date": None,
            "is_gho": True,
            "released_date": None,
            "source_updated_at": source_updated_at,
            # At launch the original and current requirement are the same figure.
            "orig_requirements": req,
            "revised_requirements": req,
            "funding_total": None,
            "total_population": None,
            "in_need": _int(t.get("People in Need")),
            "targeted": _int(t.get("People Targeted")),
            "affected": None,
            "expected_reach": None,
            "reached": None,
        })

        clusters = [r for r in prs if r.get("Cluster") not in (PLAN_ROW, None)]
        names = {r["Cluster"] for r in clusters}
        if PROTECTION_OVERALL in names:
            clusters = [r for r in clusters
                        if r["Cluster"] == PROTECTION_OVERALL
                        or not (r["Cluster"] == "Protection"
                                or r["Cluster"].startswith("Protection - "))]
        cl_rows = [{
            "plan_id": plan_id,
            "entity_id": _entity_id(r["Cluster"]),
            "cluster_name": r["Cluster"],
            "requirements": _int(r.get("Requirements")),
            "total_population": None,
            "in_need": _int(r.get("People in Need")),
            "targeted": _int(r.get("People Targeted")),
            "affected": None,
            "expected_reach": None,
            "reached": None,
        } for r in clusters]
        if len({c["entity_id"] for c in cl_rows}) != len(cl_rows):
            raise ValueError(f"plan {plan_id}: cluster id collision")

        cl_req = sum(c["requirements"] or 0 for c in cl_rows)
        if cl_rows and req and cl_req == 0:
            # Clusters published without requirements (Somalia at launch: null in
            # the source). "Not split yet", not "$0": keep them null.
            logger.warning("Plan %s: clusters carry no requirements against a plan "
                           "total of %s — stored as null", plan_id, req)
            for c in cl_rows:
                c["requirements"] = None
        elif cl_rows and req is not None and abs(cl_req - req) > max(1000, req / 1000):
            # Rounding in the source leaves a few dollars either way; flag only a real gap.
            logger.warning("Plan %s: cluster requirements sum to %s, plan total %s",
                           plan_id, cl_req, req)
        caseload_rows.extend(cl_rows)
    return plan_rows, caseload_rows
