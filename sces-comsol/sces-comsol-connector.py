"""
sces-comsol-connector.py
========================

Generic connector for COMSOL-based pilots in the bi0SpaCE SCES component.
The twin of sces-aspen-connector.py:
one connector serves every COMSOL pilot; nothing here is pilot-specific.

Three run modes:

* SINGLE RUN (no `design_space`, no `sweep`)
  -----------------------------------------
  Run COMSOL once in BATCH mode (comsolbatch.exe, NO LiveLink): set the model
  parameters on the command line (-pname / -plist), COMSOL writes a CSV, read
  the requested columns, run ONE LCA, write the result (JSON + clean Excel).

* LIVE DESIGN-SPACE SWEEP (a non-empty `design_space` block)
  ---------------------------------------------------------
  The connector expands the parameter grid and, FOR EACH POINT, drives COMSOL
  itself: it runs comsolbatch once per model source (e.g. the viscous-
  dissipation ON and OFF files), reads each exported CSV, builds the inventory,
  runs the LCA, and records a row -> one Excel + JSON for the whole grid. A bad
  point is logged and skipped so a long run never dies on a single point. This
  is the full "COMSOL -> LCA -> results" pipeline from one command.

* CSV DESIGN-SPACE SWEEP (a `sweep` block, no `design_space`)
  ----------------------------------------------------------
  COMSOL already ran the grid and exported the multi-row CSV(s); the connector
  only READS them and runs the LCA per row (no COMSOL launched). Useful to
  re-run the LCA from pre-computed CSVs with no COMSOL at all.

If both `design_space` and `sweep` are present, the live design-space mode wins.

Downstream, every mode produces the same `inventory` dict, which the generic
lca-compute (importing run.lci_model, e.g. lci-model-bioplastic) turns into
per-FU inventory + LCIA + CE.

Usage
-----
    # Live design-space sweep (needs COMSOL + the models + the Brightway project):
    python sces-comsol-connector.py bioplastic-example.json --schema schema-comsol.json

    # Offline plumbing check of the sweep (no COMSOL, no LCA; canned CSV values):
    python sces-comsol-connector.py bioplastic-example.json --self-test
"""

from __future__ import annotations

import argparse
import importlib.util
import itertools
import json
import logging
import os
import re
import subprocess
import sys
import time
from datetime import datetime

from jsonschema import Draft202012Validator   # hard dependency: schema validation is mandatory

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
log = logging.getLogger("sces-comsol-connector")

DEFAULT_SCHEMA = "schema-comsol.json"

# A number inside a COMSOL CSV field (handles 1.23, .5, -3, 1.2e-4, and a unit
# suffix like '6.5[kg/h]' -> grabs the 6.5).
_NUMBER_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


class SCESConnectorError(Exception):
    """Raised for any expected, user-facing connector failure."""


# ---------------------------------------------------------------------------
# 1. Instance load + schema validation  (identical to the Aspen connector)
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
    the connector's default schema found next to the instance or this script."""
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
    """Validate the instance against its JSON Schema (MANDATORY)."""
    if not os.path.isfile(schema_path):
        raise SCESConnectorError(f"Schema file not found: {schema_path}")
    with open(schema_path, "r", encoding="utf-8") as fh:
        schema = json.load(fh)
    errors = sorted(Draft202012Validator(schema).iter_errors(instance),
                    key=lambda e: list(e.path))
    if errors:
        lines = ["  - " + (" / ".join(str(p) for p in e.path) or "<root>") + f": {e.message}"
                 for e in errors]
        raise SCESConnectorError("Instance does not match schema:\n" + "\n".join(lines))
    log.info("Instance validates against %s", os.path.basename(schema_path))


# ---------------------------------------------------------------------------
# 2. COMSOL session wrapper (real comsolbatch, NO LiveLink) — SINGLE RUN only
# ---------------------------------------------------------------------------
class ComsolSession:
    """Drives a COMSOL model in BATCH mode, mirroring the manual command:
        comsolbatch.exe -inputfile <model> -job <job>
                        -pname <names> -plist "<v[u],...>" <extra_args>
                        -batchlog <log>
    One run() == one comsolbatch process == one parameter set. The model's own
    Export node writes the CSV at comsol_run.result_csv, which run() then reads."""

    def __init__(self, model_file, run_cfg, unit_map):
        self.model_file = model_file
        self.exe = run_cfg["exe"]
        self.job = run_cfg["job"]
        self.result_csv = run_cfg["result_csv"]
        self.extra_args = list(run_cfg.get("extra_args", []) or [])
        self.timeout_s = run_cfg.get("timeout_s")
        self.unit_map = dict(unit_map or {})     # comsol_param -> unit token
        self.params = {}                         # comsol_param -> numeric value (ordered)
        self._csv = None                         # list[float] of the exported row
        for p in (self.exe, self.model_file):
            if not os.path.isfile(p):
                raise SCESConnectorError(f"COMSOL path not found: {p}")

    def set_param(self, comsol_param, value):
        """Queue a model parameter to pass on the next run (-pname/-plist)."""
        self.params[comsol_param] = value

    def _plist(self):
        """Build the -plist token 'v1[u1],v2[u2]' in the order params were set."""
        parts = []
        for name, value in self.params.items():
            unit = str(self.unit_map.get(name, "")).strip()
            parts.append(f"{value}[{unit}]" if unit else f"{value}")
        return ",".join(parts)

    def run(self):
        """Run comsolbatch once with the queued params, wait for the CSV, read it."""
        if not self.params:
            raise SCESConnectorError("No COMSOL parameters set before run().")
        # delete a stale CSV so we never read the previous case's result
        try:
            if os.path.isfile(self.result_csv):
                os.remove(self.result_csv)
        except OSError:
            pass
        log_file = os.path.join(os.path.dirname(self.result_csv) or ".",
                                f"batch_{self.job}.log")
        args = [self.exe, "-inputfile", self.model_file, "-job", self.job,
                "-pname", ",".join(self.params.keys()), "-plist", self._plist(),
                *self.extra_args, "-batchlog", log_file]
        log.info("comsolbatch -pname %s -plist %s",
                 ",".join(self.params.keys()), self._plist())
        try:
            proc = subprocess.run(args, capture_output=True, text=True,
                                  timeout=self.timeout_s)
        except subprocess.TimeoutExpired as exc:
            raise SCESConnectorError(
                f"COMSOL run exceeded timeout_s={self.timeout_s}s.") from exc
        if proc.returncode != 0:
            raise SCESConnectorError(
                "comsolbatch returned code {}.\n{}".format(
                    proc.returncode, (proc.stdout or "") + (proc.stderr or "")))
        # comsolbatch can return before the Export node has flushed the CSV
        self._csv = self._wait_and_read_csv()

    def _wait_and_read_csv(self, attempts=30, pause_s=1.0):
        for _ in range(attempts):
            if os.path.isfile(self.result_csv) and os.path.getsize(self.result_csv) > 0:
                return _parse_comsol_csv(self.result_csv)
            time.sleep(pause_s)
        raise SCESConnectorError(
            "COMSOL result CSV not found / empty after the run: {}".format(self.result_csv))

    def read_column(self, col):
        """Return the value in 1-based CSV column `col` of the exported row.
        Fail LOUDLY if the column is missing (a wrong csv_column in the instance),
        like the Aspen connector raises on a missing node path."""
        if self._csv is None:
            raise SCESConnectorError("read_column called before run().")
        if col < 1 or col > len(self._csv):
            raise SCESConnectorError(
                "CSV column {} out of range (the exported row has {} column(s)): "
                "check csv_column in the instance.".format(col, len(self._csv)))
        return _reject_nan(self._csv[col - 1], "CSV column {}".format(col))

    def close(self):
        pass   # batch process already exited; nothing persistent to close


def _reject_nan(val, where):
    """Return val as a float, but FAIL LOUDLY on NaN. A non-numeric COMSOL CSV
    cell parses to NaN (finding 3.3); treating that as a valid 0/ok silently
    corrupts the result, so a NaN here is a hard error instead."""
    v = float(val)
    if v != v:   # NaN
        raise SCESConnectorError(
            "Non-numeric / NaN value for {}: a COMSOL CSV cell did not parse as a "
            "number (check the export's format and delimiter - e.g. a decimal comma "
            "or ';' separator). Refusing to treat NaN as a valid value.".format(where))
    return v


