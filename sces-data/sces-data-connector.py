"""
sces-data-connector.py
======================

Generic connector for DATA-DRIVEN pilots in the bi0SpaCE SCES component.
One connector serves every data-driven
pilot; nothing here is pilot-specific.

What it does
------------
1. Reads a pilot's JSON instance (the filled `schema-data.json`).
2. Loads the pilot's measured batch data (a .csv/.xlsx file, or records
   embedded in the JSON).
3. Builds a RAW inventory, following `data.mode`:
     - "per_batch"  -> one inventory per data row  (that row's summed flow
                       columns, plus the row's production as '__basis__')
     - "aggregate"  -> one inventory total         (all rows' flows summed,
                       plus total production as '__basis__')
   It does NOT divide by production - the LCA script does that.
4. Hands each inventory to the pilot-specific Brightway2 LCA script — once
   per listed scenario (or once on the base background if none) — and
   collects one LCA & CE result set per (batch x scenario).
5. Writes the results to CSV + JSON.

What it does NOT do
-------------------
The LCA MODEL lives in the pilot script, not here. This connector knows
nothing about ecoinvent datasets, scenario mix definitions, equipment
amortisation, the per-FU normalisation, or the CE maths. It only sums
columns and hands over the raw values plus the production basis.

Contract with the pilot LCA script
----------------------------------
The pilot script must expose an entry function (default name "run"):

    def run(inventory, scenario=None, meta=None) -> dict:
        ...

  inventory : {flow_name: {"value": float, "unit": str,
                           "kind": str, "renewable": bool}}
              RAW summed values (NOT per-FU), plus the reserved
              "__basis__" = {"value": production, "unit": ...}. The LCA
              script divides every flow by "__basis__".
  scenario  : str name to run (or None for the base background). The
              script maps the name to ecoinvent activities itself.
  meta      : {"pilot", "run", "ce_indicators", "batch_id", "production"}
              (the functional unit is defined in the pilot LCI model, not here)
  returns   : a dict of results (e.g. {"impacts": {...}, "ce": {...}}).
              The connector stores it verbatim and flattens "impacts"/"ce"
              into the results table if present.

Usage
-----
    # Validate + build inventories + run the LCA script:
    python sces-data-connector.py beverage-example.json --schema schema-data.json

    # Test WITHOUT the LCA script (print the raw inventories + basis only):
    python sces-data-connector.py beverage-example.json --inventory-only
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import os
import re
import sys
from datetime import datetime, timedelta, timezone

from jsonschema import Draft202012Validator   # hard dependency: schema validation is mandatory

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
log = logging.getLogger("sces-data-connector")

DEFAULT_SCHEMA = "schema-data.json"


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------
class SCESConnectorError(Exception):
    """Raised for any expected, user-facing connector failure."""


# ---------------------------------------------------------------------------
# 1. Load & validate the JSON instance
# ---------------------------------------------------------------------------
def load_instance(path):
    if not os.path.isfile(path):
        raise SCESConnectorError(f"Instance file not found: {path}")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError as exc:
        raise SCESConnectorError(f"{path} is not valid JSON: {exc}") from exc


def _resolve_schema(schema_path, instance_dir):
    """Locate the JSON Schema to validate against. Uses --schema if given, else
    the connector's default schema found next to the instance or this script.
    Schema validation is mandatory, so not finding one is a hard error."""
    if schema_path:
        return schema_path
    here = os.path.dirname(os.path.abspath(__file__))
    for cand in (os.path.join(instance_dir, DEFAULT_SCHEMA),
                 os.path.join(here, DEFAULT_SCHEMA)):
        if os.path.isfile(cand):
            return cand
    raise SCESConnectorError(
        "Schema '{}' not found next to the instance or the connector; "
        "pass --schema to point at it.".format(DEFAULT_SCHEMA))


def validate_instance(instance, schema_path):
    """Validate the instance against its JSON Schema (MANDATORY). jsonschema is a
    top-level import and a missing/mismatched schema is a hard error, so a
    malformed instance can never reach the LCA."""
    if not os.path.isfile(schema_path):
        raise SCESConnectorError(f"Schema file not found: {schema_path}")
    with open(schema_path, "r", encoding="utf-8") as fh:
        schema = json.load(fh)
    errors = sorted(
        Draft202012Validator(schema).iter_errors(instance),
        key=lambda e: list(e.path),
    )
    if errors:
        lines = [
            "  - " + (" / ".join(str(p) for p in e.path) or "<root>") + f": {e.message}"
            for e in errors
        ]
        raise SCESConnectorError(
            "Instance does not match schema:\n" + "\n".join(lines)
        )
    log.info("Instance validates against %s", os.path.basename(schema_path))


# xs:dateTime edge-case helpers (W3C XML Schema Part 2, section 3.2.7 -- the
# datatype the Batch DT uses for batch timestamps).
_H24_RE = re.compile(r"T24:00:00(?:\.0+)?")           # end-of-day 24:00:00 -> next day 00:00
_LEAP_RE = re.compile(r"(T\d{2}:\d{2}):60(?:\.\d+)?")  # leap second :60 -> clamp to :59


def _parse_xsd_string(s, field):
    """Parse an xs:dateTime / ISO-8601 string (standard library only), handling:
    'Z' or a +/-hh:mm offset; any fractional-second precision (normalised to
    microseconds so it parses on older Pythons too); the 24:00:00 end-of-day form;
    and a leap second (:60, clamped to :59). Returns a datetime that is tz-aware
    iff the string carried a zone."""
    work = re.sub(r"[Zz]$", "+00:00", s.strip())
    roll_day = roll_min = False
    if _H24_RE.search(work):
        work = _H24_RE.sub("T00:00:00", work); roll_day = True
    if _LEAP_RE.search(work):
        work = _LEAP_RE.sub(r"\1:59", work); roll_min = True
        log.warning("%s = '%s': leap second (:60) clamped to :59.", field, s)
    work = re.sub(r"\.(\d+)", lambda m: "." + (m.group(1) + "000000")[:6], work)
    try:
        dt = datetime.fromisoformat(work)
    except ValueError as exc:
        raise SCESConnectorError(
            "column '{}' value '{}' is not a valid xs:dateTime/ISO-8601 timestamp "
            "({}).".format(field, s, exc))
    if roll_day:
        dt += timedelta(days=1)
    if roll_min:
        dt += timedelta(minutes=1)
    return dt


def _parse_utc(ts, field):
    """Parse a timestamp (pandas Timestamp, datetime, or xs:dateTime string) as
    timezone-aware UTC. The Batch DT sends xs:dateTime (W3C XML Schema): 'Z' or a
    +/-hh:mm offset, optional fractional seconds. A TIME ZONE IS REQUIRED -- values
    with and without a zone are only partially ordered (indeterminate within
    +/-14 h), so a naive value would make the duration and month ambiguous and is
    rejected. The value is normalised to UTC before the month/duration are read."""
    if ts is None or (isinstance(ts, float) and ts != ts):          # None or NaN
        raise SCESConnectorError(
            "column '{}' is required but empty: an xs:dateTime timestamp with a "
            "time zone (e.g. '2026-01-15T06:00:00Z').".format(field))
    if hasattr(ts, "to_pydatetime"):                                # pandas Timestamp
        dt = ts.to_pydatetime()
    elif isinstance(ts, datetime):
        dt = ts
    else:
        s = str(ts).strip()
        if not s:
            raise SCESConnectorError(
                "column '{}' is blank; expected an xs:dateTime timestamp with a "
                "time zone.".format(field))
        dt = _parse_xsd_string(s, field)
    if dt.tzinfo is None:
        raise SCESConnectorError(
            "column '{}' value '{}' has no time zone; xs:dateTime timestamps must "
            "carry an offset or 'Z', otherwise the batch duration and month are "
            "ambiguous.".format(field, ts))
    return dt.astimezone(timezone.utc)


def _derive_row_time(row, batch_time):
    """From one row's start/stop columns derive (month, duration_h): month = the
    UTC month of the start (1-12); duration_h = (stop - start) in hours. Returns
    (None, None) when batch_time is not configured for this pilot."""
    if not batch_time:
        return None, None
    start = _parse_utc(row.get(batch_time["start_column"]), batch_time["start_column"])
    stop = _parse_utc(row.get(batch_time["stop_column"]), batch_time["stop_column"])
    duration_h = (stop - start).total_seconds() / 3600.0
    if duration_h <= 0:
        raise SCESConnectorError(
            "batch stop must be after start (got {:.3f} h).".format(duration_h))
    return start.month, duration_h


# ---------------------------------------------------------------------------
# 2. Load the measured batch data
# ---------------------------------------------------------------------------
def load_data(instance, instance_dir):
    """Return a pandas DataFrame of the batch rows."""
    try:
        import pandas as pd
    except ImportError as exc:
        raise SCESConnectorError("pandas is required to load batch data.") from exc

    source = instance["data"]["source"]

    if source.get("records"):
        df = pd.DataFrame(source["records"])
        log.info("Loaded %d record(s) embedded in the instance.", len(df))
        return df

    file_ref = source.get("file")
    if not file_ref:
        raise SCESConnectorError(
            "data.source must give either 'file' or 'records'."
        )
    # Resolve relative to the instance file.
    path = file_ref if os.path.isabs(file_ref) else os.path.join(instance_dir, file_ref)
    if not os.path.isfile(path):
        raise SCESConnectorError(f"Batch-data file not found: {path}")

    ext = os.path.splitext(path)[1].lower()
    if ext in (".xlsx", ".xlsm"):
        df = pd.read_excel(path, sheet_name=source.get("sheet", 0))
    elif ext == ".csv":
        df = pd.read_csv(path)
    else:
        raise SCESConnectorError(f"Unsupported data file type: {ext}")
    log.info("Loaded %d row(s) from %s", len(df), os.path.basename(path))
    return df


def _check_columns(df, instance):
    """Fail early if any referenced column is missing."""
    needed = set()
    prod_col = instance["data"]["production"].get("column")  # None for a constant basis
    if prod_col:
        needed.add(prod_col)
    bt = instance["data"].get("batch_time")
    if bt:
        needed.update([bt["start_column"], bt["stop_column"]])
    for flow in instance["flows"]:
        needed.update(flow["columns"])
    missing = [c for c in needed if c not in df.columns]
    if missing:
        raise SCESConnectorError(
            "Column(s) referenced in the instance are not in the data: "
            + ", ".join(missing)
            + f"\nAvailable columns: {', '.join(map(str, df.columns))}"
        )


def _is_bad_number(v):
    """True if v is empty / NaN / not convertible to a float (a bad cell)."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return True
    return x != x   # NaN


