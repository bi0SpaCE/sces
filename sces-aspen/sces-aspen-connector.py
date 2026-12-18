"""
sces-aspen-connector.py
=======================

Generic connector for ASPEN-based pilots in the bi0SpaCE SCES component
(Deliverable D3.3). One connector serves every
Aspen pilot; nothing here is pilot-specific.

What it does
------------
1. Reads a pilot's JSON instance (the filled `schema-aspen.json`).
2. Opens the Aspen model, sets the `aspen_inputs`, and runs the simulation.
3. Reads the `aspen_nodes` as RAW per-hour values (a 'value' node directly;
   a 'heatx_duty' node by scanning the HEATX duty profile). Entries that
   share a `flow` are summed. The reserved flow '__basis__' is summed into
   the production rate.
4. Hands the raw inventory to the generic lca-compute via
       run(inventory, scenario=None, meta=None) -> dict
   lca-compute imports the pilot LCI model named in run.lci_model (e.g.
   lci-model-paperboard, which does ALL per-FU normalisation, unit/
   stoichiometric conversion and the background model; lca-compute then runs
   the LCIA + CE. This connector does not convert extracted inventory values.
5. Writes single-run results to JSON + Excel, with CSV as a fallback if Excel
   output is unavailable.

Two run modes (told apart by `design_space`)
---------------------------------------------
* design_space ABSENT or empty  -> SINGLE RUN (a real batch from the Batch DT):
  open Aspen once, set inputs, run, extract, one LCA, write JSON + Excel.
  This is the normal "run only the SCES component" path and is UNCHANGED.
* design_space NON-EMPTY        -> DESIGN-SPACE SWEEP:
  expand the parameter grid and, FOR EACH POINT, open a FRESH Aspen session
  (cold start, Reinit), apply the point, run, extract, run the LCA, record a
  row. Failures are logged and skipped (the sweep continues). The result is an
  Excel file with one sheet per month when a month parameter is present, or a
  single Runs sheet otherwise,
  plus a JSON list of every point's full result.

Inventory handed to the LCA script
-----------------------------------
    {flow_name: {"value": <raw per-hour sum>, "unit": ..., "node_type": ...}}
    including the reserved "__basis__" (summed production rate, kg/h).

Aspen access is wrapped in `AspenSession`. A drop-in replacement (same
methods) can be injected for offline testing — see `--self-test`.

Usage
-----
    # Single SCES run (needs Windows + Aspen + the Brightway project):
    python sces-aspen-connector.py paperboard-example.json --schema schema-aspen.json

    # Design-space sweep (instance has a non-empty design_space block):
    python sces-aspen-connector.py paperboard-example-designspace.json --schema schema-aspen.json

    # Extraction only (open Aspen, run, print the raw inventory; no LCA):
    python sces-aspen-connector.py paperboard-example.json --inventory-only

    # Offline plumbing check (no Aspen, no Brightway): canned node values
    python sces-aspen-connector.py paperboard-example.json --self-test
    python sces-aspen-connector.py paperboard-example-designspace.json --self-test
"""

from __future__ import annotations

import argparse
import importlib.util
import itertools
import json
import logging
import operator
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

from jsonschema import Draft202012Validator   # hard dependency: schema validation is mandatory

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
log = logging.getLogger("sces-aspen-connector")

DEFAULT_SCHEMA = "schema-aspen.json"

# Aspen input units that must NOT be divided by the batch duration in 'per_batch'
# mode, because they are not per-batch EXTENSIVE TOTALS: the setpoints (intensive)
# -- temperature, pressure, dimensionless.
_SETPOINT_UNITS = {"degc", "°c", "c", "degf", "f", "k", "bar", "barg",
                   "pa", "kpa", "mpa", "psi", "atm", "%", "-", ""}

# Power units. Like setpoints and explicit per-time flows (a unit with '/'), these
# are RATES, not per-batch totals, so they are not divided either.
_POWER_UNITS = {"w", "kw", "mw", "gw"}


def _is_rate_unit(unit):
    """True if `unit` is a rate or setpoint, i.e. NOT a per-batch extensive total,
    so it must not be divided by the batch duration. Covers setpoints (temperature,
    pressure, dimensionless), power (W/kW/MW/GW) and any explicit per-time rate (a
    unit containing '/', e.g. kg/h or m3/h). Totals (kg, kWh, m3, MJ) ARE divided."""
    u = str(unit or "").strip().lower()
    return u in _SETPOINT_UNITS or u in _POWER_UNITS or "/" in u


