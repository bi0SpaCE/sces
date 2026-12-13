# Example — Bioplastic producer (SCES COMSOL)

A worked, end-to-end example of the SCES COMSOL pipeline for the **bioplastic
producer** pilot: a design-space sweep over the extrusion process, producing LCA
impacts and ISO 59020 circular-economy indicators per design point.

The connector and schema are in the parent directory (`../`). The example's
pilot-specific artifacts are hosted on **Zenodo**.

## Zenodo deposit

> **DOI:** [10.5281/zenodo.25055222](https://doi.org/10.5281/zenodo.25055222)


The deposit contains:

- `lci-model-bioplastic.py` — the pilot LCI model (per-FU normalisation,
  ecoinvent background, circularity calculations).
- `bioplastic-VDon.mph` and `bioplastic-VDoff.mph` — the two COMSOL models for
  the viscous-dissipation split (see below).
- `bioplastic-example.json` — the completed instance (validates against
  `../schema-comsol.json`).
- `results/` — example output: the SCES results `.json` and `.xlsx`.

## Pilot at a glance

- **Functional unit:** 1 kg of seaweed-based bioplastic extrudate at the factory
  gate. System boundary: gate-to-gate, extrusion only (screw motor + barrel
  heaters + process water).
- **The viscous-dissipation (VD) split:** the throughput and mechanical energy
  are read from the **VD-on** model; the heater energy from the **VD-off**
  model. The instance wires this through `comsol_models` (`vd_on`, `vd_off`) and
  each `comsol_output`'s `source` field; `__basis__` and `elec_mech` come from
  `vd_on`, `heat_thermal` from `vd_off`.
- **Design-space sweep:** screw speed (11 values, 120–180 RPM) × heater-
  temperature offset `DT_heat` (7 values, −15…+15 K) — a full-factorial 77-point
  grid.
- **LCIA method:** ReCiPe 2016 v1.03, midpoint (H), set in the instance's
  `run.lcia_method`.
- **CE indicators (ISO 59020):** the energy/water intensities (I_EI, I_WI).

## How to run it

1. Download the Zenodo deposit and unzip it.
2. Place `bioplastic-example.json` and `lci-model-bioplastic.py` **in the same
   directory** (the connector imports the LCI model from the instance's directory),
   and verify that the two `.mph` paths in the instance point at the downloaded
   models.
3. Verify that the Brightway project named in the instance's `run.project`
   exists, with ecoinvent + the LCIA methods imported — see `../../lca/README.md`.
4. From that directory, point the connector at the instance:

   ```bash
   python ../sces-comsol-connector.py bioplastic-example.json --schema ../schema-comsol.json
   ```

   This drives COMSOL per design point and writes a timestamped
   `Bioplastic producer_SCES_results_*.json` and `.xlsx`.
   To perform connector validation without COMSOL or Brightway, add `--self-test`.

**Prerequisites:** COMSOL Multiphysics with `comsolbatch` (batch licence),
Python 3.12, the connector requirements (`pip install -r ../requirements.txt`),
and the Brightway project above.

## Version pairing

- Connector / schema: `sces-service` repository tag `<fill in — e.g. v1.0>`.
- Example data: Zenodo version `<fill in — e.g. v1.0>`.

Reproduce with a matching code tag and Zenodo version; mixing a newer connector
with an older instance is not guaranteed to run.