def _check_values(df, instance):
    """Fail loudly on empty / NaN / non-numeric cells in the NUMERIC columns (the
    production column, if any, and every flow column). Column EXISTENCE is already
    enforced by _check_columns; this checks the VALUES, because a blank cell would
    otherwise silently become NaN in 'per_batch' mode or be silently dropped by
    the column .sum() in 'aggregate' mode -> a wrong result no one notices."""
    numeric_cols = []
    prod_col = instance["data"]["production"].get("column")   # None for a constant basis
    if prod_col:
        numeric_cols.append(prod_col)
    for flow in instance["flows"]:
        for c in flow["columns"]:
            if c not in numeric_cols:
                numeric_cols.append(c)
    problems = []
    for c in numeric_cols:
        bad = [i + 1 for i, v in enumerate(df[c].tolist()) if _is_bad_number(v)]
        if bad:
            problems.append("'{}' (row(s) {})".format(c, ", ".join(map(str, bad))))
    if problems:
        raise SCESConnectorError(
            "Empty / non-numeric value(s) in numeric column(s): "
            + "; ".join(problems)
            + ". Fix the data file - a blank cell would silently corrupt the result.")


def _label_column(df, instance):
    """Pick a human label column (e.g. 'month') if one is obviously present."""
    used = set()
    prod_col = instance["data"]["production"].get("column")  # None for a constant basis
    if prod_col:
        used.add(prod_col)
    for flow in instance["flows"]:
        used.update(flow["columns"])
    for cand in ("batch", "batch_id", "month", "period", "date"):
        if cand in df.columns and cand not in used:
            return cand
    return None