class SCESConnectorError(Exception):
    """Raised for any expected, user-facing connector failure."""


# ---------------------------------------------------------------------------
# 1. Instance load + schema validation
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
    errors = sorted(Draft202012Validator(schema).iter_errors(instance),
                    key=lambda e: list(e.path))
    if errors:
        lines = ["  - " + (" / ".join(str(p) for p in e.path) or "<root>") + f": {e.message}"
                 for e in errors]
        raise SCESConnectorError("Instance does not match schema:\n" + "\n".join(lines))
    log.info("Instance validates against %s", os.path.basename(schema_path))


# xs:dateTime edge-case helpers (W3C XML Schema Part 2, section 3.2.7 -- the
# datatype the Batch DT uses for batch_start / batch_stop).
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
    # pad/truncate fractional seconds to exactly 6 digits (microseconds)
    work = re.sub(r"\.(\d+)", lambda m: "." + (m.group(1) + "000000")[:6], work)
    try:
        dt = datetime.fromisoformat(work)
    except ValueError as exc:
        raise SCESConnectorError(
            "{} = '{}' is not a valid xs:dateTime/ISO-8601 timestamp ({}).".format(field, s, exc))
    if roll_day:
        dt += timedelta(days=1)
    if roll_min:
        dt += timedelta(minutes=1)
    return dt


def _parse_utc(ts, field):
    """Parse an xs:dateTime timestamp as timezone-aware UTC (standard library only).
    The Batch DT sends xs:dateTime (W3C XML Schema): 'Z' or a +/-hh:mm offset,
    optional fractional seconds. A TIME ZONE IS REQUIRED -- xs:dateTime values with
    and without a zone are only partially ordered (indeterminate within +/-14 h),
    so a naive value would make the batch duration and month ambiguous and is
    rejected. The value is normalised to UTC before the month/duration are read."""
    if not isinstance(ts, str) or not ts.strip():
        raise SCESConnectorError(
            "batch.{} is required: an xs:dateTime timestamp from the Batch DT with "
            "a time zone (e.g. '2026-01-15T06:00:00Z' or '...+01:00').".format(field))
    dt = _parse_xsd_string(ts, "batch." + field)
    if dt.tzinfo is None:
        raise SCESConnectorError(
            "batch.{} = '{}' has no time zone; xs:dateTime timestamps must carry an "
            "offset or 'Z' (e.g. '...T06:00:00Z' or '...+01:00'), otherwise the "
            "batch duration and month are ambiguous.".format(field, ts))
    return dt.astimezone(timezone.utc)


def _derive_batch_time(batch):
    """From the Batch DT timestamps derive (month, duration_h):
        month      = the UTC month of batch_start (1-12) -> seasonal grid
        duration_h = (batch_stop - batch_start) in hours
    Both timestamps are REQUIRED; batch_stop must be after batch_start."""
    start = _parse_utc(batch.get("batch_start"), "batch_start")
    stop = _parse_utc(batch.get("batch_stop"), "batch_stop")
    duration_h = (stop - start).total_seconds() / 3600.0
    if duration_h <= 0:
        raise SCESConnectorError(
            "batch_stop must be after batch_start (got {:.3f} h).".format(duration_h))
    return start.month, duration_h