def _parse_comsol_csv(path):
    """Read the FIRST data line of a COMSOL-exported CSV (skipping '%' comment and
    blank lines) and return its numeric fields as a list of floats. Used by the
    single-run path, where the CSV holds exactly one row."""
    headers, rows = _parse_comsol_table(path)
    if not rows:
        raise SCESConnectorError(f"No data row found in COMSOL CSV: {path}")
    return rows[0]


def _parse_comsol_table(path):
    """Read a COMSOL-exported CSV as a TABLE: return (headers, rows).
    - headers: the column names from the LAST '%'-comment line before the data
      (COMSOL writes the column titles there), or [] if none.
    - rows:   a list of rows, each a list[float] of the numeric fields.
    Works for a single-row export (single run) AND a multi-row sweep export."""
    headers, rows, header_line = [], [], ""
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            if s.startswith("%"):
                if not rows:                    # keep updating until first data row
                    header_line = s.lstrip("%").strip()
                continue
            fields = [f.strip().strip('"') for f in s.split(",")]
            vals = []
            for f in fields:
                m = _NUMBER_RE.search(f)
                vals.append(float(m.group(0)) if m else float("nan"))
            rows.append(vals)
    if header_line:
        headers = [h.strip() for h in header_line.split(",")]
    return headers, rows


def _resolve_col(headers, spec):
    """Resolve a 1-based column index for an output/param/report spec.
    Prefer 'csv_header' (match by column NAME, robust to column re-ordering in a
    wide sweep CSV); fall back to 'csv_column' (index). Returns None if neither
    is usable (the caller may then use a 'default')."""
    name = spec.get("csv_header")
    if name:
        for i, h in enumerate(headers, 1):
            if h.strip().lower() == str(name).strip().lower():
                return i
        raise SCESConnectorError(
            "CSV column header '{}' not found. Headers present: {}".format(name, headers))
    if spec.get("csv_column"):
        return int(spec["csv_column"])
    return None


_MASS_UNITS = {"tonne": 1000.0, "t": 1000.0, "kg": 1.0, "kilogram": 1.0,
               "g": 0.001, "gram": 0.001}


def _fu_kg(fu):
    """Functional-unit mass in kg, from the result metadata functional_unit
    {amount, unit}. Used to turn specific energies (kWh/kg) into per-FU kWh."""
    try:
        return float(fu.get("amount", 1.0)) * _MASS_UNITS.get(
            str(fu.get("unit", "kg")).strip().lower(), 1.0)
    except (TypeError, ValueError, AttributeError):
        return 1.0


# ---------------------------------------------------------------------------
# 3. Set params / read outputs / build inventory  (SINGLE-RUN, session-based)
# ---------------------------------------------------------------------------
def set_inputs(session, comsol_inputs):
    """Queue each comsol_input as a model parameter (used as-is; COMSOL inputs are
    setpoints, never divided). Bounds are enforced like the Aspen connector."""
    for inp in comsol_inputs:
        name, param, value = inp["name"], inp["comsol_param"], inp["value"]
        if "min" in inp and value < inp["min"]:
            raise SCESConnectorError(f"Input '{name}' = {value} below min {inp['min']}.")
        if "max" in inp and value > inp["max"]:
            raise SCESConnectorError(f"Input '{name}' = {value} above max {inp['max']}.")
        if "allowed" in inp and value not in inp["allowed"]:
            raise SCESConnectorError(f"Input '{name}' = {value} not in allowed {inp['allowed']}.")
        session.set_param(param, value)
    log.info("Queued %d COMSOL parameter(s).", len(comsol_inputs))


def build_inventory(session, comsol_outputs):
    """Read every comsol_output from the exported CSV row (by column), grouping
    (summing) entries that share a flow. Returns {flow: {value,unit,direction,csv_column}}
    including '__basis__'. All per-FU normalisation happens in the pilot LCI model."""
    inv = {}
    for out in comsol_outputs:
        flow = out["flow"]
        val = session.read_column(out["csv_column"])
        val = 0.0 if val is None else float(val)
        if flow in inv:
            inv[flow]["value"] += val
        else:
            inv[flow] = {"value": val, "unit": out.get("unit"),
                         "direction": out.get("direction"),
                         "csv_column": out["csv_column"]}
    if "__basis__" not in inv:
        raise SCESConnectorError("No '__basis__' output found - cannot define the production basis.")
    if inv["__basis__"]["value"] <= 0:
        raise SCESConnectorError(f"Production basis is {inv['__basis__']['value']} (must be > 0).")
    log.info("Built inventory: %d flow(s); basis = %.4f %s.",
             len(inv), inv["__basis__"]["value"], inv["__basis__"].get("unit", ""))
    return inv


# ---------------------------------------------------------------------------
# 4. Build inventory / params / report columns FROM A CSV ROW  (SWEEP path)
# ---------------------------------------------------------------------------
def _inventory_from_row(headers, row, comsol_outputs):
    """Build the same inventory dict as build_inventory(), but from one row of a
    multi-row sweep CSV. Columns resolved by header name (preferred) or index."""
    inv = {}
    for out in comsol_outputs:
        col = _resolve_col(headers, out)
        if col is None or col > len(row):
            raise SCESConnectorError(
                "Output '{}' column unresolved or out of range (row has {} column(s)).".format(
                    out["flow"], len(row)))
        val = _reject_nan(row[col - 1], "output '{}'".format(out["flow"]))
        flow = out["flow"]
        if flow in inv:
            inv[flow]["value"] += val
        else:
            inv[flow] = {"value": val, "unit": out.get("unit"),
                         "direction": out.get("direction"), "csv_column": col}
    if "__basis__" not in inv:
        raise SCESConnectorError("Row has no '__basis__' column.")
    if inv["__basis__"]["value"] <= 0:
        raise SCESConnectorError(f"Row production basis is {inv['__basis__']['value']} (must be > 0).")
    return inv


def _params_from_row(headers, row, sweep_cfg):
    """Read the swept parameter columns for this row (speed, DT_heat, ...). A param
    with no resolvable column but a 'default' takes the default (e.g. DT_heat absent
    from a CSV that only swept speed)."""
    params = {}
    for p in sweep_cfg.get("param_columns", []):
        col = _resolve_col(headers, p)
        if col is not None and col <= len(row):
            params[p["name"]] = row[col - 1]
        elif "default" in p:
            params[p["name"]] = p["default"]
    return params


def _report_from_row(items, basis, params, flows, headers, row):
    """Compute the optional report_outputs for one sweep row. Context exposes
    'basis', the swept parameters, the flows, and earlier report items. A report
    item is EITHER read from the CSV (csv_header / csv_column) OR a formula
    ('expression'); CSV items are read first so expressions can reference them."""
    ctx = {"basis": basis}
    for src in (params, flows):
        for k, v in (src or {}).items():
            if isinstance(v, (int, float)):
                ctx[k] = v
    out = {}
    for it in (items or []):
        if it.get("csv_header") or it.get("csv_column"):
            col = _resolve_col(headers, it)
            if col is not None and col <= len(row):
                out[it["name"]] = row[col - 1]
                ctx[it["name"]] = row[col - 1]
    for it in (items or []):
        if "expression" in it and it["name"] not in out:
            v = _eval_formula(it["expression"], ctx)
            out[it["name"]] = v
            ctx[it["name"]] = v
    return out


def _eval_formula(formula, variables):
    """Evaluate a small arithmetic formula over `variables` ONLY (no builtins)."""
    allowed = {k: v for k, v in variables.items() if isinstance(v, (int, float))}
    try:
        return float(eval(formula, {"__builtins__": {}}, allowed))  # noqa: S307
    except Exception as exc:  # noqa: BLE001
        raise SCESConnectorError(
            "Could not evaluate formula '{}' with {}: {}".format(formula, list(allowed), exc))


