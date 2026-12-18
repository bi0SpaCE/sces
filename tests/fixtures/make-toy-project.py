# make-toy-project.py
# ===================
# One-time setup for the SCES self-test. Creates the "toy_LCA" Brightway2
# project with:
#   * biosphere3 + the LCIA methods (incl. EF v3.1), installed offline by
#     bw2setup() — no ecoinvent, no network, no licence;
#   * a tiny four-activity "toy_background" database with known CO2/CH4
#     emission factors, so the LCA result can be checked by hand.
#
# Run it ONCE, then run the connector:
#     python make-toy-project.py
#     python sces-data-connector.py toy-instance.json          # from sces-data/
#
# It is safe to re-run: biosphere3 is only installed if missing, and the
# toy_background database is rewritten each time.

import sys

import brightway2 as bd

PROJECT = "toy_LCA"
BG = "toy_background"


def _find_flow(biosphere, name, categories):
    """Find exactly one biosphere3 flow by name + categories (e.g. ('air',))."""
    hits = [f for f in biosphere
            if f.get("name") == name and tuple(f.get("categories", ())) == categories]
    if not hits:
        # Fall back to the generic 'air' compartment if the exact match is absent.
        hits = [f for f in biosphere
                if f.get("name") == name and f.get("categories", ("",))[0] == categories[0]]
    if not hits:
        raise SystemExit(
            "Could not find biosphere flow '{}' {} in biosphere3. "
            "Check your bw2io version.".format(name, categories))
    return hits[0]


def main():
    bd.projects.set_current(PROJECT)

    # 1. biosphere3 + LCIA methods (offline). Only if not already present.
    if "biosphere3" not in bd.databases or len(bd.methods) == 0:
        print("Installing biosphere3 + LCIA methods (bw2setup, offline)... "
              "this takes a minute the first time.")
        bd.bw2setup()
    else:
        print("biosphere3 and methods already present — skipping bw2setup.")

    bio = bd.Database("biosphere3")
    co2 = _find_flow(bio, "Carbon dioxide, fossil", ("air",))
    ch4 = _find_flow(bio, "Methane, fossil", ("air",))
    print("Using biosphere flows:\n  CO2 -> {}\n  CH4 -> {}".format(co2.key, ch4.key))

    # 2. the tiny toy background. Factors are deliberately round so the climate
    #    result is hand-checkable (see the README's "expected numbers").
    if BG in bd.databases:
        del bd.databases[BG]
    db = bd.Database(BG)
    db.write({
        (BG, "elec_grid"): {
            "name": "toy grid electricity",
            "unit": "kilowatt hour", "location": "GLO",
            "exchanges": [
                {"input": (BG, "elec_grid"), "amount": 1, "type": "production",
                 "unit": "kilowatt hour"},
                {"input": co2.key, "amount": 0.4, "type": "biosphere", "unit": "kilogram"},
                {"input": ch4.key, "amount": 0.001, "type": "biosphere", "unit": "kilogram"},
            ],
        },
        (BG, "elec_wind"): {
            "name": "toy wind electricity",
            "unit": "kilowatt hour", "location": "GLO",
            "exchanges": [
                {"input": (BG, "elec_wind"), "amount": 1, "type": "production",
                 "unit": "kilowatt hour"},
                {"input": co2.key, "amount": 0.01, "type": "biosphere", "unit": "kilogram"},
            ],
        },
        (BG, "water_market"): {
            "name": "toy tap water",
            "unit": "kilogram", "location": "GLO",
            "exchanges": [
                {"input": (BG, "water_market"), "amount": 1, "type": "production",
                 "unit": "kilogram"},
                {"input": co2.key, "amount": 0.0003, "type": "biosphere", "unit": "kilogram"},
            ],
        },
        (BG, "waste_treatment"): {
            "name": "toy waste treatment",
            "unit": "kilogram", "location": "GLO",
            "exchanges": [
                {"input": (BG, "waste_treatment"), "amount": 1, "type": "production",
                 "unit": "kilogram"},
                # no characterised emissions -> contributes 0 to every category
            ],
        },
    })
    print("Wrote '{}' with {} activities into project '{}'.".format(
        BG, len(db), PROJECT))
    print("Done. You can now run: python sces-data-connector.py toy-instance.json")


if __name__ == "__main__":
    sys.exit(main())