# ---------------------------------------------------------------------------
# 2. Aspen session wrapper (real COM automation)
# ---------------------------------------------------------------------------
class AspenSession:
    """Thin wrapper over the Aspen Plus COM server (Windows + Aspen only)."""

    def __init__(self, model_file, visible=False, load_wait_s=10):
        try:
            import win32com.client as win32
        except ImportError as exc:
            raise SCESConnectorError(
                "pywin32 (win32com) is required to drive Aspen - run this on the "
                "Windows machine with Aspen Plus installed.") from exc
        if not os.path.isfile(model_file):
            raise SCESConnectorError(f"Aspen model file not found: {model_file}")
        log.info("Opening Aspen model: %s", os.path.basename(model_file))
        self.aspen = win32.Dispatch("Apwn.Document")
        self.aspen.SuppressDialogs = 1
        self.aspen.InitFromArchive2(os.path.abspath(model_file))
        self.aspen.Visible = 1 if visible else 0
        time.sleep(load_wait_s)

    def set_input(self, path, value):
        node = self.aspen.Tree.FindNode(path)
        if node is None:
            raise SCESConnectorError(f"Aspen input node not found: {path}")
        node.Value = value

    def read_value(self, path):
        node = self.aspen.Tree.FindNode(path)
        if node is None:
            # The PATH did not resolve -> a typo, or a renamed/removed stream.
            # Fail LOUDLY instead of silently returning 0: a silent 0 produces a
            # plausible-looking but wrong result that no one notices. (A stream
            # that EXISTS but is empty/zero is the next branch and still -> 0.)
            raise SCESConnectorError(
                "Aspen node not found (check the stream/variable name in the "
                "instance aspen_path): {}".format(path))
        if node.Value is None:
            # Path resolves but has no computed value -> an empty/zero stream
            # (e.g. a recycle stream that is zero in the baseline model, like
            # paperboard's CLEAN-AC). This is a legitimate 0, not an error.
            log.warning("Aspen node present but empty, using 0: %s", path)
            return 0.0
        return float(node.Value)

    def read_heatx(self, base_path):
        """HEATX total duty. Try clean total nodes, else max of the cumulative
        DUTY_CLD/INLET/<i> zone profile (last zone = total). `base_path` ends at
        ...\\Output\\DUTY_CLD\\INLET."""
        output_base = base_path.rsplit("\\DUTY_CLD", 1)[0]  # ...\Output
        for var in ("HXDUTY", "QCALC"):
            node = self.aspen.Tree.FindNode(output_base + "\\" + var)
            if node is not None and node.Value is not None:
                return abs(float(node.Value))
        duties = []
        for i in range(1, 301):
            node = self.aspen.Tree.FindNode(base_path + "\\" + str(i))
            if node is None:
                if duties:
                    break
                continue
            if node.Value is not None:
                duties.append(abs(float(node.Value)))
        if duties:
            return max(duties)
        # No total duty node AND no cumulative zone profile found at all -> the
        # base path did not resolve (typo / renamed block). Fail loudly instead
        # of silently returning 0 (an active HEATX block always exposes a duty).
        raise SCESConnectorError(
            "HEATX duty not found (check the block name in the instance "
            "aspen_path): {}".format(base_path))

    def reinit_and_run(self, max_retries=2):
        self.aspen.Reinit()
        time.sleep(3)
        last = None
        for attempt in range(max_retries):
            try:
                self.aspen.Engine.Run2()
                return
            except Exception as exc:  # noqa: BLE001
                last = exc
                log.warning("Aspen run attempt %d failed: %s", attempt + 1, exc)
                if attempt < max_retries - 1:
                    time.sleep(10)
                    try:
                        self.aspen.Reinit(); time.sleep(3)
                    except Exception:
                        pass
        raise SCESConnectorError(f"Aspen simulation failed after {max_retries} attempts: {last}")

    def close(self):
        for meth in ("Close", "Quit"):
            try:
                getattr(self.aspen, meth)()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# 3. Set inputs / read nodes / build inventory  (session-agnostic)
# ---------------------------------------------------------------------------
def set_inputs(session, aspen_inputs, input_basis="per_batch", duration_h=None):
    """Set each aspen_input in the model. When input_basis == 'per_batch' the
    per-batch EXTENSIVE TOTALS (from the Batch DT) are divided by the batch duration
    to get the per-hour rate Aspen expects. Values that are not totals -- setpoints
    (temperature, pressure, dimensionless) and values already given as rates (power,
    per-time flows) -- are never divided. Bounds (min/max/allowed) are checked
    against the per-batch value, BEFORE any conversion. 'per_hour' sets values as-is."""
    per_batch = (input_basis == "per_batch")
    if per_batch and (duration_h is None or duration_h <= 0):
        raise SCESConnectorError(
            "input_basis is 'per_batch' but the batch duration is {} h; cannot "
            "convert per-batch inputs to per-hour.".format(duration_h))
    for inp in aspen_inputs:
        name, path, value = inp["name"], inp["aspen_path"], inp["value"]
        unit = str(inp.get("unit", "")).strip().lower()
        # Bounds are expressed in the SAME (per-batch) units as the input value, so
        # they are checked BEFORE any per-hour conversion -- comparing a converted
        # per-hour rate against a per-batch bound would be dimensionally inconsistent.
        if "min" in inp and value < inp["min"]:
            raise SCESConnectorError(f"Input '{name}' = {value} below min {inp['min']}.")
        if "max" in inp and value > inp["max"]:
            raise SCESConnectorError(f"Input '{name}' = {value} above max {inp['max']}.")
        if "allowed" in inp and value not in inp["allowed"]:
            raise SCESConnectorError(f"Input '{name}' = {value} not in allowed {inp['allowed']}.")
        # Only per-batch EXTENSIVE TOTALS are divided to a per-hour rate; setpoints
        # and values already given as rates (power, per-time flows) are left as-is.
        if per_batch and not _is_rate_unit(unit):
            value = value / duration_h          # per-batch total -> per-hour rate
        session.set_input(path, value)
    note = " (per-batch totals / {:.3f} h -> per-hour)".format(duration_h) if per_batch else ""
    log.info("Set %d Aspen input(s)%s.", len(aspen_inputs), note)