# ---------------------------------------------------------------------------
# 5. Call the LCA entry (generic lca-compute, which imports the pilot LCI model)
# ---------------------------------------------------------------------------
def load_lca_entry(instance, instance_dir):
    spec_block = instance["lca_script"]
    file_ref = spec_block["file"]
    path = file_ref if os.path.isabs(file_ref) else os.path.join(instance_dir, file_ref)
    if not os.path.isfile(path):
        raise SCESConnectorError(f"LCA script not found: {path}")
    if instance_dir not in sys.path:
        sys.path.insert(0, instance_dir)
    entry_name = spec_block.get("entry_function", "run")
    spec = importlib.util.spec_from_file_location("sces_lca_entry", path)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001
        raise SCESConnectorError(
            f"Failed to import LCA script {os.path.basename(path)}: {exc}") from exc
    if not hasattr(module, entry_name):
        raise SCESConnectorError(
            f"LCA script {os.path.basename(path)} has no '{entry_name}(inventory, "
            "scenario=None, meta=None)' entry function.")
    return getattr(module, entry_name)


def _build_meta(instance):
    """Assemble the meta dict handed to the LCA entry. A COMSOL result must still be
    tied to a production batch for the DPP (finding 3.4), so an OPTIONAL top-level
    'batch' block in the instance ({'batch_id': ..., 'month': ...}) is read here and
    carried through. When absent, batch_id/month stay None (unchanged behaviour).
    NOTE: schema-comsol.json must allow this 'batch' block for an instance to carry it."""
    batch = instance.get("batch", {}) or {}
    return {
        "pilot": instance.get("pilot"),                   # real pilot label -> result header
        "run": instance["run"],
        "ce_indicators": instance.get("ce_indicators", []),
        "fair": instance.get("fair", {}),
        "provenance": instance.get("provenance", {}),     # who filled the instance -> result header
        "batch": batch,
        "batch_id": batch.get("batch_id"),
        "month": batch.get("month"),
    }


def _unit_map(comsol_inputs):
    """comsol_param -> unit token, so lookups/derived that target a parameter also
    get its unit on the command line."""
    return {inp["comsol_param"]: inp.get("unit", "") for inp in comsol_inputs}


def _declared_unit_map(instance):
    """comsol_param -> unit token for EVERY parameter the connector may set, plus the
    set of parameters whose unit is explicitly DECLARED. A unit is declared either by
    listing the comsol_param in comsol_inputs (its 'unit', '' = dimensionless) or by a
    'unit' key on a design_space parameter/lookup/derived element."""
    unit_map, declared = {}, set()
    for inp in instance.get("comsol_inputs", []):
        cp = inp["comsol_param"]
        unit_map[cp] = inp.get("unit", "")
        declared.add(cp)                       # listed in comsol_inputs -> unit is known
    design = instance.get("design_space", {}) or {}
    for group in ("parameters", "lookup", "derived"):
        for el in design.get(group, []) or []:
            cp = el.get("comsol_param")
            if cp and "unit" in el:            # explicit unit on the design_space element
                unit_map[cp] = el["unit"]
                declared.add(cp)
    return unit_map, declared


def _design_space_params_set(instance):
    """Every comsol_param the design_space will actually set (direct parameters,
    lookups and deriveds that carry a comsol_param)."""
    design = instance.get("design_space", {}) or {}
    params = set()
    for p in design.get("parameters", []) or []:
        if p.get("comsol_param"):
            params.add(p["comsol_param"])
    for lk in design.get("lookup", []) or []:
        if lk.get("comsol_param"):
            params.add(lk["comsol_param"])
    for d in design.get("derived", []) or []:
        if d.get("comsol_param"):
            params.add(d["comsol_param"])
    return params


def _checked_unit_map(instance):
    """Return the merged comsol_param -> unit map, after REFUSING to run if any
    design-space parameter the connector will set has no declared unit (finding 3.5):
    a dropped unit token makes COMSOL silently read the value in SI base units. Declare
    the unit by listing the comsol_param in comsol_inputs, or by adding a 'unit' to its
    design_space element (use unit:'' for a dimensionless parameter)."""
    unit_map, declared = _declared_unit_map(instance)
    missing = sorted(p for p in _design_space_params_set(instance) if p not in declared)
    if missing:
        raise SCESConnectorError(
            "Design-space parameter(s) with no declared unit: {}. COMSOL would read "
            "these in SI base units. Declare each unit by listing the comsol_param in "
            "comsol_inputs, or add a 'unit' to its design_space element "
            "(use unit:'' for a dimensionless parameter).".format(", ".join(missing)))
    return unit_map


def _label_map(comsol_inputs):
    """comsol handle/param -> pretty column header for the sweep output. Uses the
    input's 'label', else 'name (unit)', else 'name'."""
    m = {}
    for inp in comsol_inputs:
        label = inp.get("label") or (
            f"{inp['name']} ({inp['unit']})" if inp.get("unit") else inp["name"])
        m[inp["name"]] = label
        m[inp["comsol_param"]] = label
    return m


# ---------------------------------------------------------------------------
# 6. Orchestration + output
# ---------------------------------------------------------------------------
def _flatten(result):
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


# ---------------------------------------------------------------------------
# 6b. Multi-model support (viscous-dissipation split: one flow per source file)
# ---------------------------------------------------------------------------
# A COMSOL pilot can read different flows from different model files. For
# the bioplastic producer pilot the paper takes the throughput and the mechanical energy from the
# viscous-dissipation-ON model and the heater energy from the OFF model. Each
# model file (single run) or sweep CSV (design-space) is a named "source"; each
# comsol_output may carry a 'source' naming where it is read from. With no
# sources configured the behaviour is exactly the single-file one (backward
# compatible).

def _sources_single(instance):
    """{source_name: {model_file, result_csv}} for a single run. If the optional
    top-level 'comsol_models' map is absent, one implicit source from the legacy
    comsol_model_file + comsol_run.result_csv (unchanged behaviour)."""
    base_csv = (instance.get("comsol_run", {}) or {}).get("result_csv")
    models = instance.get("comsol_models")
    if models:
        out = {}
        for name, cfg in models.items():
            out[name] = {"model_file": cfg["model_file"],
                         "result_csv": cfg.get("result_csv", base_csv)}
        return out
    return {"__default__": {"model_file": instance.get("comsol_model_file"),
                            "result_csv": base_csv}}


def _sweep_sources(instance):
    """{source_name: csv_ref} for a sweep. If sweep.sources is absent, one
    implicit source from sweep.source_csv (unchanged behaviour)."""
    sweep = instance.get("sweep", {}) or {}
    srcs = sweep.get("sources")
    if srcs:
        return dict(srcs)
    single = sweep.get("source_csv") or (instance.get("comsol_run", {}) or {}).get("result_csv")
    return {"__default__": single}


def _output_source(out, available, default_source):
    """Which source a comsol_output is read from. Uses out['source'], else the
    instance 'default_source', else the only source when there is just one."""
    s = out.get("source") or default_source
    if s is None:
        if len(available) == 1:
            return next(iter(available))
        raise SCESConnectorError(
            "Output '{}' needs a 'source' (one of {}) because several models/CSVs "
            "are configured; set its 'source' or a top-level 'default_source'.".format(
                out["flow"], sorted(available)))
    if s not in available:
        raise SCESConnectorError(
            "Output '{}' source '{}' is not configured (have {}).".format(
                out["flow"], s, sorted(available)))
    return s


def _build_inventory_multi(sessions, comsol_outputs, src_of):
    """SINGLE-RUN inventory: read each output from the session of its source file
    (by 1-based csv_column), summing entries that share a flow."""
    inv = {}
    for out in comsol_outputs:
        src = src_of[id(out)]
        val = sessions[src].read_column(out["csv_column"])
        val = 0.0 if val is None else float(val)
        flow = out["flow"]
        if flow in inv:
            inv[flow]["value"] += val
        else:
            inv[flow] = {"value": val, "unit": out.get("unit"),
                         "direction": out.get("direction"),
                         "csv_column": out["csv_column"], "source": src}
    if "__basis__" not in inv:
        raise SCESConnectorError("No '__basis__' output found - cannot define the production basis.")
    if inv["__basis__"]["value"] <= 0:
        raise SCESConnectorError(f"Production basis is {inv['__basis__']['value']} (must be > 0).")
    log.info("Built inventory: %d flow(s); basis = %.4f %s.",
             len(inv), inv["__basis__"]["value"], inv["__basis__"].get("unit", ""))
    return inv