# ---------------------------------------------------------------------------
# 3. Build raw inventories (+ production basis)
# ---------------------------------------------------------------------------
def _flow_entry(value, flow):
    entry = {"value": float(value), "unit": flow["unit"], "kind": flow["kind"],
             "direction": flow.get("direction")}   # carried through for CE in/out logic
    if "renewable" in flow:
        entry["renewable"] = flow["renewable"]
    return entry


def build_inventories(df, instance):
    """
    Yield (batch_id, production, inventory) tuples. Each inventory holds the
    RAW summed flow columns plus the reserved '__basis__' = production, so the
    pilot LCA script can divide every flow by the basis itself (symmetric with
    the Aspen connector). One tuple per row for 'per_batch'; a single
    'aggregate' tuple otherwise.
    """
    _check_columns(df, instance)
    _check_values(df, instance)

    mode = instance["data"].get("mode", "per_batch")
    prod_cfg = instance["data"]["production"]
    prod_col = prod_cfg.get("column")          # None when a constant 'value' is used
    prod_const = prod_cfg.get("value")         # constant basis, or None when a column is used
    prod_unit = prod_cfg.get("unit")
    flows = instance["flows"]
    label_col = _label_column(df, instance)
    batch_time = instance["data"].get("batch_time")   # per-row start/stop columns, or None

    def basis_entry(value):
        return {"value": float(value), "unit": prod_unit, "node_type": "value"}

    if mode == "aggregate":
        # constant basis -> value x number of rows (N batches); else sum the column
        total_prod = (float(prod_const) * len(df)) if prod_col is None else float(df[prod_col].sum())
        if total_prod <= 0:
            raise SCESConnectorError("Total production is zero - cannot form a basis.")
        inv = {flow["flow"]: _flow_entry(float(df[list(flow["columns"])].sum().sum()), flow)
               for flow in flows}
        inv["__basis__"] = basis_entry(total_prod)
        # Per-row timestamps don't aggregate meaningfully -> no month/duration here.
        yield ("aggregate", total_prod, inv, {"month": None, "batch_duration_h": None})
        return

    if mode != "per_batch":
        raise SCESConnectorError(f"Unknown data.mode: {mode!r}")

    for i, (_, row) in enumerate(df.iterrows(), start=1):
        prod = float(prod_const) if prod_col is None else float(row[prod_col])
        label = str(row[label_col]) if label_col else f"batch_{i}"
        if prod <= 0:
            log.warning("Skipping %s: production is %.4g (<= 0).", label, prod)
            continue
        inv = {flow["flow"]: _flow_entry(float(sum(row[c] for c in flow["columns"])), flow)
               for flow in flows}
        inv["__basis__"] = basis_entry(prod)
        # Batch DT timestamps (if configured) -> derive month + duration for this
        # row; inject the duration into the inventory for LCI models that use it.
        month, duration_h = _derive_row_time(row, batch_time)
        if duration_h is not None:
            inv["batch_duration_h"] = {"value": duration_h, "unit": "h", "kind": "material"}
        yield (label, prod, inv, {"month": month, "batch_duration_h": duration_h})


