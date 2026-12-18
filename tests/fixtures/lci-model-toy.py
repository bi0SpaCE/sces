# lci-model-toy.py
# ================
# STUB pilot LCI MODEL for the bi0SpaCE SCES self-test.
#
# Purpose: give the pipeline a tiny, hand-checkable pilot so the whole chain
#   sces-data-connector.py -> lca-compute.py -> this model
# can be run with NO Zenodo deposit and NO ecoinvent licence. It mirrors the
# real pilot models' interface (same build() contract as lci-model-beverage)
# but links to a four-activity "toy_background" database created by
# make-toy-project.py instead of ecoinvent.
#
# SPLIT (identical to the real pilots):
#   lci-model-<pilot> build(inventory, scenario, meta) -> LCI   (this file)
#   lca-compute.compute(LCI)                           -> result (generic)
#
# INPUT CONTRACT (from sces-data-connector) — flows from toy-instance.json:
#   inventory : {flow: {"value": <raw sum>, "unit":..., "kind":...}}
#     __basis__      : the batch's production volume (litres)
#     electricity    : summed electricity column (kWh)
#     process_water  : water column (m3)   [optional]
#     solid_waste    : waste column (kg)   [optional]
#   scenario  : "national_grid" | "symbiosis_tenant" | None (None -> national grid)
#   meta      : {"run": {...}, "ce_indicators": [...], "batch_id": ...,
#                "batch": {"batch_id","month","batch_duration_h"}}
#
# OUTPUT (hand-off object, to lca-compute.compute) — same shape as the real pilots.
#
# FU: 1 litre of toy product. Needs the "toy_LCA" Brightway2 project with
# biosphere3 + the "toy_background" database (run make-toy-project.py once).

import sys

import brightway2 as bd

FG_DB = "toy_background"          # the tiny background made by make-toy-project.py

# Toy electricity sources (keys written by make-toy-project.py)
ELEC_GRID = (FG_DB, "elec_grid")  # "dirty" grid: 0.4 kg CO2 + 0.001 kg CH4 per kWh
ELEC_WIND = (FG_DB, "elec_wind")  # "clean":      0.01 kg CO2 per kWh
WATER_MKT = (FG_DB, "water_market")   # 0.0003 kg CO2 per kg water
WASTE_TRT = (FG_DB, "waste_treatment")  # no characterised emissions (score 0)

# --- FUNCTIONAL UNIT (fixed modelling decision; lives HERE, not in the JSON) ---
FUNCTIONAL_UNIT = {"reference_product": "toy product", "amount": 1.0, "unit": "litre"}
VOLUME_UNITS = {"litre", "l", "liter"}

# Default renewable fraction of the national grid, for P_REN (overridable via the
# P_REN indicator's params.grid_renewable_frac in the instance).
DEFAULT_NAT_REN_FRAC = 0.5