def _param_key(headers, row, param_columns):
    """A hashable key of the swept-parameter values for one row, used to match the
    same design point across sources when sweep.join == 'param'. A parameter with
    no resolvable column but a 'default' contributes its default."""
    parts = []
    for p in param_columns:
        col = _resolve_col(headers, p)
        if col is not None and col <= len(row):
            parts.append(round(float(row[col - 1]), 6))
        elif "default" in p:
            parts.append(round(float(p["default"]), 6))
        else:
            parts.append(None)
    return tuple(parts)


def _inventory_from_point(point_rows, tables, comsol_outputs, src_of):
    """SWEEP inventory for one design point: read each output from its source's
    matched row (by header name or column index), summing shared flows."""
    inv = {}
    for out in comsol_outputs:
        src = src_of[id(out)]
        headers = tables[src][0]
        row = point_rows[src]
        col = _resolve_col(headers, out)
        if col is None or col > len(row):
            raise SCESConnectorError(
                "Output '{}' column unresolved or out of range in source '{}' "
                "(row has {} column(s)).".format(out["flow"], src, len(row)))
        val = _reject_nan(row[col - 1], "output '{}' in source '{}'".format(out["flow"], src))
        flow = out["flow"]
        if flow in inv:
            inv[flow]["value"] += val
        else:
            inv[flow] = {"value": val, "unit": out.get("unit"),
                         "direction": out.get("direction"), "csv_column": col, "source": src}
    if "__basis__" not in inv:
        raise SCESConnectorError("Point has no '__basis__' column.")
    if inv["__basis__"]["value"] <= 0:
        raise SCESConnectorError(f"Point production basis is {inv['__basis__']['value']} (must be > 0).")
    return inv


# ---------------------------------------------------------------------------
# 6c. Live design-space sweep helpers (drive COMSOL per grid point)
# ---------------------------------------------------------------------------
def _expand_points(parameters):
    """Full-factorial grid over the swept parameters. Returns a list of dicts,
    one per point, keyed by parameter name (e.g. {'speed': 120, 'DT_heat': -15})."""
    names = [p["parameter"] for p in parameters]
    value_lists = [p["values"] for p in parameters]
    return [dict(zip(names, combo)) for combo in itertools.product(*value_lists)]


def _apply_point_comsol(session, design, point):
    """Queue the COMSOL parameters for one design point, in order:
       1. direct swept parameters (those carrying a comsol_param),
       2. lookups (parameter == value -> set comsol_param to target),
       3. derived parameters (formula over the point's swept values).
    Mirrors the Aspen connector's _apply_point. NOTE: design_space.model
    (model-file switching) is NOT used here — in the multi-source live run each
    source already has its own model file via comsol_models."""
    for p in design.get("parameters", []):
        if "comsol_param" in p and p["parameter"] in point:
            session.set_param(p["comsol_param"], point[p["parameter"]])
    for lk in design.get("lookup", []):
        if point.get(lk["parameter"]) == lk["value"]:
            session.set_param(lk["comsol_param"], lk["target"])
    for d in design.get("derived", []):
        session.set_param(d["comsol_param"], _eval_formula(d["formula"], point))


def _report_live(items, basis, params, flows, sessions, basis_src):
    """Compute report_outputs for one LIVE design point. Expressions evaluate over
    'basis', the swept parameters, the flows and any earlier item; a csv_column
    item is read from the basis source's exported row. (csv_header is not usable
    live — there is no multi-row header table — so live report items should use
    'expression' or 'csv_column'.)"""
    ctx = {"basis": basis}
    for src in (params, flows):
        for k, v in (src or {}).items():
            if isinstance(v, (int, float)):
                ctx[k] = v
    out = {}
    for it in (items or []):
        if it.get("csv_column"):
            val = sessions[basis_src].read_column(int(it["csv_column"]))
            out[it["name"]] = val
            ctx[it["name"]] = val
    for it in (items or []):
        if "expression" in it and it["name"] not in out:
            v = _eval_formula(it["expression"], ctx)
            out[it["name"]] = v
            ctx[it["name"]] = v
    return out


def _run_design_space_live(instance, instance_dir, inventory_only, out_prefix, comsol_factory):
    """LIVE DESIGN-SPACE SWEEP — expand the parameter grid and drive COMSOL for
    every point: run comsolbatch once per model source, read each exported CSV,
    build the inventory, run the LCA, record a row. One Excel + JSON for the whole
    grid. Continue-on-failure so one bad point never kills the run."""
    pilot = instance.get("pilot", "pilot")
    design = instance["design_space"]
    base_inputs = instance["comsol_inputs"]
    outputs = instance["comsol_outputs"]
    report_items = instance.get("report_outputs", [])
    # Merged unit map (comsol_inputs + design_space-declared units); refuses the run
    # if any swept parameter has no declared unit, instead of silently dropping it.
    unit_map = _checked_unit_map(instance)

    sources = _sources_single(instance)              # {name: {model_file, result_csv}}
    default_source = instance.get("default_source")
    src_of = {id(o): _output_source(o, sources, default_source) for o in outputs}
    needed = sorted({src_of[id(o)] for o in outputs})
    basis_out = next((o for o in outputs if o["flow"] == "__basis__"), None)
    if basis_out is None:
        raise SCESConnectorError("No '__basis__' output defined.")
    basis_src = src_of[id(basis_out)]

    points = _expand_points(design.get("parameters", []))
    if not points:
        raise SCESConnectorError("design_space has no parameters to sweep.")
    log.info("%s: live design-space sweep, %d point(s) over %d model source(s) [%s]. "
             "comsolbatch per point per source; continue-on-failure.",
             pilot, len(points), len(needed), ", ".join(needed))

    label_map = _label_map(base_inputs)
    for p in design.get("parameters", []):
        label_map.setdefault(p["parameter"], p["parameter"])

    entry = None if inventory_only else load_lca_entry(instance, instance_dir)

    out_rows, results, failures = [], [], []
    for idx, point in enumerate(points, 1):
        tag = "; ".join(f"{k}={v}" for k, v in point.items())
        log.info("[%d/%d] %s", idx, len(points), tag)
        sessions = {}
        try:
            for name in needed:                      # one comsolbatch per source file
                s = sources[name]
                run_cfg = dict(instance.get("comsol_run", {}) or {})
                run_cfg["result_csv"] = s["result_csv"]
                session = comsol_factory(s["model_file"], run_cfg, unit_map)
                set_inputs(session, base_inputs)             # baseline parameters
                _apply_point_comsol(session, design, point)  # override with this point
                session.run()
                sessions[name] = session
            inv = _build_inventory_multi(sessions, outputs, src_of)
            basis = inv["__basis__"]["value"]
            flows = {f: e["value"] for f, e in inv.items()}
            report_vals = _report_live(report_items, basis, point, flows, sessions, basis_src)
        except Exception as exc:  # noqa: BLE001 - one bad point must not kill the sweep
            log.error("[%d/%d] FAILED (%s): %s", idx, len(points), tag, exc)
            failures.append({"point": point, "error": str(exc)})
            for s in sessions.values():
                try:
                    s.close()
                except Exception:  # noqa: BLE001
                    pass
            continue
        for s in sessions.values():
            try:
                s.close()
            except Exception:  # noqa: BLE001
                pass

        if inventory_only:
            print(f"\n=== {pilot} point {idx} ({tag}) basis={basis:.4f} ===")
            for f, e in inv.items():
                print(f"   {f:<14s} {e['value']:>14.6f} {e.get('unit') or ''} @ {e.get('source', '')}")
            results.append({"point": point, "basis": basis, "report": report_vals})
            continue

        try:
            meta = _build_meta(instance)
            result = entry(inv, scenario=None, meta=meta)
            results.append(result)
            out_rows.append(_sweep_row(idx, point, report_vals, result, label_map))
        except Exception as exc:  # noqa: BLE001
            log.error("[%d/%d] LCA FAILED (%s): %s", idx, len(points), tag, exc)
            failures.append({"point": point, "error": str(exc)})
            continue

    log.info("Sweep done: %d ok, %d failed, of %d point(s).",
             len(out_rows) if not inventory_only else len(results), len(failures), len(points))
    if failures:
        log.warning("Failed points: %s", json.dumps(failures, default=str))

    if inventory_only:
        return {"points": results, "failures": failures}

    _save_sweep(out_rows, results, failures, pilot, instance_dir, out_prefix,
                method=instance["run"].get("lcia_method", ""))
    return {"rows": out_rows, "results": results, "failures": failures}


