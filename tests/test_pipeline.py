"""
SCES smoke tests — run the generic machinery through the toy pilot (no ecoinvent,
no Aspen/COMSOL) and check the behaviours the test report (2026-12-10) asked for.

Run from the repo root:   pytest
"""

import json
import math

import pytest

from conftest import (FIXTURES, SCHEMA_DATA, SCHEMA_ASPEN, SCHEMA_COMSOL,
                      LCA_COMPUTE, load_module)


def _schema_errors(instance_path, schema_path):
    from jsonschema import Draft202012Validator
    inst = json.load(open(instance_path))
    schema = json.load(open(schema_path))
    return list(Draft202012Validator(schema).iter_errors(inst))


# ============================================================
# Schema validation (no Brightway needed)
# ============================================================
def test_toy_instance_validates():
    assert _schema_errors(FIXTURES / "toy-instance.json", SCHEMA_DATA) == []


def test_aspen_selftest_validates():
    assert _schema_errors(FIXTURES / "aspen-selftest.json", SCHEMA_ASPEN) == []


def test_comsol_selftest_validates():
    assert _schema_errors(FIXTURES / "comsol-selftest.json", SCHEMA_COMSOL) == []


# ============================================================
# Data connector (inventory-only: no Brightway)
# ============================================================
def test_data_inventory_only(data_connector, prepared_instance):
    inst = prepared_instance("toy-instance.json")
    invs = data_connector.run_connector(str(inst), schema_path=str(SCHEMA_DATA),
                                        inventory_only=True)
    assert len(invs) == 2        # two batches read from the instance


# ============================================================
# Data connector + lca-compute (full pipeline: needs Brightway)
# ============================================================
def test_data_full_run_numbers(toy_project, data_connector, prepared_instance):
    inst = prepared_instance("toy-instance.json")
    rows = data_connector.run_connector(str(inst), schema_path=str(SCHEMA_DATA))
    results = [r["_result"] for r in rows]
    assert len(results) == 4     # 2 batches x 2 scenarios

    r = next(x for x in results
             if x["metadata"]["batch_id"] == "B-001"
             and x["metadata"]["scenario"] == "national_grid")
    # climate change for B-001/national_grid is hand-checked = 0.12954 kg CO2-eq
    assert math.isclose(r["impacts"]["climate change"], 0.12954, rel_tol=1e-3)
    assert math.isclose(r["ce"]["I_EI"], 1.08, rel_tol=1e-6)
    assert math.isclose(r["ce"]["I_WI"], 0.002, rel_tol=1e-6)
    assert math.isclose(r["ce"]["P_REN"], 50.0, rel_tol=1e-6)


def test_metadata_header(toy_project, data_connector, prepared_instance):
    inst = prepared_instance("toy-instance.json")
    rows = data_connector.run_connector(str(inst), schema_path=str(SCHEMA_DATA))
    md = rows[0]["_result"]["metadata"]
    assert md["pilot"] == "Toy producer"          # real label, NOT the db name "toy"
    assert md["tool_version"]                      # git commit, or 'unversioned'
    assert md["brightway_versions"]                # engine versions present
    assert md["provenance"]                        # provenance carried through


def test_skipped_batch_is_recorded(toy_project, data_connector, prepared_instance):
    inst = prepared_instance("toy-edge.json")
    rows = data_connector.run_connector(str(inst), schema_path=str(SCHEMA_DATA))
    statuses = [r["_result"]["metadata"].get("status") for r in rows]
    assert "skipped" in statuses                   # B-002 (production 0) stays visible


def test_ce_not_computed_is_reported(toy_project, data_connector, prepared_instance):
    inst = prepared_instance("toy-edge.json")
    rows = data_connector.run_connector(str(inst), schema_path=str(SCHEMA_DATA))
    codes = {d["code"] for r in rows for d in r["_result"].get("ce_not_computed", [])}
    assert "%RECI" in codes                        # applicable but no data -> flagged


# ============================================================
# lca-compute: no impact methods -> hard error (not empty results)
# ============================================================
def test_no_methods_raises(toy_project):
    import brightway2 as bd
    lcac = load_module("lca_compute_mod", LCA_COMPUTE)
    previous = bd.projects.current
    try:
        bd.projects.set_current("empty_project_no_methods")   # no EF v3.1 methods here
        with pytest.raises(ValueError):
            lcac._select_methods("EF v3.1")
    finally:
        if previous is not None:
            bd.projects.set_current(previous.name if hasattr(previous, "name") else previous)