def build_inventory(session, aspen_nodes):
    """Read every node, grouping (summing) entries that share a flow.
    Returns {flow: {"value", "unit", "node_type", "direction"}} including '__basis__'.
    All nodes sharing a flow carry the same direction -> taken from the first."""
    inv = {}
    for node in aspen_nodes:
        flow = node["flow"]
        if node["node_type"] == "heatx_duty":
            val = session.read_heatx(node["aspen_path"])
        else:
            val = session.read_value(node["aspen_path"])
        val = 0.0 if val is None else float(val)
        if flow in inv:
            inv[flow]["value"] += val
        else:
            inv[flow] = {"value": val, "unit": node.get("unit"),
                         "node_type": node["node_type"],
                         "direction": node.get("direction")}   # carried through for CE in/out logic
    if "__basis__" not in inv:
        raise SCESConnectorError("No '__basis__' node found - cannot define the production basis.")
    if inv["__basis__"]["value"] <= 0:
        raise SCESConnectorError(f"Production basis is {inv['__basis__']['value']} (must be > 0).")
    log.info("Built inventory: %d flow(s); basis = %.1f %s.",
             len(inv), inv["__basis__"]["value"], inv["__basis__"].get("unit", ""))
    return inv


# ---------------------------------------------------------------------------
# 4. Call the LCA entry (generic lca-compute, which imports the pilot LCI model)
# ---------------------------------------------------------------------------
def load_lca_entry(instance, instance_dir):
    spec_block = instance["lca_script"]
    file_ref = spec_block["file"]
    path = file_ref if os.path.isabs(file_ref) else os.path.join(instance_dir, file_ref)
    if not os.path.isfile(path):
        raise SCESConnectorError(f"LCA script not found: {path}")
    # Make the instance directory importable so the generic lca-compute can
    # import the pilot LCI model named in run.lci_model (e.g. lci-model-paperboard).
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


def _build_meta(instance, batch, month):
    """Assemble the meta dict handed to the LCA entry. Shared by the single-run
    and sweep paths so both feed the pilot LCI model identically (the LCI model
    reads meta['batch']['month'] / meta['month'] to pick the seasonal grid)."""
    return {
        "pilot": instance.get("pilot"),                   # real pilot label -> result header
        "run": instance["run"],
        "ce_indicators": instance.get("ce_indicators", []),
        "fair": instance.get("fair", {}),
        "provenance": instance.get("provenance", {}),     # who filled the instance -> result header
        "batch": batch,
        "batch_id": batch.get("batch_id"),
        "month": month,
    }


# ---------------------------------------------------------------------------
# 5. Design-space sweep helpers (used only when design_space is non-empty)
# ---------------------------------------------------------------------------
def _expand_points(parameters):
    """Full factorial grid over the swept parameters. Returns a list of dicts,
    one per point, keyed by parameter name (e.g. {'d1':0.9,'d2':10,'x1':0.065,'month':4})."""
    names = [p["parameter"] for p in parameters]
    value_lists = [p["values"] for p in parameters]
    return [dict(zip(names, combo)) for combo in itertools.product(*value_lists)]


def _eval_when(value, when):
    """True if `value` satisfies the model-rule condition `when`: a comparison
    like '> 0', '>= 10', '<= 60', '== 1', or a bare value (equality)."""
    when = str(when).strip()
    for op_str, op in (("<=", operator.le), (">=", operator.ge), ("==", operator.eq),
                       ("!=", operator.ne), ("<", operator.lt), (">", operator.gt)):
        if when.startswith(op_str):
            rhs = when[len(op_str):].strip()
            try:
                return op(float(value), float(rhs))
            except (TypeError, ValueError):
                return op(str(value), rhs)
    try:
        return float(value) == float(when)
    except (TypeError, ValueError):
        return str(value) == when