def run_connector(instance_path, schema_path=None, inventory_only=False,
                  out_prefix=None, comsol_factory=ComsolSession):
    instance_dir = os.path.dirname(os.path.abspath(instance_path))
    instance = load_instance(instance_path)
    validate_instance(instance, _resolve_schema(schema_path, instance_dir))

    # Mode selection:
    #  * a non-empty `design_space`  -> LIVE sweep: drive COMSOL per grid point.
    #  * a `sweep` block (CSVs ready) -> read the CSV(s), LCA per row (no COMSOL).
    #  * neither                      -> single live COMSOL run.
    # If both design_space and sweep are present, the live design-space wins.
    if (instance.get("design_space") or {}).get("parameters"):
        return _run_design_space_live(instance, instance_dir, inventory_only=inventory_only,
                                      out_prefix=out_prefix, comsol_factory=comsol_factory)
    if instance.get("sweep"):
        return _run_sweep_from_csv(instance, instance_dir, inventory_only=inventory_only,
                                   out_prefix=out_prefix)
    return _run_single(instance, instance_dir, inventory_only=inventory_only,
                       out_prefix=out_prefix, comsol_factory=comsol_factory)


def _run_single(instance, instance_dir, inventory_only, out_prefix, comsol_factory):
    """SINGLE RUN — run each required COMSOL model file once with the comsol_inputs
    values (live comsolbatch) and read each flow from the file bound to its source.
    With no 'comsol_models' map this is one file, exactly as before."""
    pilot = instance.get("pilot", "pilot")
    unit_map = _unit_map(instance["comsol_inputs"])
    sources = _sources_single(instance)
    default_source = instance.get("default_source")
    outputs = instance["comsol_outputs"]
    src_of = {id(o): _output_source(o, sources, default_source) for o in outputs}
    needed = sorted({src_of[id(o)] for o in outputs})
    log.info("%s: single COMSOL run over %d model file(s): %s. FU is in the pilot "
             "LCI model (run.lci_model).", pilot, len(needed), ", ".join(needed))

    sessions = {}
    try:
        for name in needed:
            s = sources[name]
            run_cfg = dict(instance.get("comsol_run", {}) or {})
            run_cfg["result_csv"] = s["result_csv"]
            session = comsol_factory(s["model_file"], run_cfg, unit_map)
            set_inputs(session, instance["comsol_inputs"])
            session.run()
            sessions[name] = session
        inventory = _build_inventory_multi(sessions, outputs, src_of)
    finally:
        for s in sessions.values():
            try:
                s.close()
            except Exception:  # noqa: BLE001
                pass

    if inventory_only:
        print(f"\n=== {pilot} raw inventory (COMSOL units) ===")
        basis = inventory["__basis__"]["value"]
        for flow, e in sorted(inventory.items()):
            print(f"  {flow:<16s} {e['value']:>14.6f} {str(e.get('unit') or ''):<8s} "
                  f"[col {e['csv_column']} @ {e.get('source', '')}]")
        print(f"  (basis = {basis:.4f})")
        return inventory

    entry = load_lca_entry(instance, instance_dir)
    meta = _build_meta(instance)
    log.info("Calling %s ...", instance["lca_script"]["file"])
    try:
        result = entry(inventory, scenario=None, meta=meta)
    except Exception as exc:  # noqa: BLE001
        raise SCESConnectorError(f"LCA script failed: {exc}") from exc

    row = {"pilot": pilot, "scenario": None}
    row.update(_flatten(result))
    _save_results([{"_row": row, "_result": result}], pilot, instance_dir, out_prefix)
    return result


def _run_sweep_from_csv(instance, instance_dir, inventory_only, out_prefix):
    """DESIGN-SPACE SWEEP — the COMSOL side already ran the whole grid and exported
    the multi-row CSV(s). Here we LCA every design point and write the
    results Excel. NO COMSOL is launched.

    One source (sweep.source_csv): every flow is read from that one CSV, exactly as
    before. Several sources (sweep.sources: {name: csv}): each flow is read from the
    CSV bound to its source, and the same design point is matched across sources
    either by row position (default, sweep.join='position') or by swept-parameter
    value (sweep.join='param', needs a CSV column for every swept parameter). This
    is what the bioplastic viscous-dissipation split uses: __basis__ and elec_mech
    from the VD-on CSV, heat_thermal from the VD-off CSV. Bad points are logged and
    skipped so one odd point never kills the batch."""
    pilot = instance.get("pilot", "pilot")
    sweep = instance["sweep"]
    comsol_outputs = instance["comsol_outputs"]

    # ---- resolve and parse every source CSV ----
    sources = _sweep_sources(instance)
    tables = {}   # name -> (headers, rows, basename)
    for name, csv_ref in sources.items():
        if not csv_ref:
            raise SCESConnectorError(f"Sweep source '{name}' has no CSV path.")
        csv_path = csv_ref if os.path.isabs(csv_ref) else os.path.join(instance_dir, csv_ref)
        if not os.path.isfile(csv_path):
            raise SCESConnectorError(
                "Sweep CSV for source '{}' not found: {}".format(name, csv_path))
        headers, rows = _parse_comsol_table(csv_path)
        if not rows:
            raise SCESConnectorError(f"Sweep CSV '{csv_path}' has no data rows.")
        tables[name] = (headers, rows, os.path.basename(csv_path))

    default_source = instance.get("default_source")
    src_of = {id(o): _output_source(o, tables, default_source) for o in comsol_outputs}
    basis_out = next((o for o in comsol_outputs if o["flow"] == "__basis__"), None)
    if basis_out is None:
        raise SCESConnectorError("No '__basis__' output defined.")
    basis_src = src_of[id(basis_out)]
    bheaders, brows, _bname = tables[basis_src]
    npoints = len(brows)

    log.info("%s: design-space sweep over %d source(s) [%s] — %d point(s). "
             "LCA per point (no COMSOL launched).",
             pilot, len(tables),
             ", ".join(f"{n}:{t[2]}" for n, t in tables.items()), npoints)

    # ---- how the same design point is matched across sources ----
    join = str(sweep.get("join", "position")).strip().lower()
    param_cols = sweep.get("param_columns", [])
    indices = {}
    if join == "param":
        for name, (headers, rows, _) in tables.items():
            indices[name] = {_param_key(headers, r, param_cols): r for r in rows}
    else:
        counts = {n: len(t[1]) for n, t in tables.items()}
        if len(set(counts.values())) != 1:
            raise SCESConnectorError(
                "Positional join needs the same number of rows in every source, got "
                "{}. Export the sweeps with identical points in the same order, or set "
                "sweep.join='param' with a CSV column for every swept parameter.".format(counts))

    label_map = _label_map(instance["comsol_inputs"])
    for p in param_cols:
        label_map[p["name"]] = p.get("label", p["name"])

    entry = None
    if not inventory_only:
        entry = load_lca_entry(instance, instance_dir)

    out_rows, results, failures = [], [], []
    for i in range(npoints):
        try:
            brow = brows[i]
            # match this point's row in every source
            point = {}
            if join == "param":
                key = _param_key(bheaders, brow, param_cols)
                for name in tables:
                    r = indices[name].get(key)
                    if r is None:
                        raise SCESConnectorError(
                            "No row matching swept parameters {} in source '{}'.".format(key, name))
                    point[name] = r
            else:
                for name, (headers, rows, _) in tables.items():
                    point[name] = rows[i]

            inv = _inventory_from_point(point, tables, comsol_outputs, src_of)
            params = _params_from_row(bheaders, brow, sweep)
            basis = inv["__basis__"]["value"]

            if inventory_only:
                tag = "; ".join(f"{k}={v}" for k, v in params.items())
                print(f"\n=== {pilot} point {i + 1} ({tag}) basis={basis:.4f} ===")
                for f, e in inv.items():
                    print(f"   {f:<14s} {e['value']:>14.6f} {e.get('unit') or ''} @ {e.get('source', '')}")
                results.append({"point": params, "basis": basis})
                continue

            report_vals = _report_from_row(instance.get("report_outputs", []), basis, params,
                                           {f: e["value"] for f, e in inv.items()}, bheaders, brow)
            meta = _build_meta(instance)
            result = entry(inv, scenario=None, meta=meta)
            results.append(result)
            out_rows.append(_sweep_row(i + 1, params, report_vals, result, label_map))
        except Exception as exc:  # noqa: BLE001 - one bad point must not kill the sweep
            log.error("[%d/%d] point FAILED: %s", i + 1, npoints, exc)
            failures.append({"row": i + 1, "error": str(exc)})
            continue

    log.info("Sweep done: %d ok, %d failed, of %d point(s).",
             len(out_rows) if not inventory_only else len(results), len(failures), npoints)
    if failures:
        log.warning("Failed points: %s", json.dumps(failures, default=str))

    if inventory_only:
        return {"points": results, "failures": failures}

    _save_sweep(out_rows, results, failures, pilot, instance_dir, out_prefix,
                method=instance["run"].get("lcia_method", ""))
    return {"rows": out_rows, "results": results, "failures": failures}