# ============================================================
# Aspen connector: unit handling (#3)
# ============================================================
def test_aspen_only_amounts_divided(aspen_connector):
    fs = aspen_connector._FakeSession()
    inputs = [
        {"name": "power", "aspen_path": "P1", "value": 500, "unit": "kW"},    # rate -> unchanged
        {"name": "mass", "aspen_path": "P2", "value": 8000, "unit": "kg"},    # amount -> /8
        {"name": "temp", "aspen_path": "P3", "value": 145, "unit": "degC"},   # setpoint -> unchanged
    ]
    aspen_connector.set_inputs(fs, inputs, input_basis="per_batch", duration_h=8.0)
    assert fs._inputs["P1"] == 500.0       # 500 kW is already a rate
    assert fs._inputs["P2"] == 1000.0      # 8000 kg / 8 h
    assert fs._inputs["P3"] == 145         # setpoint untouched


def test_aspen_bounds_checked_before_conversion(aspen_connector):
    fs = aspen_connector._FakeSession()
    # Bounds are checked against the supplied per-batch value.
    aspen_connector.set_inputs(
        fs, [{"name": "m", "aspen_path": "P", "value": 8000, "unit": "kg", "min": 5000}],
        input_basis="per_batch", duration_h=8.0)
    with pytest.raises(aspen_connector.SCESConnectorError):
        aspen_connector.set_inputs(
            aspen_connector._FakeSession(),
            [{"name": "m", "aspen_path": "P", "value": 100, "unit": "kg", "min": 5000}],
            input_basis="per_batch", duration_h=8.0)


def test_aspen_sweep_columns_are_generic(aspen_connector):
    design = {"parameters": [{"parameter": "speed", "label": "Screw speed (RPM)",
                              "values": [100]}]}
    report_items = [{"name": "moisture", "unit": "%"}]
    row = aspen_connector._sweep_row({"speed": 100}, design, False, 200.0,
                                     {"moisture": 6.5},
                                     {"impacts": {"climate change": 1.0}},
                                     report_items)
    assert row["Screw speed (RPM)"] == 100
    assert row["moisture (%)"] == 6.5
    assert row["Production basis"] == 200.0
    assert "climate change" in row         # live impact category
    assert not any(("COATHEAT" in k) or ("PLAS-POS" in k) for k in row)


def test_aspen_selftest_runs(aspen_connector):
    out = aspen_connector.run_connector(
        str(FIXTURES / "aspen-selftest.json"), schema_path=str(SCHEMA_ASPEN),
        inventory_only=True, aspen_factory=aspen_connector._FakeSession)
    assert out["__basis__"]["value"] > 0


# ============================================================
# COMSOL connector: NaN (#2), unit guard (#3), batch id (#4)
# ============================================================
def test_comsol_rejects_nan(comsol_connector):
    assert comsol_connector._reject_nan("1.5", "x") == 1.5
    with pytest.raises(comsol_connector.SCESConnectorError):
        comsol_connector._reject_nan(float("nan"), "x")


def test_comsol_unit_guard(comsol_connector):
    inst = {
        "comsol_inputs": [{"comsol_param": "speed", "unit": "RPM"}],
        "design_space": {"parameters": [
            {"parameter": "speed", "comsol_param": "speed", "values": [1]},
            {"parameter": "foo", "comsol_param": "foo", "values": [1]},   # no unit -> refuse
        ]},
    }
    with pytest.raises(comsol_connector.SCESConnectorError):
        comsol_connector._checked_unit_map(inst)


def test_comsol_reads_batch_block(comsol_connector):
    meta = comsol_connector._build_meta({"run": {}, "batch": {"batch_id": "B-9", "month": 4}})
    assert meta["batch_id"] == "B-9" and meta["month"] == 4
    assert comsol_connector._build_meta({"run": {}})["batch_id"] is None


def test_comsol_selftest_runs(comsol_connector):
    out = comsol_connector.run_connector(
        str(FIXTURES / "comsol-selftest.json"), schema_path=str(SCHEMA_COMSOL),
        inventory_only=True, comsol_factory=comsol_connector._FakeSession)
    assert out is not None