def _eval_formula(formula, variables):
    """Evaluate a small arithmetic formula over the given variables ONLY (no
    builtins, no names outside `variables`). Used for design_space.derived and
    report_outputs expressions, e.g. '1 - 0.122 - x1' or '100 * prima_h2o / basis'."""
    allowed = {k: v for k, v in variables.items() if isinstance(v, (int, float))}
    try:
        return float(eval(formula, {"__builtins__": {}}, allowed))  # noqa: S307 - inputs are author-controlled, builtins stripped
    except Exception as exc:  # noqa: BLE001
        raise SCESConnectorError(
            "Could not evaluate formula '{}' with {}: {}".format(formula, list(allowed), exc))


def _resolve_model(model_rules, point, base_model):
    """Pick the Aspen model file for this point. First matching rule wins;
    otherwise the base model. Returns (model_path, used_alternate_model)."""
    for rule in (model_rules or []):
        p = rule["parameter"]
        if p in point and _eval_when(point[p], rule["when"]):
            return rule["model"], True
    return base_model, False


def _apply_point(session, design, point):
    """Set all node values implied by one design point, in order:
       1. direct parameters (those carrying an aspen_path),
       2. lookups (parameter == value -> set node to target),
       3. derived nodes (formula over the point's parameters)."""
    for p in design.get("parameters", []):
        if "aspen_path" in p and p["parameter"] in point:
            session.set_input(p["aspen_path"], point[p["parameter"]])
    for lk in design.get("lookup", []):
        if point.get(lk["parameter"]) == lk["value"]:
            session.set_input(lk["aspen_path"], lk["target"])
    for d in design.get("derived", []):
        session.set_input(d["aspen_path"], _eval_formula(d["formula"], point))


def _lookup_value(design, parameter, value, path_contains=None):
    """Return the lookup TARGET set for (parameter == value), optionally
    filtered to a node whose path contains `path_contains`. For display columns
    (e.g. the FW temperature chosen for a month). None if no match."""
    for lk in design.get("lookup", []):
        if lk["parameter"] == parameter and lk["value"] == value:
            if path_contains is None or path_contains in lk["aspen_path"]:
                return lk["target"]
    return None


def _read_report_outputs(session, items, basis):
    """Read the optional report_outputs (sweep-only extra columns). Nodes first
    (items with 'aspen_path'), then formulas (items with 'expression'), so a
    formula may reference any node name above it and the reserved 'basis'."""
    vals = {"basis": basis}
    for it in (items or []):
        if "aspen_path" in it:
            vals[it["name"]] = session.read_value(it["aspen_path"])
    for it in (items or []):
        if "aspen_path" not in it and "expression" in it:
            vals[it["name"]] = _eval_formula(it["expression"], vals)
    return vals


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


def run_connector(instance_path, schema_path=None, inventory_only=False,
                  out_prefix=None, aspen_factory=AspenSession):
    instance_dir = os.path.dirname(os.path.abspath(instance_path))
    instance = load_instance(instance_path)
    validate_instance(instance, _resolve_schema(schema_path, instance_dir))

    # Two run modes, told apart by a non-empty design_space.
    if instance.get("design_space"):
        return _run_sweep(instance, instance_dir, inventory_only=inventory_only,
                          out_prefix=out_prefix, aspen_factory=aspen_factory)
    return _run_single(instance, instance_dir, inventory_only=inventory_only,
                       out_prefix=out_prefix, aspen_factory=aspen_factory)