# ---------------------------------------------------------------------------
# 4. Call the pilot LCA script
# ---------------------------------------------------------------------------
def load_lca_entry(instance, instance_dir):
    spec_block = instance["lca_script"]
    file_ref = spec_block["file"]
    path = file_ref if os.path.isabs(file_ref) else os.path.join(instance_dir, file_ref)
    if not os.path.isfile(path):
        raise SCESConnectorError(f"LCA script not found: {path}")

    # Make the instance directory importable so the generic lca-compute can
    # import the pilot LCI model named in run.lci_model (e.g. lci-model-beverage).
    if instance_dir not in sys.path:
        sys.path.insert(0, instance_dir)

    entry_name = spec_block.get("entry_function", "run")
    spec = importlib.util.spec_from_file_location("pilot_lca", path)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001 - surface the pilot script's own error
        raise SCESConnectorError(
            f"Failed to import LCA script {os.path.basename(path)}: {exc}"
        ) from exc

    if not hasattr(module, entry_name):
        raise SCESConnectorError(
            f"LCA script {os.path.basename(path)} has no '{entry_name}(...)' "
            "entry function. Expected signature: "
            f"{entry_name}(inventory, scenario=None, meta=None)."
        )
    return getattr(module, entry_name)


def run_pilot(entry, inventory, scenario, meta):
    try:
        return entry(inventory, scenario=scenario, meta=meta)
    except Exception as exc:  # noqa: BLE001
        raise SCESConnectorError(
            f"LCA script failed for batch '{meta['batch_id']}', "
            f"scenario '{scenario}': {exc}"
        ) from exc