def build(inventory, scenario=None, meta=None):
    """Build the per-FU inventory for one scenario and return the hand-off LCI
    object for lca-compute.compute(). Performs NO impact calculation."""
    meta = meta or {}
    run_cfg = meta.get("run", {}) or {}
    project = run_cfg.get("project", "toy_LCA")
    batch = meta.get("batch", {}) or {}
    batch_id = meta.get("batch_id") or batch.get("batch_id", "batch")
    month = batch.get("month")
    scen = scenario or "national_grid"

    # ---- electricity mix (instance override, else a default) ----
    # "clean" share = wind + pv from run.electricity_mix; grid is the remainder.
    mix = run_cfg.get("electricity_mix") or {}
    clean_frac = float(mix.get("wind", 0.6)) + float(mix.get("pv", 0.2))
    clean_frac = max(0.0, min(1.0, clean_frac))
    grid_frac = round(1.0 - clean_frac, 6)

    # National-grid renewable fraction for P_REN: from the P_REN params, else default.
    ce_inds = meta.get("ce_indicators", []) or []
    pren_params = next((d.get("params", {}) for d in ce_inds
                        if d.get("code") == "P_REN"), {}) or {}
    nat_ren_frac = float(pren_params.get("grid_renewable_frac", DEFAULT_NAT_REN_FRAC))

    # ---- raw inventory accessor ----
    def inv(flow, default=0.0):
        e = inventory.get(flow)
        if e is None:
            return default
        if isinstance(e, (int, float)):
            return float(e)
        if isinstance(e, dict):
            try:
                return float(e.get("value", e.get("amount", default)))
            except (TypeError, ValueError):
                return default
        return default

    # ---- per-FU normalisation (division happens HERE, not in the connector) ----
    basis = inv("__basis__")
    if basis <= 0:
        raise ValueError("Toy LCI: production basis '__basis__' is {} (must be > 0).".format(basis))
    fu_unit = str(FUNCTIONAL_UNIT.get("unit", "litre")).strip().lower()
    if fu_unit not in VOLUME_UNITS:
        raise ValueError("Toy LCI: functional unit '{}' is not a volume unit {}.".format(
            fu_unit, sorted(VOLUME_UNITS)))
    fu_amount = float(FUNCTIONAL_UNIT.get("amount", 1))
    scale = fu_amount / basis                 # raw total -> per litre

    elec_per_l = inv("electricity") * scale   # kWh / litre
    water_per_l = inv("process_water") * scale  # m3 / litre
    waste_per_l = inv("solid_waste") * scale  # kg / litre

    bd.projects.set_current(project)

    # ---- choose the electricity background for this scenario ----
    if scen == "symbiosis_tenant":
        elec_ref = ("toy", "elec_mix")        # custom mix activity, defined below
    else:                                     # national_grid / None
        elec_ref = ELEC_GRID

    # ---- foreground database definition (lca-compute writes it) ----
    prod_exchanges = [{"input": ("toy", "production"), "amount": 1,
                       "unit": "litre", "type": "production"}]
    if elec_per_l > 0:
        prod_exchanges.append({"input": elec_ref, "amount": elec_per_l,
                               "unit": "kilowatt hour", "type": "technosphere"})
    if water_per_l > 0:
        prod_exchanges.append({"input": WATER_MKT, "amount": water_per_l * 1000.0,
                               "unit": "kilogram", "type": "technosphere"})   # m3 -> kg
    if waste_per_l > 0:
        prod_exchanges.append({"input": WASTE_TRT, "amount": waste_per_l,
                               "unit": "kilogram", "type": "technosphere"})

    data = {("toy", "production"): {
        "name": "Toy production ({})".format(scen),
        "unit": "litre", "location": "GLO", "exchanges": prod_exchanges}}

    if scen == "symbiosis_tenant":
        mix_ex = [{"input": ("toy", "elec_mix"), "amount": 1,
                   "unit": "kilowatt hour", "type": "production"}]
        if clean_frac > 0:
            mix_ex.append({"input": ELEC_WIND, "amount": clean_frac,
                           "unit": "kilowatt hour", "type": "technosphere"})
        if grid_frac > 0:
            mix_ex.append({"input": ELEC_GRID, "amount": grid_frac,
                           "unit": "kilowatt hour", "type": "technosphere"})
        data[("toy", "elec_mix")] = {
            "name": "Toy symbiosis electricity mix",
            "unit": "kilowatt hour", "location": "GLO", "exchanges": mix_ex}

    # ---- raw CE quantities (physical, per FU) — ISO 59020 ----
    EI_MJ = elec_per_l * 3.6                   # MJ / litre
    WI_m3 = water_per_l                        # m3 / litre
    p_ren_frac = clean_frac if scen == "symbiosis_tenant" else nat_ren_frac
    P_REN = p_ren_frac * 100.0                 # renewable share, %

    # ---- hand-off object ----
    return {
        "foreground": {"db_name": "toy", "data": data},
        "functional_unit": {"activity": ("toy", "production"), "amount": fu_amount},
        "ce_flows": {"energy_MJ": EI_MJ, "water_m3": WI_m3, "renewable_fraction": P_REN},
        "meta": {
            "project": project,
            "functional_unit": dict(FUNCTIONAL_UNIT),
            "lcia_method": run_cfg.get("lcia_method", "EF v3.1"),
            "ce_indicators": ce_inds,
            "batch_id": batch_id,
            "scenario": scen,
            "month": month,
        },
    }


if __name__ == "__main__":
    print("This is the TOY stub LCI MODEL for the SCES self-test. It builds the "
          "inventory only; lca-compute.py imports it, calls build(), and runs the "
          "LCIA + CE. Run it through sces-data-connector.py, not standalone.",
          file=sys.stderr)