def _run_single(instance, instance_dir, inventory_only, out_prefix, aspen_factory):
    """SINGLE RUN — a real batch from the Batch DT (design_space absent/empty).
    Unchanged behaviour: this is the 'run only the SCES component' path."""
    pilot = instance.get("pilot", "pilot")
    batch = dict(instance.get("batch", {}) or {})

    # Derive month + duration from the Batch DT timestamps (required).
    month, duration_h = _derive_batch_time(batch)
    batch["month"] = month                       # UTC month of batch_start
    batch["batch_duration_h"] = duration_h       # batch_stop - batch_start
    input_basis = batch.get("input_basis", "per_batch")
    log.info("SCES | %s single batch run. Batch '%s', month %s, duration %.2f h. "
             "FU defined in the pilot LCI model.",
             pilot, batch.get("batch_id", "-"), batch.get("month", "-"), duration_h)

    # ---- open Aspen, set inputs, run, extract ----
    session = aspen_factory(instance["aspen_model_file"])
    try:
        set_inputs(session, instance["aspen_inputs"], input_basis, duration_h)
        session.reinit_and_run()
        inventory = build_inventory(session, instance["aspen_nodes"])
    finally:
        session.close()

    if inventory_only:
        print(f"\n=== {pilot} raw inventory (per hour, Aspen units) ===")
        basis = inventory["__basis__"]["value"]
        for flow, e in sorted(inventory.items()):
            print(f"  {flow:<18s} {e['value']:>14.4f} {str(e.get('unit') or ''):<6s} [{e['node_type']}]")
        print(f"  (basis = {basis:.1f}; the LCI model divides by this)")
        return inventory

    # ---- hand to the generic LCA entry (lca-compute.run) ----
    entry = load_lca_entry(instance, instance_dir)
    meta = _build_meta(instance, batch, batch.get("month"))
    scenario = None  # Aspen schema has no what-if scenarios
    log.info("Calling %s ...", instance["lca_script"]["file"])
    try:
        result = entry(inventory, scenario=scenario, meta=meta)
    except Exception as exc:  # noqa: BLE001
        raise SCESConnectorError(f"LCA script failed: {exc}") from exc

    row = {"pilot": pilot, "batch_id": batch.get("batch_id"),
           "month": batch.get("month"), "scenario": scenario}
    row.update(_flatten(result))
    _save_results([{"_row": row, "_result": result}], pilot, instance_dir, out_prefix)
    return result


def _run_sweep(instance, instance_dir, inventory_only, out_prefix, aspen_factory):
    """DESIGN-SPACE SWEEP (non-empty design_space).
    For each grid point: fresh Aspen session (cold start) -> apply point -> run
    -> extract -> LCA -> record a row. Failures are logged and skipped.
    Aspen_inputs are per-hour rates,
    used as-is (no batch clock)."""
    pilot = instance.get("pilot", "pilot")
    design = instance["design_space"]
    base_inputs = instance["aspen_inputs"]
    aspen_nodes = instance["aspen_nodes"]
    report_items = instance.get("report_outputs", [])
    base_model = instance["aspen_model_file"]

    points = _expand_points(design.get("parameters", []))
    if not points:
        raise SCESConnectorError("design_space has no parameters to sweep.")
    log.info("%s: design-space sweep, %d point(s). Fresh Aspen session per point "
             "(cold start + Reinit); continue-on-failure.", pilot, len(points))

    entry = None
    if not inventory_only:
        entry = load_lca_entry(instance, instance_dir)

    rows, results, failures = [], [], []
    for idx, point in enumerate(points, 1):
        model, used_alt = _resolve_model(design.get("model", []), point, base_model)
        tag = "; ".join(f"{k}={v}" for k, v in point.items())
        log.info("[%d/%d] %s | model=%s", idx, len(points), tag,
                 os.path.basename(model))
        try:
            session = aspen_factory(model)             # FRESH open = cold start
            try:
                set_inputs(session, base_inputs, "per_hour", None)   # base fibre totals
                _apply_point(session, design, point)
                session.reinit_and_run()                              # Reinit = fresh solve
                inventory = build_inventory(session, aspen_nodes)
                basis = inventory["__basis__"]["value"]
                report_vals = _read_report_outputs(session, report_items, basis)
            finally:
                session.close()                                       # close every point

            if inventory_only:
                print(f"\n=== {pilot} point {idx} ({tag}) basis={basis:.1f} ===")
                results.append({"point": point, "basis": basis, "report": report_vals})
                continue

            month = point.get("month")
            batch = {"month": month}
            meta = _build_meta(instance, batch, month)
            result = entry(inventory, scenario=None, meta=meta)
            results.append(result)
            rows.append(_sweep_row(point, design, used_alt, basis, report_vals, result, report_items))
        except Exception as exc:  # noqa: BLE001 - one bad point must not kill the sweep
            log.error("[%d/%d] FAILED (%s): %s", idx, len(points), tag, exc)
            failures.append({"point": point, "error": str(exc)})
            continue

    log.info("Sweep done: %d ok, %d failed, of %d point(s).",
             len(rows) if not inventory_only else len(results), len(failures), len(points))
    if failures:
        log.warning("Failed points: %s", json.dumps(failures, default=str))

    if inventory_only:
        return {"points": results, "failures": failures}

    _save_sweep(rows, results, failures, pilot, instance_dir, out_prefix,
                method=instance["run"].get("lcia_method", ""))
    return {"rows": rows, "results": results, "failures": failures}


