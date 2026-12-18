# lca-compute.py
# ==============
# GENERIC LCA computation for the bi0SpaCE SCES component.
#
# This file is pilot-agnostic. It contains NO pilot knowledge, NO ecoinvent
# names, NO stoichiometry. It takes a finished Life Cycle Inventory (built by
# a pilot-specific lci-model-<pilot>.py) and performs only the pure
# calculation:
#   1. write the foreground database to Brightway,
#   2. run the LCIA across the selected method (EF v3.1 -> 16 categories),
#   3. apply the ISO 59020 circularity formulas to the raw CE quantities,
#   4. return a FAIR-tagged result: a standard "metadata" header (project,
#      grant agreement, data type, tool, version, licence, access, provenance),
#      the "impacts", their "units", and the "ce" indicators.
#
# FAIR (bi0SpaCE DMP, D1.5 section 2.5) — this header makes every output
# Findable (project + keywords), Interoperable (data_type from the controlled
# vocabulary, GA number, SCES tool id, version) and Reusable (licence, units,
# full provenance). Values default here and can be overridden per pilot from
# the JSON via an optional meta["fair"] block (access in particular should be
# set per pilot: research/technical data -> open, end-user data -> restricted).
#
# SPLIT:
#   pilot LCI model (lci-model-<pilot>.py) build(inventory, scenario, meta) -> LCI
#   lca-compute.py compute(LCI)                         -> result (this file)
#
# HAND-OFF OBJECT (the LCI it consumes)
# -------------------------------------
#   LCI = {
#     "foreground": {"db_name": <str>, "data": {<activity>: {...}, ...}},
#     "functional_unit": {"activity": (<db>, <code>), "amount": <float>},
#     "ce_flows": {"energy_MJ": ..., "water_m3": ..., "renewable_fraction": ...},
#     "meta": {project, lcia_method, ce_indicators, batch_id, scenario, month},
#   }
#   Every reference inside "data" is already a resolved (database, code) key.
#
# ENTRY POINTS
# ------------
#   compute(lci, meta=None)                  -> result   (the generic core)
#   run(inventory, scenario=None, meta=None) -> result   (connector entry;
#        imports the pilot LCI model named in meta["run"]["lci_model"],
#        calls build(), then compute() — "the LCA file imports the LCI file")

import importlib
import os
import subprocess
from datetime import datetime, timezone

import brightway2 as bd
import bw2calc as bc

# bi0SpaCE project-level constants (fixed; same for every pilot and output)
PROJECT_NAME = "bi0SpaCE"
GRANT_AGREEMENT = "101182453"
TOOL_ID = "SCES"
# Neutral fallback only. Each pilot's result points at its OWN Zenodo deposit via
# the instance's fair.tool_reference (its DOI); this is used only when none is set.
TOOL_REFERENCE = "bi0SpaCE SCES"


# ---- SCES code version + Brightway versions (reproducibility, FAIR) ----------
_VERSION_CACHE = {}