def _sweep_row(idx, params, report_vals, result, label_map):
    """Build one SCES-results row for the design-space sweep, in the final layout:
        Case -> swept parameters (Screw Speed, Temperature Offset) -> report_outputs
        (e.g. per-zone heater temperatures, total specific energy) -> LCIA impacts
        -> ISO 59020 CE indicators (CE:I_EI = energy intensity, CE:I_WI = water
        intensity, which carry the energy/water story).
    Generic — no pilot-specific columns beyond what the instance declares."""
    impacts = result.get("impacts", {}) if isinstance(result, dict) else {}
    ce = result.get("ce", {}) if isinstance(result, dict) else {}
    impact_units = result.get("units", {}).get("impacts", {}) if isinstance(result, dict) else {}
    row = {"Case": idx}
    for k, v in params.items():                       # swept parameters -> pretty header
        row[label_map.get(k, k)] = v
    for k, v in (report_vals or {}).items():          # report_outputs (heater temps, totals, ...)
        row[k] = v
    for k, v in impacts.items():                      # LCIA categories, unit in the header
        u = impact_units.get(k)
        row["{} ({})".format(k, u) if u else k] = v
    for k, v in ce.items():                           # ISO 59020 CE indicators
        row["CE:" + k] = v
    return row


def _save_results(rows, pilot, instance_dir, out_prefix):
    """SINGLE-RUN output: a NEW timestamped JSON + clean vertical Excel (never
    overwrites a previous run)."""
    # microseconds (_%f) so two runs in the SAME second don't overwrite each other
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    prefix = out_prefix or os.path.join(instance_dir, f"{pilot}_SCES_results_{stamp}")
    with open(prefix + ".json", "w", encoding="utf-8") as fh:
        json.dump([r["_result"] for r in rows], fh, indent=2, ensure_ascii=False, default=str)
    log.info("Wrote %s.json", os.path.basename(prefix))
    try:
        _write_results_excel([r["_result"] for r in rows], prefix + ".xlsx", pilot)
        log.info("Wrote %s.xlsx", os.path.basename(prefix))
    except ImportError:
        import pandas as pd
        pd.DataFrame([r["_row"] for r in rows]).to_csv(prefix + ".csv", index=False)
        log.warning("openpyxl not available - wrote CSV instead of Excel.")