def _sweep_row(point, design, used_alt, basis, report_vals, result, report_items=None):
    """Build one output row (header -> value) GENERICALLY from the instance, with
    NO pilot-specific columns. Columns, in order:
      * bookkeeping: Timestamp, Model (baseline / alternate), Month (if swept);
      * one column per swept design parameter, labelled from its 'label' (or its
        name if it has none);
      * one column per report_output, labelled '<name> (<unit>)' (or just the name);
      * Production basis;
      * the live LCIA impact categories (method-adaptive), then the ISO 59020 CE
        indicators as 'CE:<code>'.
    Everything is read from the instance, so the same connector serves every pilot."""
    impacts = result.get("impacts", {}) if isinstance(result, dict) else {}
    ce = result.get("ce", {}) if isinstance(result, dict) else {}
    month = point.get("month")

    row = {
        "Timestamp": datetime.now().strftime("%Y-%m-%d_%H-%M-%S"),
        "Model": "alternate" if used_alt else "baseline",
    }
    if month is not None:
        row["Month"] = month                      # kept so _write_sweep_excel can sheet per month

    # one column per swept design parameter, labelled from the instance
    for p in design.get("parameters", []):
        pname = p["parameter"]
        if pname == "month":
            continue                              # already shown as the Month column
        row[p.get("label") or pname] = point.get(pname)

    # one column per report_output, labelled '<name> (<unit>)'
    for it in (report_items or []):
        nm = it["name"]
        unit = it.get("unit")
        row["{} ({})".format(nm, unit) if unit else nm] = report_vals.get(nm)

    row["Production basis"] = basis

    for k, v in impacts.items():                  # live LCIA categories (method-adaptive)
        row[k] = v
    for k, v in ce.items():                       # ISO 59020 CE indicators, next to the impacts
        row["CE:" + k] = v
    return row


_MONTHS = {1: "January", 2: "February", 3: "March", 4: "April", 5: "May",
           6: "June", 7: "July", 8: "August", 9: "September", 10: "October",
           11: "November", 12: "December"}


def _fu_str(fu):
    """Readable functional-unit label, e.g. '1.0 tonne recycled paperboard'."""
    if not fu:
        return ""
    return "{} {} {}".format(fu.get("amount"), fu.get("unit") or "",
                             fu.get("reference_product") or "").strip()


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

def _save_results(rows, pilot, instance_dir, out_prefix):
    """Single-run output: a timestamped JSON + a clean vertical Excel. Each run
    writes NEW files (never overwrites the previous)."""
    if out_prefix:
        prefix = out_prefix
    else:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        prefix = os.path.join(instance_dir, f"{pilot}_SCES_results_{stamp}")
    results = [r["_result"] for r in rows]
    with open(prefix + ".json", "w", encoding="utf-8") as fh:
        json.dump(results, fh, indent=2, ensure_ascii=False, default=str)
    log.info("Wrote %s.json", prefix)
    try:
        _write_results_excel(results, prefix + ".xlsx", pilot)
        log.info("Wrote %s.xlsx", prefix)
    except ImportError:
        log.warning("openpyxl not available - skipped Excel; writing CSV fallback.")
        try:
            import pandas as pd
            pd.DataFrame([r["_row"] for r in rows]).to_csv(prefix + ".csv", index=False)
            log.info("Wrote %s.csv", prefix)
        except ImportError:
            log.warning("pandas not available - no tabular output written.")