# ---------------------------------------------------------------------------
# 5. Orchestration + output
# ---------------------------------------------------------------------------
def _flatten(result):
    """Flatten a result dict's 'impacts'/'ce' sub-dicts into flat columns."""
    flat = {}
    if isinstance(result, dict):
        for key in ("impacts", "ce"):
            sub = result.get(key)
            if isinstance(sub, dict):
                for k, v in sub.items():
                    flat[f"{key}:{k}"] = v
        for k, v in result.items():
            if k not in ("impacts", "ce") and not isinstance(v, (dict, list)):
                flat[k] = v
    return flat


def run_connector(instance_path, schema_path=None, inventory_only=False, out_prefix=None):
    instance_dir = os.path.dirname(os.path.abspath(instance_path))
    instance = load_instance(instance_path)
    validate_instance(instance, _resolve_schema(schema_path, instance_dir))

    df = load_data(instance, instance_dir)
    inventories = list(build_inventories(df, instance))
    if not inventories:
        raise SCESConnectorError("No usable batches - nothing to run.")

    pilot = instance.get("pilot", "pilot")
    scenarios = instance.get("scenarios") or [None]
    log.info(
        "%s: %d batch(es) x %d scenario(s) = %d run(s). "
        "FU is defined in the pilot LCI model (run.lci_model).",
        pilot, len(inventories), len(scenarios),
        len(inventories) * len(scenarios),
    )

    # --- Inventory-only: print and stop (useful before the LCA script is ready)
    if inventory_only:
        for batch_id, prod, inv, _bmeta in inventories:
            print(f"\n=== {pilot} / {batch_id}  (basis = {prod:g} "
                  f"{instance['data']['production']['unit']}) ===")
            for flow, e in inv.items():
                if flow == "__basis__":
                    continue
                print(f"  {flow:<16s} {e['value']:.6g} {e['unit']}   [{e['kind']}]  "
                      f"(raw; LCA script divides by basis)")
        return inventories

    # --- Full run via the pilot LCA script
    entry = load_lca_entry(instance, instance_dir)
    rows = []
    for batch_id, prod, inv, bmeta in inventories:
        for scenario in scenarios:
            meta = {
                "pilot": pilot,
                # functional_unit is defined in the pilot LCI model (run.lci_model),
                # echoed back in the LCI 'meta' -- not passed from the JSON here.
                "run": instance["run"],
                "ce_indicators": instance.get("ce_indicators", []),
                "fair": instance.get("fair", {}),   # FAIR publication settings -> result metadata header
                "batch_id": batch_id,
                "production": prod,
                "batch": {"batch_id": batch_id,          # derived from the DT timestamps
                          "month": bmeta.get("month"),
                          "batch_duration_h": bmeta.get("batch_duration_h")},
            }
            log.info("Running batch '%s', scenario '%s'...", batch_id, scenario)
            result = run_pilot(entry, inv, scenario, meta)
            row = {"batch_id": batch_id, "scenario": scenario, "production": prod}
            row.update(_flatten(result))
            rows.append({"_row": row, "_result": result})

    _save_results(rows, pilot, instance_dir, out_prefix)
    return rows


def _fu_str(fu):
    """Readable functional-unit label, e.g. '1.0 litre aloe vera beverage'."""
    if not fu:
        return ""
    return "{} {} {}".format(fu.get("amount"), fu.get("unit") or "",
                             fu.get("reference_product") or "").strip()