def _write_results_excel(results, path, pilot):
    """Three-tab SCES results workbook (D3.3 output format):
      1. Metadata             - the full FAIR header, including the D3.3 fields
                                functional_unit, system_boundary, exclusions and
                                validation_status, plus a Status row.
      2. Environmental impacts- the LCIA categories with their units.
      3. Circularity indicators- the applicable ISO 59020 indicators.
    One value column per result, so a multi-scenario / multi-batch run lands side
    by side. Column labels use the scenario when there is more than one result."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    FONT = "Arial"
    hdr_fill = PatternFill("solid", fgColor="1F4E5F")
    hdr_font = Font(name=FONT, bold=True, color="FFFFFF", size=11)
    sect_fill = PatternFill("solid", fgColor="D9E1E5")
    sect_font = Font(name=FONT, bold=True, size=10, color="1F4E5F")
    base = Font(name=FONT, size=10)
    bold = Font(name=FONT, size=10, bold=True)
    note_font = Font(name=FONT, size=9, italic=True, color="7A7A7A")
    thin = Side(style="thin", color="BBBBBB")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    topa = Alignment(vertical="top")
    wrap = Alignment(wrap_text=True, vertical="top")

    CODE_NAMES = {
        "%REUI": "Reused input share", "%RECI": "Recycled input share",
        "%RENI": "Renewable input share", "LT_IND": "Lifetime index",
        "%REUO": "Reused output share", "%RECO": "Recycled output share",
        "%RENO": "Bio-recirculated output share", "P_REN": "Renewable energy share",
        "%WCS": "Water from circular sources", "%WDQ": "Discharge quality share",
        "R_WRR": "Water reuse ratio", "MP": "Material productivity",
        "RII": "Resource intensity index", "I_EI": "Energy intensity",
        "I_WI": "Water intensity",
    }

    results = list(results or [])
    n = len(results)
    ncol = max(n, 1)

    def meta_of(i):
        return (results[i].get("metadata", {}) or {}) if i < n else {}

    def col_label(j):
        scen = meta_of(j).get("scenario")
        if n > 1 and scen:
            return str(scen)
        return "Value" if n <= 1 else "Value {}".format(j + 1)

    def as_text(v):
        if isinstance(v, (list, tuple)):
            return "; ".join(str(x) for x in v)
        if isinstance(v, dict):
            return "; ".join("{}: {}".format(k, vv) for k, vv in v.items())
        return "" if v is None else v

    def ru_text(m):
        ru = m.get("functional_unit") or {}
        if not ru:
            return ""
        return "{} {} {}".format(ru.get("amount"), ru.get("unit") or "",
                                 ru.get("reference_product") or "").strip()

    wb = openpyxl.Workbook()

    # ---------------- Sheet 1: Metadata ----------------
    ws = wb.create_sheet("Metadata")
    ws.cell(1, 1, "SCES result - FAIR metadata header").font = Font(name=FONT, bold=True, size=13, color="1F4E5F")
    ws.cell(2, 1, "Pilot: {}".format(pilot)).font = note_font
    for j, lab in enumerate(["Field"] + [col_label(j) for j in range(ncol)], 1):
        c = ws.cell(4, j, lab); c.fill = hdr_fill; c.font = hdr_font; c.border = border; c.alignment = wrap

    layout = [
        ("S", "Findable / Interoperable - project identity"),
        ("project", None), ("grant_agreement", None), ("keywords", None),
        ("S", "Interoperable - data nature, tool, version"),
        ("data_type", None), ("validation_status", None), ("tool", None),
        ("tool_version", None), ("tool_reference", None), ("dataset_version", None),
        ("S", "Accessible / Reusable"),
        ("access", None), ("license", None),
        ("S", "Assessment definition"),
        ("functional_unit", "ru"), ("system_boundary", None), ("exclusions", None),
        ("lcia_method", None), ("ecoinvent_version", None), ("system_model", None),
        ("S", "Run / provenance"),
        ("brightway_project", None), ("brightway_versions", None), ("lci_model", None),
        ("batch_id", None), ("status", "status"), ("scenario", None), ("month", None),
        ("provenance", None), ("generated_utc", None),
    ]
    r = 5
    for field, kind in layout:
        if field == "S":
            ws.cell(r, 1, kind)
            ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=ncol + 1)
            for c in range(1, ncol + 2):
                ws.cell(r, c).fill = sect_fill; ws.cell(r, c).border = border
            ws.cell(r, 1).font = sect_font
        else:
            ws.cell(r, 1, field).font = bold
            for j in range(ncol):
                m = meta_of(j)
                if kind == "ru":
                    val = ru_text(m)
                elif kind == "status":
                    val = m.get("status") or "ok"
                else:
                    val = as_text(m.get(field, ""))
                if field == "scenario" and (val == "" or val is None):
                    val = "-"
                cell = ws.cell(r, 2 + j, val); cell.font = base; cell.alignment = wrap
            for c in range(1, ncol + 2):
                ws.cell(r, c).border = border
        r += 1
    ws.column_dimensions["A"].width = 22
    for j in range(ncol):
        ws.column_dimensions[get_column_letter(2 + j)].width = 52
    ws.freeze_panes = "B5"

    # ---------------- Sheet 2: Environmental impacts ----------------
    # pick the first result that actually carries impacts (a skipped batch has none)
    first = next((r for r in results if isinstance(r, dict) and r.get("impacts")),
                 (results[0] if n else {}))
    iu = (first.get("units", {}) or {}).get("impacts", {}) or {}
    method = meta_of(0).get("lcia_method", "")
    wi = wb.create_sheet("Environmental impacts")
    wi.cell(1, 1, "Environmental impacts - {}".format(method or "LCIA")).font = Font(name=FONT, bold=True, size=13, color="1F4E5F")
    wi.cell(2, 1, "Per {}  |  pilot: {}".format(ru_text(meta_of(0)) or "functional unit", pilot)).font = note_font
    for j, lab in enumerate(["Impact category", "Unit"] + [col_label(j) for j in range(ncol)], 1):
        c = wi.cell(4, j, lab); c.fill = hdr_fill; c.font = hdr_font; c.border = border; c.alignment = wrap
    r = 5
    for key in (first.get("impacts", {}) or {}).keys():
        wi.cell(r, 1, key).font = base
        wi.cell(r, 2, iu.get(key)).font = base
        for j in range(ncol):
            v = (results[j].get("impacts", {}) if j < n else {}).get(key)
            c = wi.cell(r, 3 + j, v); c.font = base
            if isinstance(v, (int, float)):
                c.number_format = "0.000E+00"
        for c in range(1, ncol + 3):
            wi.cell(r, c).border = border; wi.cell(r, c).alignment = topa
        r += 1
    wi.column_dimensions["A"].width = 34; wi.column_dimensions["B"].width = 15
    for j in range(ncol):
        wi.column_dimensions[get_column_letter(3 + j)].width = 18
    wi.freeze_panes = "C5"

    # ---------------- Sheet 3: Circularity indicators ----------------
    cu = (first.get("units", {}) or {}).get("ce", {}) or {}
    wc = wb.create_sheet("Circularity indicators")
    wc.cell(1, 1, "Circularity indicators - ISO 59020:2024").font = Font(name=FONT, bold=True, size=13, color="1F4E5F")
    wc.cell(2, 1, "Per {}  |  applicable indicators only".format(ru_text(meta_of(0)) or "functional unit")).font = note_font
    for j, lab in enumerate(["Code", "Indicator", "Unit"] + [col_label(j) for j in range(ncol)], 1):
        c = wc.cell(4, j, lab); c.fill = hdr_fill; c.font = hdr_font; c.border = border; c.alignment = wrap
    r = 5
    for code in (first.get("ce", {}) or {}).keys():
        wc.cell(r, 1, code).font = bold
        wc.cell(r, 2, CODE_NAMES.get(code, "")).font = base
        wc.cell(r, 3, cu.get(code)).font = base
        for j in range(ncol):
            v = (results[j].get("ce", {}) if j < n else {}).get(code)
            c = wc.cell(r, 4 + j, v); c.font = base
            if isinstance(v, (int, float)):
                c.number_format = "#,##0.000"
        for c in range(1, ncol + 4):
            wc.cell(r, c).border = border; wc.cell(r, c).alignment = topa
        r += 1
    nc = first.get("ce_not_computed") or []
    if nc:
        txt = "ce_not_computed: " + "; ".join("{} ({})".format(d.get("code"), d.get("reason")) for d in nc)
    else:
        txt = "ce_not_computed: (none) - all applicable indicators had the required inputs."
    wc.cell(r + 1, 1, txt).font = note_font
    wc.merge_cells(start_row=r + 1, start_column=1, end_row=r + 1, end_column=ncol + 3)
    wc.column_dimensions["A"].width = 10; wc.column_dimensions["B"].width = 26; wc.column_dimensions["C"].width = 14
    for j in range(ncol):
        wc.column_dimensions[get_column_letter(4 + j)].width = 16
    wc.freeze_panes = "D5"

    if "Sheet" in wb.sheetnames:
        wb.remove(wb["Sheet"])
    wb.save(path)

def _save_sweep(rows, results, failures, pilot, instance_dir, out_prefix, method=""):
    """SWEEP output: the SCES results Excel (a flat 'Results' sheet, one row per
    design point: swept params + energy/water + impacts + CE) and a JSON list of
    every point's full LCA result. Named like the other pilots' SCES results."""
    # microseconds (_%f) so two runs in the SAME second don't overwrite each other
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    prefix = out_prefix or os.path.join(instance_dir, f"{pilot}_SCES_results_{stamp}")
    with open(prefix + ".json", "w", encoding="utf-8") as fh:
        json.dump({"results": results, "failures": failures}, fh, indent=2,
                  ensure_ascii=False, default=str)
    log.info("Wrote %s.json (%d result(s), %d failure(s))",
             os.path.basename(prefix), len(results), len(failures))
    try:
        _write_sweep_excel(rows, prefix + ".xlsx", pilot, method, results, n_fail=len(failures))
        log.info("Wrote %s.xlsx", os.path.basename(prefix))
    except ImportError:
        log.warning("openpyxl not available - skipped Excel output (JSON still written).")


def _fair_metadata_sheet(wb, results, pilot, point_count=None):
    """Create a 'Metadata' sheet from the FAIR header shared by a result set.
    Fields identical across all points show their value; fields that differ
    (e.g. month, batch_id, scenario, status in a sweep) show '(varies per point)'.
    Returns the sheet."""
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    FONT = "Arial"
    hdr_fill = PatternFill("solid", fgColor="1F4E5F"); hdr_font = Font(name=FONT, bold=True, color="FFFFFF", size=11)
    sect_fill = PatternFill("solid", fgColor="D9E1E5"); sect_font = Font(name=FONT, bold=True, size=10, color="1F4E5F")
    base = Font(name=FONT, size=10); bold = Font(name=FONT, size=10, bold=True)
    note_font = Font(name=FONT, size=9, italic=True, color="7A7A7A")
    thin = Side(style="thin", color="BBBBBB"); border = Border(left=thin, right=thin, top=thin, bottom=thin)
    wrap = Alignment(wrap_text=True, vertical="top")

    metas = [(r.get("metadata", {}) or {}) for r in (results or []) if isinstance(r, dict)]

    def as_text(v):
        if isinstance(v, (list, tuple)): return "; ".join(str(x) for x in v)
        if isinstance(v, dict): return "; ".join("{}: {}".format(k, vv) for k, vv in v.items())
        return "" if v is None else v

    def ru_text(m):
        ru = m.get("functional_unit") or {}
        if not ru: return ""
        return "{} {} {}".format(ru.get("amount"), ru.get("unit") or "", ru.get("reference_product") or "").strip()

    def shared(field, kind=None):
        def one(m):
            if kind == "ru": return ru_text(m)
            if kind == "status": return m.get("status") or "ok"
            return as_text(m.get(field, ""))
        vals = [one(m) for m in metas]
        if not vals: return ""
        if len(set(str(v) for v in vals)) == 1: return vals[0]
        return "(varies per point - see other tabs)"

    ws = wb.create_sheet("Metadata")
    ws.cell(1, 1, "SCES sweep result - FAIR metadata header").font = Font(name=FONT, bold=True, size=13, color="1F4E5F")
    sub = "Pilot: {}".format(pilot)
    if point_count is not None:
        sub += "  |  {} design point(s); swept parameters vary per point (see the other tabs)".format(point_count)
    ws.cell(2, 1, sub).font = note_font
    for j, lab in enumerate(["Field", "Value"], 1):
        c = ws.cell(4, j, lab); c.fill = hdr_fill; c.font = hdr_font; c.border = border; c.alignment = wrap

    layout = [
        ("S", "Findable / Interoperable - project identity"),
        ("project", None), ("grant_agreement", None), ("keywords", None),
        ("S", "Interoperable - data nature, tool, version"),
        ("data_type", None), ("validation_status", None), ("tool", None),
        ("tool_version", None), ("tool_reference", None), ("dataset_version", None),
        ("S", "Accessible / Reusable"),
        ("access", None), ("license", None),
        ("S", "Assessment definition"),
        ("functional_unit", "ru"), ("system_boundary", None), ("exclusions", None),
        ("lcia_method", None), ("ecoinvent_version", None), ("system_model", None),
        ("S", "Run / provenance"),
        ("brightway_project", None), ("brightway_versions", None), ("lci_model", None),
        ("batch_id", None), ("status", "status"), ("scenario", None), ("month", None), ("provenance", None),
    ]
    r = 5
    for field, kind in layout:
        if field == "S":
            ws.cell(r, 1, kind); ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=2)
            for c in range(1, 3): ws.cell(r, c).fill = sect_fill; ws.cell(r, c).border = border
            ws.cell(r, 1).font = sect_font
        else:
            ws.cell(r, 1, field).font = bold
            val = shared(field, kind)
            if field == "scenario" and (val == "" or val is None): val = "-"
            cell = ws.cell(r, 2, val); cell.font = base; cell.alignment = wrap
            for c in range(1, 3):
                ws.cell(r, c).border = border
        r += 1
    ws.column_dimensions["A"].width = 22; ws.column_dimensions["B"].width = 60
    ws.freeze_panes = "B5"
    return ws

def _write_sweep_excel(rows, path, pilot, method, results, n_fail=0):
    """Design-space sweep output, split across TWO tabs (both one row per point):
       * 'Environmental impacts'  - Case + swept parameters/report columns + the
                                     LCIA impact columns.
       * 'Circularity indicators' - the SAME Case + parameters/report columns + the
                                     ISO 59020 CE columns.
    The identifying columns (Case, swept parameters, report outputs) repeat on both
    tabs so every design point stays traceable. Header on row 1, columns unchanged,
    so a downstream loader (pandas header=0) still works per sheet. Styling matches
    the previous single 'Results' sheet (coloured header, banded rows, borders,
    number formats, frozen header + Case column, autofilter)."""
    import openpyxl
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
    from openpyxl.utils import get_column_letter

    # full header list in first-appearance order (as built before)
    headers = []
    for r in rows:
        for k in r:
            if k not in headers:
                headers.append(k)

    # classify columns using the ACTUAL results (robust; no name-guessing).
    # impact headers are formatted exactly as _sweep_row builds them: "name (unit)".
    impact_set = []
    for res in (results or []):
        if not isinstance(res, dict):
            continue
        iu = (res.get("units", {}) or {}).get("impacts", {}) or {}
        for k in (res.get("impacts", {}) or {}):
            h = "{} ({})".format(k, iu.get(k)) if iu.get(k) else k
            if h not in impact_set:
                impact_set.append(h)
    ce_headers = [h for h in headers if h.startswith("CE:")]
    impact_headers = [h for h in headers if h in impact_set]
    id_headers = [h for h in headers if h not in impact_set and not h.startswith("CE:")]

    env_cols = id_headers + impact_headers
    circ_cols = id_headers + ce_headers

    wb = openpyxl.Workbook()
    _fair_metadata_sheet(wb, results, pilot, point_count=len(rows))
    hdr_font = Font(bold=True, color="FFFFFF", size=10)
    hdr_fill = PatternFill("solid", fgColor="305496")
    hdr_align = Alignment(wrap_text=True, vertical="center", horizontal="center")
    band_fill = PatternFill("solid", fgColor="EEF2F8")
    thin = Side(style="thin", color="D0D0D0")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    def write_sheet(title, cols):
        ws = wb.create_sheet(title=title[:31])
        for j, h in enumerate(cols, 1):
            c = ws.cell(row=1, column=j, value=h)
            c.font = hdr_font; c.fill = hdr_fill; c.alignment = hdr_align; c.border = border
        ws.row_dimensions[1].height = 42
        for i, r in enumerate(rows, 2):
            banded = (i % 2 == 0)
            for j, h in enumerate(cols, 1):
                v = r.get(h)
                c = ws.cell(row=i, column=j, value=v)
                c.border = border
                if banded:
                    c.fill = band_fill
                if isinstance(v, bool):
                    pass
                elif isinstance(v, int) and h == "Case":
                    c.number_format = "0"
                elif isinstance(v, (int, float)):
                    av = abs(v)
                    c.number_format = ("0.000E+00" if (av != 0 and (av < 1e-3 or av >= 1e5))
                                       else "0.0000")
        for j, h in enumerate(cols, 1):
            L = get_column_letter(j)
            if h == "Case":
                ws.column_dimensions[L].width = 7
            elif h.startswith("CE:"):
                ws.column_dimensions[L].width = 14
            elif "(" in h:
                ws.column_dimensions[L].width = 16
            else:
                ws.column_dimensions[L].width = 20
        ws.freeze_panes = "B2"
        if cols and rows:
            ws.auto_filter.ref = "A1:{}{}".format(get_column_letter(len(cols)), len(rows) + 1)
        return ws

    write_sheet("Environmental impacts", env_cols)
    write_sheet("Circularity indicators", circ_cols)
    if "Sheet" in wb.sheetnames:
        wb.remove(wb["Sheet"])
    wb.save(path)


# ---------------------------------------------------------------------------
# Offline self-test: a fake session with canned CSV values (no COMSOL) — SINGLE RUN
# ---------------------------------------------------------------------------
class _FakeSession:
    """Stand-in for ComsolSession: returns canned CSV values so the single-run
    extraction / grouping / basis logic can be checked with no COMSOL and no
    Brightway. Mimics the 4-column bioplastic CSV (mdot, Emech, Eheat, omega)."""
    def __init__(self, *_args, **_kwargs):
        self.params = {}

    def set_param(self, comsol_param, value):
        self.params[comsol_param] = value

    def run(self):
        pass

    def read_column(self, col):
        canned = {1: 6.4998, 2: 0.856664, 3: 0.033514, 4: 12.5664}
        if col not in canned:
            raise SCESConnectorError(f"fake CSV has no column {col}")
        return canned[col]

    def close(self):
        pass


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv=None):
    parser = argparse.ArgumentParser(
        description="SCES generic connector for COMSOL pilots (D3.3). SINGLE RUN "
                    "(live comsolbatch) when there is no `sweep` block; DESIGN-SPACE "
                    "SWEEP (LCA every row of a COMSOL sweep CSV) when there is one.")
    parser.add_argument("instance", help="Path to the pilot JSON instance.")
    parser.add_argument("--schema", help="Path to schema-comsol.json for validation.")
    parser.add_argument("--inventory-only", action="store_true",
                        help="Build the inventory and print it; do not call the LCA script.")
    parser.add_argument("--self-test", action="store_true",
                        help="Offline plumbing check with canned CSV values (no COMSOL, no "
                             "LCA): a single run or a live design-space sweep uses the fake "
                             "COMSOL session; a CSV `sweep` instance just runs inventory-only.")
    parser.add_argument("--out", help="Output path prefix (default: <pilot>_SCES_results_<ts>).")
    args = parser.parse_args(argv)

    try:
        factory = _FakeSession if args.self_test else ComsolSession
        run_connector(args.instance, args.schema,
                      inventory_only=(args.inventory_only or args.self_test),
                      out_prefix=args.out, comsol_factory=factory)
    except SCESConnectorError as exc:
        log.error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