def _save_sweep(rows, results, failures, pilot, instance_dir, out_prefix, method=""):
    """Write the sweep outputs: the sweep Excel (one sheet per month) and a JSON list of every
    point's full LCA result."""
    prefix = out_prefix or os.path.join(instance_dir, f"{pilot}_designspace_runs")
    with open(prefix + ".json", "w", encoding="utf-8") as fh:
        json.dump({"results": results, "failures": failures}, fh, indent=2,
                  ensure_ascii=False, default=str)
    log.info("Wrote %s.json (%d result(s), %d failure(s))", prefix, len(results), len(failures))
    try:
        _write_sweep_excel(rows, prefix + ".xlsx", pilot, method, results, n_fail=len(failures))
        log.info("Wrote %s.xlsx", prefix)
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
    """Design-space sweep workbook: a 'Metadata' tab first (the shared FAIR
    header), then ONE SHEET PER MONTH. Each month sheet has one row per design
    point: the swept-parameter and report-output columns, then the LCIA impact columns,
    then the ISO 59020 CE columns (CE:<code>) appended next to the impacts.
    Impact columns are whatever the active LCIA method emitted (EF v3.1 = 16,
    ReCiPe midpoint = 18), kept in first-appearance order."""
    import openpyxl
    from openpyxl.styles import Font, Alignment

    # Header = every column that appears in the rows, in first-appearance order
    # (bookkeeping, swept parameters, report outputs, production basis, then the
    # method-adaptive impact and CE columns). Built from the rows themselves, so
    # there are no hard-coded pilot-specific columns.
    headers = []
    for r in rows:
        for k in r:
            if k not in headers:
                headers.append(k)

    wb = openpyxl.Workbook()
    _fair_metadata_sheet(wb, results, pilot, point_count=len(rows))   # Metadata = first sheet

    # One sheet per month (sorted by month number), else a single "Runs" sheet.
    by_month = {}
    for r in rows:
        by_month.setdefault(r.get("Month"), []).append(r)

    bold = Font(bold=True)
    wrap = Alignment(wrap_text=True, vertical="top")
    for m in sorted(by_month, key=lambda x: x if isinstance(x, (int, float)) else 99):
        title = _MONTHS.get(m, "Runs" if m is None else str(m))
        ws = wb.create_sheet(title=title[:31])
        for j, h in enumerate(headers, 1):
            c = ws.cell(row=1, column=j, value=h)
            c.font = bold
            c.alignment = wrap
        for i, r in enumerate(by_month[m], 2):
            for j, h in enumerate(headers, 1):
                ws.cell(row=i, column=j, value=r.get(h))
        ws.freeze_panes = "A2"

    # Drop the auto-created blank sheet (the Metadata tab guarantees another exists).
    if "Sheet" in wb.sheetnames:
        wb.remove(wb["Sheet"])
    wb.save(path)


# ---------------------------------------------------------------------------
# Offline self-test: a fake session with canned node values (no Aspen)
# ---------------------------------------------------------------------------
class _FakeSession:
    """Stand-in for AspenSession: returns canned values so the extraction /
    grouping / basis logic (single run AND sweep) can be checked with no Aspen
    and no Brightway."""
    def __init__(self, *_args, **_kwargs):
        self._inputs = {}

    def set_input(self, path, value):
        self._inputs[path] = value

    def read_value(self, path):
        # production basis streams -> sum to a realistic rate
        if path.endswith(r"PRIMA\Output\MASSFLMX\MIXED"):
            return 20000.0
        if path.endswith(r"PRIMA\Output\MASSFLMX\NC"):
            return 1303.0
        # sweep report_outputs: moisture H2O and impurity CaCO3
        if path.endswith(r"PRIMA\Output\MASSFLOW\MIXED\H2O"):
            return 1400.0                       # -> moisture ~6.6 %
        if path.endswith(r"PW-SUPPL\Output\MASSFLOW\MIXED\CACO3"):
            return 335.0
        return 100.0

    def read_heatx(self, base_path):
        return 500.0

    def reinit_and_run(self, max_retries=2):
        pass

    def close(self):
        pass


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv=None):
    parser = argparse.ArgumentParser(
        description="SCES generic connector for Aspen pilots. Single batch "
                    "run, or a design-space sweep when the instance has a non-empty "
                    "design_space block.")
    parser.add_argument("instance", help="Path to the pilot JSON instance.")
    parser.add_argument("--schema", help="Path to schema-aspen.json for validation.")
    parser.add_argument("--inventory-only", action="store_true",
                        help="Open Aspen, run, print the raw inventory; do not call the LCA script.")
    parser.add_argument("--self-test", action="store_true",
                        help="Offline plumbing check with canned node values (no Aspen, no LCA).")
    parser.add_argument("--out", help="Output path prefix (default: <pilot>_SCES_results "
                                      "or <pilot>_designspace_runs for a sweep).")
    args = parser.parse_args(argv)

    try:
        factory = _FakeSession if args.self_test else AspenSession
        run_connector(args.instance, args.schema,
                      inventory_only=(args.inventory_only or args.self_test),
                      out_prefix=args.out, aspen_factory=factory)
    except SCESConnectorError as exc:
        log.error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