def _write_results_excel(results, path, pilot):
    """A clean, VERTICAL results sheet: quantity names down the left (bold),
    one RESULT PER COLUMN beside them (one column per batch x scenario). Bold
    title + section headers, units in the label, frozen label column. Identical
    look to the Aspen/COMSOL single-run Excel."""
    import openpyxl
    from openpyxl.styles import Font, Alignment, PatternFill
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "SCES results"
    title_font = Font(bold=True, size=13)
    bold = Font(bold=True)
    sect_font = Font(bold=True, color="FFFFFF")
    sect_fill = PatternFill("solid", fgColor="4472C4")
    hdr_fill = PatternFill("solid", fgColor="D9E1F2")
    ncols = len(results)

    ws.cell(1, 1, "SCES results — {}".format(pilot)).font = title_font

    state = {"r": 3}

    def header_row():
        ws.cell(state["r"], 1, "").fill = hdr_fill   # blank: the row labels speak for themselves
        for j in range(2, ncols + 2):
            lbl = "Value" if ncols == 1 else "Value {}".format(j - 1)
            cell = ws.cell(state["r"], j, lbl)
            cell.font = bold; cell.fill = hdr_fill
            cell.alignment = Alignment(horizontal="center")
        state["r"] += 1

    def section(text):
        c = ws.cell(state["r"], 1, text)
        c.font = sect_font; c.fill = sect_fill
        for j in range(2, ncols + 2):
            ws.cell(state["r"], j).fill = sect_fill
        state["r"] += 1

    def metric(label, values, unit=None):
        lab = "{} [{}]".format(label, unit) if unit else label
        ws.cell(state["r"], 1, lab).font = bold
        for j, v in enumerate(values, start=2):
            ws.cell(state["r"], j, v)
        state["r"] += 1

    def md_vals(key, default=""):
        return [res.get("metadata", {}).get(key, default) for res in results]

    header_row()
    first = results[0] if results else {}

    section("Run info")
    metric("Pilot", md_vals("pilot"))
    metric("Batch ID", md_vals("batch_id"))
    metric("Month", md_vals("month"))
    metric("Scenario", [(res.get("metadata", {}).get("scenario") or "—") for res in results])
    metric("LCIA method", md_vals("lcia_method"))
    metric("Functional unit", [_fu_str(res.get("metadata", {}).get("functional_unit", {})) for res in results])
    metric("Generated (UTC)", md_vals("generated_utc"))

    section("Impacts (EF v3.1)")
    iu = first.get("units", {}).get("impacts", {})
    for k in first.get("impacts", {}).keys():
        metric(k, [res.get("impacts", {}).get(k) for res in results], iu.get(k))

    section("Circular-economy indicators (ISO 59020)")
    cu = first.get("units", {}).get("ce", {})
    for k in first.get("ce", {}).keys():
        metric(k, [res.get("ce", {}).get(k) for res in results], cu.get(k))

    ws.column_dimensions["A"].width = 48
    for j in range(2, ncols + 2):
        ws.column_dimensions[get_column_letter(j)].width = 24
    ws.freeze_panes = "B4"
    wb.save(path)


def _save_results(rows, pilot, instance_dir, out_prefix):
    """JSON (full, verbatim) + a clean VERTICAL Excel, one column per
    (batch x scenario). Each run writes a NEW timestamped pair (never overwrites
    the previous), matching the Aspen/COMSOL connectors. CSV is kept only as a
    fallback if openpyxl is missing."""
    if out_prefix:
        prefix = out_prefix
    else:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        prefix = os.path.join(instance_dir, f"{pilot}_SCES_results_{stamp}")
    results = [r["_result"] for r in rows]
    # JSON (full, verbatim results)
    with open(prefix + ".json", "w", encoding="utf-8") as fh:
        json.dump(results, fh, indent=2, ensure_ascii=False, default=str)
    log.info("Wrote %s.json", prefix)
    # Excel (clean vertical sheet, same look as the Aspen/COMSOL connector)
    try:
        _write_results_excel(results, prefix + ".xlsx", pilot)
        log.info("Wrote %s.xlsx", prefix)
    except ImportError:
        log.warning("openpyxl not available - skipped Excel; writing CSV fallback.")
        try:
            import pandas as pd
            table = pd.DataFrame([r["_row"] for r in rows])
            table.to_csv(prefix + ".csv", index=False)
            log.info("Wrote %s.csv (%d row(s))", prefix, len(table))
        except ImportError:
            log.warning("pandas not available - no tabular output written.")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv=None):
    parser = argparse.ArgumentParser(
        description="SCES generic connector for data-driven pilots (D3.3)."
    )
    parser.add_argument("instance", help="Path to the pilot JSON instance.")
    parser.add_argument("--schema", help="Path to schema-data.json for validation.")
    parser.add_argument("--inventory-only", action="store_true",
                        help="Build and print per-FU inventories; do not call the LCA script.")
    parser.add_argument("--out", help="Output path prefix (default: <pilot>_SCES_results_<timestamp>).")
    args = parser.parse_args(argv)

    try:
        run_connector(args.instance, args.schema, args.inventory_only, args.out)
    except SCESConnectorError as exc:
        log.error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
