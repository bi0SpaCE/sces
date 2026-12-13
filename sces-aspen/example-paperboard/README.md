# Example — Paperboard producer (SCES Aspen)

A worked, end-to-end example of the SCES Aspen pipeline for the **paperboard
producer** pilot: a single-batch run producing LCA impacts and ISO 59020
circular-economy indicators for the production of recycled paperboard.

The connector and schema are in the parent directory (`../`). The example's
pilot-specific artifacts are hosted on **Zenodo**.

## Zenodo deposit

> **DOI:** [10.5281/zenodo.25054270](https://doi.org/10.5281/zenodo.25054270)

The deposit contains:

- `lci-model-paperboard.py` — the pilot LCI model (per-FU normalisation,
  ecoinvent background, circularity calculations).
- the Aspen `.bkp` model file(s) (`paperboard-model-baseline.bkp`, and
  `paperboard-model-reuse.bkp` for the design-space variant).
- `paperboard-example.json` — the completed instance (validates against
  `../schema-aspen.json`).
- `results/` — example output: the SCES results `.json` and `.xlsx`.

## Pilot at a glance

- **Functional unit:** 1 tonne of recycled paperboard.
- **Electricity:** Swedish grid (SE-SE3), selected by the batch month to
  capture seasonal variation.
- **CE indicators (ISO 59020):** water reuse ratio (R_WRR) and the other
  indicators marked applicable in the instance; resource-outflow and economic
  indicators are out of scope under the cradle-to-gate boundary.

## How to run it

1. Download the Zenodo deposit and unzip it.
2. Place `paperboard-example.json` and `lci-model-paperboard.py` **in the same
   directory** (the connector imports the LCI model from the instance's directory).
3. Verify that the Brightway project named in the instance's `run.project`
   exists, with ecoinvent + the LCIA methods imported — see `../../lca/README.md`.
4. From that directory, point the connector at the instance:

   ```bash
   python ../sces-aspen-connector.py paperboard-example.json --schema ../schema-aspen.json
   ```

   This writes a timestamped `paperboard_SCES_results_*.json` and `.xlsx`.
   To perform connector validation without Aspen or Brightway, add `--self-test`.

**Prerequisites:** Windows + Aspen Plus V14, Python 3.12, the connector
requirements (`pip install -r ../requirements.txt`), and the Brightway project
above.

## Version pairing

- Connector / schema: `sces-service` repository tag `<fill in — e.g. v1.0>`.
- Example data: Zenodo version `<fill in — e.g. v1.0>`.

Reproduce with a matching code tag and Zenodo version; mixing a newer connector
with an older instance is not guaranteed to run.