def _sces_version():
    """SCES code version = the short git commit of this file's repository, with a
    '-dirty' suffix when the working tree has uncommitted changes. Falls back to
    'unversioned' when the code is not run from a git checkout (e.g. a Zenodo zip),
    so the field is always present and never crashes a run."""
    if "v" in _VERSION_CACHE:
        return _VERSION_CACHE["v"]
    here = os.path.dirname(os.path.abspath(__file__))
    v = "unversioned"
    try:
        out = subprocess.run(["git", "-C", here, "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=5)
        if out.returncode == 0 and out.stdout.strip():
            v = out.stdout.strip()
            dirty = subprocess.run(["git", "-C", here, "status", "--porcelain"],
                                   capture_output=True, text=True, timeout=5)
            if dirty.returncode == 0 and dirty.stdout.strip():
                v += "-dirty"
    except Exception:
        pass
    _VERSION_CACHE["v"] = v
    return v


def _brightway_versions():
    """Versions of the key Brightway packages (for reproducibility). Any package
    not installed is simply omitted."""
    vers = {}
    try:
        from importlib.metadata import version, PackageNotFoundError
        for pkg in ("brightway2", "bw2data", "bw2calc", "bw2io"):
            try:
                vers[pkg] = version(pkg)
            except PackageNotFoundError:
                pass
    except Exception:
        pass
    return vers


# ============================================================
# LCIA METHOD SELECTION (generic, per method family)
# ============================================================

def _select_methods(family):
    """Return the list of Brightway method tuples for a given LCIA family.

    Supported families:
      * 'EF v3.1' (SCES DEFAULT) -> the 16 main PEF categories (the aggregated
        per-category indicators; per-substance sub-methods and the aggregate
        'land use and ...' are excluded, exactly as in the original script).
      * 'ReCiPe' -> ReCiPe 2016 v1.03, MIDPOINT, Hierarchist (H) by default.
        MIDPOINT ONLY (SCES scope: comparable with the EF/PEF midpoint anchor).
        The perspective (H/I/E) and long-term ('no LT') variant can be chosen
        by spelling them in the family string, e.g.
        'ReCiPe 2016 v1.03, midpoint (E) no LT'. 'ReCiPe' alone ==
        'ReCiPe 2016 v1.03, midpoint (H)'. Endpoint is deliberately not
        supported here and raises.
    """
    fam = (family or "").strip()
    low = fam.lower()

    if fam == "EF v3.1":
        sel = [m for m in bd.methods
               if m[0] == "EF v3.1"
               and "inorganics" not in m[1] and "organics" not in m[1]
               and ", metals" not in m[1] and "biogenic" not in m[1]
               and "fossil" not in m[1] and "land use and" not in m[1]]
        if not sel:
            raise ValueError(
                "lca-compute: no 'EF v3.1' LCIA methods found in Brightway project "
                "'{}'. The EF v3.1 methods must be imported into the project (via "
                "bw2setup / the method import) before running. Refusing to continue "
                "with an empty method set (which would write empty impacts).".format(
                    bd.projects.current))
        return sel

    if "recipe" in low:
        # SCES scope: MIDPOINT only (comparable with the EF/PEF anchor).
        if "endpoint" in low:
            raise ValueError(
                "lca-compute: ReCiPe endpoint is out of scope for SCES; only "
                "midpoint is supported (e.g. 'ReCiPe 2016 v1.03, midpoint (H)').")
        level = "midpoint"                                               # fixed: midpoint only
        persp = ("(i)" if ("(i)" in low or "individualist" in low)
                 else "(e)" if ("(e)" in low or "egalitarian" in low)
                 else "(h)")                                             # default Hierarchist
        no_lt = "no lt" in low                                           # default: long-term included
        sel = [m for m in bd.methods
               if "recipe" in m[0].lower()
               and level in m[0].lower()
               and persp in m[0].lower()
               and (("no lt" in m[0].lower()) == no_lt)]
        if not sel:
            raise ValueError(
                "lca-compute: no ReCiPe methods matched family '{}'. "
                "Available ReCiPe families: {}".format(
                    family, sorted({m[0] for m in bd.methods if "recipe" in m[0].lower()})))
        return sel

    raise ValueError(
        "lca-compute: unsupported LCIA method family '{}'. Implemented: "
        "'EF v3.1' (default) and 'ReCiPe' (e.g. 'ReCiPe 2016 v1.03, midpoint (H)').".format(family))


# ============================================================
# CIRCULARITY INDICATORS (ISO 59020:2024) — generic
# ============================================================

def _safe_div(a, b):
    """Ratio a/b, or None if the denominator is zero/missing (keeps a single
    bad batch from crashing the whole run)."""
    return (a / b) if b else None


def _pct(a, b):
    """Percentage 100*a/b, or None if the denominator is zero/missing."""
    return (100.0 * a / b) if b else None


# ISO 59020:2024 formula registry — ONE place, generic, used by every pilot.
# Each code -> {"inputs": [raw ce_flows keys the formula needs],
#               "fn": lambda f: <the ISO formula over those keys>,
#               "legacy": <optional pre-computed ce_flows key for back-compat>}
# A formula runs ONLY when its indicator is applicable AND all its raw inputs
# are present in ce_flows. 'legacy' lets a pilot still hand over a finished
# value instead of the raw ingredients, so the existing pilots keep working
# while they migrate to supplying raw aggregates.
_CE_FORMULAS = {
    # --- CORE: resource inflows (Annex A.2) — share of total input, % ---
    "%REUI": {"inputs": ["m_reused_in", "m_total_input"],
              "fn": lambda f: _pct(f["m_reused_in"], f["m_total_input"])},
    "%RECI": {"inputs": ["m_recycled_in", "m_total_input"],
              "fn": lambda f: _pct(f["m_recycled_in"], f["m_total_input"])},
    "%RENI": {"inputs": ["m_renewable_in", "m_total_input"],
              "fn": lambda f: _pct(f["m_renewable_in"], f["m_total_input"])},
    # --- CORE: resource outflows (Annex A.3) ---
    "LT_IND": {"inputs": ["lifetime", "industry_avg_lifetime"],
               "fn": lambda f: _safe_div(f["lifetime"], f["industry_avg_lifetime"])},
    "%REUO": {"inputs": ["m_reused_out", "m_total_output"],
              "fn": lambda f: _pct(f["m_reused_out"], f["m_total_output"])},
    "%RECO": {"inputs": ["m_recycled_out", "m_total_output"],
              "fn": lambda f: _pct(f["m_recycled_out"], f["m_total_output"])},
    "%RENO": {"inputs": ["m_bio_recirc_out", "m_total_output"],
              "fn": lambda f: _pct(f["m_bio_recirc_out"], f["m_total_output"])},
    # --- CORE: energy (Annex A.4) ---
    "P_REN": {"inputs": ["E_ren_in", "E_ren_out", "E_total_in", "E_total_out"],
              "fn": lambda f: _pct(f["E_ren_in"] - f["E_ren_out"],
                                   f["E_total_in"] - f["E_total_out"]),
              "legacy": "renewable_fraction"},
    # --- CORE: water (Annex A.5) ---
    "%WCS": {"inputs": ["V_circular_sources", "V_withdr_total"],
             "fn": lambda f: _pct(f["V_circular_sources"], f["V_withdr_total"])},
    "%WDQ": {"inputs": ["V_discharged_quality", "V_discharged_total"],
             "fn": lambda f: _pct(f["V_discharged_quality"], f["V_discharged_total"])},
    "R_WRR": {"inputs": ["V_used", "V_withdr_ext"],
              "fn": lambda f: _safe_div(f["V_used"], f["V_withdr_ext"]),
              "legacy": "R_WRR"},
    # --- CORE: economic (Annex A.6) ---
    "MP":  {"inputs": ["revenue", "m_linear_inflows"],
            "fn": lambda f: _safe_div(f["revenue"], f["m_linear_inflows"])},
    "RII": {"inputs": ["econ_value", "total_resource_use"],
            "fn": lambda f: _safe_div(f["econ_value"], f["total_resource_use"])},
    # --- ADDITIONAL (Annex B, D3.2 Table 14): process-level intensities ---
    "I_EI": {"inputs": ["E_in_total_MJ", "M_product"],
             "fn": lambda f: _safe_div(f["E_in_total_MJ"], f["M_product"]),
             "legacy": "energy_MJ"},
    "I_WI": {"inputs": ["V_in_total_m3", "M_product"],
             "fn": lambda f: _safe_div(f["V_in_total_m3"], f["M_product"]),
             "legacy": "water_m3"},
}


def _compute_ce(ce_flows, ce_indicators):
    """Apply the ISO 59020 formulas to the raw CE quantities, for the applicable
    indicators ONLY. The formulas all live in _CE_FORMULAS (one place, generic);
    this just runs the ones the pilot marked applicable:true.

    For each applicable code:
      1. if all its raw inputs are in ce_flows -> compute the ISO formula here;
      2. else if the pilot supplied a pre-computed value (its 'legacy' key, or
         the value directly under the code) -> use that (back-compat);
      3. else -> record it in 'not_computed' (applicable but no data) so the
         gap is visible instead of silently dropped.

    Returns (ce, not_computed)."""
    ce_flows = ce_flows or {}
    applicable = [d.get("code") for d in (ce_indicators or [])
                  if d.get("applicable") and d.get("code")]

    ce = {}
    not_computed = []
    for code in applicable:
        spec = _CE_FORMULAS.get(code)
        if spec is None:
            not_computed.append({"code": code, "reason": "no formula implemented"})
            continue
        # 1) raw ingredients present -> compute the ISO formula
        if all(ce_flows.get(k) is not None for k in spec["inputs"]):
            val = spec["fn"](ce_flows)
            if val is None:
                not_computed.append({"code": code, "reason": "division by zero"})
            else:
                ce[code] = val
            continue
        # 2) back-compat: a pre-computed value from the LCI model
        legacy = spec.get("legacy")
        if legacy and ce_flows.get(legacy) is not None:
            ce[code] = ce_flows[legacy]
            continue
        if ce_flows.get(code) is not None:
            ce[code] = ce_flows[code]
            continue
        # 3) applicable but no inputs -> flag it
        not_computed.append({"code": code,
                             "reason": "missing inputs: " + ", ".join(spec["inputs"])})
    return ce, not_computed


# ============================================================
# FAIR METADATA HEADER (bi0SpaCE DMP D1.5 section 2.5) — generic
# ============================================================

def _build_metadata(meta, lmeta, family, project, pilot, fu_amount):
    """Assemble the standard FAIR metadata header stamped on every result.
    Fixed project values are constants; per-run values come from the LCI meta
    (set in build()) and from meta['run']; FAIR-publication values default here
    and can be overridden per pilot via an optional meta['fair'] block."""
    run_cfg = meta.get("run", {}) or {}
    fair = meta.get("fair", {}) or {}

    # keywords: mandatory project keyword (D1.5 Findability) + pilot + domain
    keywords = ["bi0SpaCE", "LCA", "circular economy"]
    if pilot and pilot not in keywords:
        keywords.append(pilot)
    keywords += [k for k in fair.get("keywords", []) if k not in keywords]

    # The functional unit is defined in the pilot LCI model and echoed in its
    # returned 'meta' (lmeta) -- NOT in the JSON instance.
    fu_meta = lmeta.get("functional_unit") or {}
    return {
        # --- Findable / Interoperable: project identity ---
        "project": PROJECT_NAME,
        "grant_agreement": GRANT_AGREEMENT,
        "keywords": keywords,
        # --- Interoperable: controlled vocab, tool id, version ---
        "data_type": fair.get("data_type", "model-output"),  # nature: raw|processed|simulation|model-output
        "validation_status": fair.get("validation_status", "illustrative"),  # illustrative|representative|validated
        "tool": TOOL_ID,
        "tool_version": _sces_version(),                      # SCES code version (git commit)
        "tool_reference": fair.get("tool_reference", TOOL_REFERENCE),
        "dataset_version": fair.get("dataset_version", "v1.0"),
        # --- Accessible: access mode (set per pilot in the JSON fair block) ---
        "access": fair.get("access", "open"),  # open | restricted | metadata-only
        # --- Reusable: licence + full provenance ---
        "license": fair.get("license", "CC-BY-4.0"),
        "pilot": pilot,
        "functional_unit": {
            "reference_product": fu_meta.get("reference_product"),
            "amount": fu_meta.get("amount", fu_amount),
            "unit": fu_meta.get("unit"),
        },
        # System boundary + relevant exclusions: methodological facts set in the
        # pilot LCI model (where the functional unit is defined).
        "system_boundary": lmeta.get("system_boundary"),
        "exclusions": lmeta.get("exclusions", []),
        "lcia_method": family,
        "ecoinvent_version": run_cfg.get("ecoinvent_version"),
        "system_model": run_cfg.get("system_model"),
        "brightway_project": project,
        "brightway_versions": _brightway_versions(),          # exact LCA engine versions
        "lci_model": run_cfg.get("lci_model"),
        "batch_id": lmeta.get("batch_id"),
        "scenario": lmeta.get("scenario"),
        "month": lmeta.get("month"),
        # Provenance of the input instance (who filled it, when, from what data) ->
        # traceability for the DPP. Comes from the instance's optional 'provenance' block.
        "provenance": meta.get("provenance") or {},
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


# ============================================================
# GENERIC CORE
# ============================================================

def compute(lci, meta=None):
    """Write the foreground, run the LCIA + CE on a finished LCI, and return
    the result dict. Pilot-agnostic."""
    lmeta = (lci.get("meta") or {})
    meta = meta or {}

    # Brightway project: from the LCI meta (set during build), re-asserted here.
    project = lmeta.get("project") or (meta.get("run", {}) or {}).get("project")
    if project:
        bd.projects.set_current(project)

    # ---- 1. write the foreground database ----
    fg = lci["foreground"]
    db_name = fg["db_name"]
    if db_name in bd.databases:
        del bd.databases[db_name]
    db = bd.Database(db_name)
    db.write(fg["data"])

    # ---- 2. LCIA across the selected method family ----
    family = lmeta.get("lcia_method", "EF v3.1")
    methods = _select_methods(family)

    fu_spec = lci["functional_unit"]
    fu_act = db.get(fu_spec["activity"][1])            # (db, code) -> code
    functional_unit = {fu_act: fu_spec["amount"]}

    impacts = {}
    impact_units = {}
    for method in sorted(methods):
        lca = bc.LCA(functional_unit, method)
        lca.lci()
        lca.lcia()
        impacts[method[1]] = lca.score
        # EF v3.1 units differ per category (kg CO2-eq, etc.); read from the
        # method's own metadata so nothing is hard-coded. (Reusability.)
        impact_units[method[1]] = bd.Method(method).metadata.get("unit")

    # ---- 3. circularity indicators (ISO 59020) ----
    ce_indicators = lmeta.get("ce_indicators", [])
    ce, ce_not_computed = _compute_ce(lci.get("ce_flows", {}), ce_indicators)
    # CE units come straight from the JSON ce_indicators block (MJ/litre, %, ...)
    ce_unit_map = {d.get("code"): d.get("unit")
                   for d in (ce_indicators or []) if d.get("code")}
    ce_units = {code: ce_unit_map.get(code) for code in ce}

    # ---- 4. assemble FAIR-tagged result ----
    # Use the real pilot LABEL from the instance ("Beverage producer"), not the
    # internal foreground database name ("beverage"); fall back to db_name only if
    # the connector passed no label.
    pilot_label = meta.get("pilot") or db_name
    metadata = _build_metadata(
        meta, lmeta, family, project, pilot=pilot_label, fu_amount=fu_spec.get("amount"))
    return {
        "metadata": metadata,
        "impacts": impacts,
        "ce": ce,
        "ce_not_computed": ce_not_computed,
        "units": {"impacts": impact_units, "ce": ce_units},
        # kept at top level for backward compatibility with the connectors/tests
        "batch_id": lmeta.get("batch_id"),
        "scenario": lmeta.get("scenario"),
        "month": lmeta.get("month"),
    }


# ============================================================
# CONNECTOR ENTRY POINT — "the LCA file imports the LCI file"
# ============================================================

def run(inventory, scenario=None, meta=None):
    """Connector entry point. Imports the pilot LCI model named in
    meta['run']['lci_model'] (e.g. 'lci-model-paperboard'), builds the LCI,
    then computes. Keeps the connector's single-call contract:
        run(inventory, scenario, meta) -> {impacts, ce, ...}"""
    meta = meta or {}
    lci_model_name = (meta.get("run", {}) or {}).get("lci_model")
    if not lci_model_name:
        raise ValueError(
            "lca-compute.run: meta['run']['lci_model'] must name the pilot "
            "LCI model module (e.g. 'lci-model-paperboard').")
    lci_model = importlib.import_module(lci_model_name)
    lci = lci_model.build(inventory, scenario, meta)
    return compute(lci, meta)
