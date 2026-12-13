# Example — Beverage producer (SCES data-driven)

A worked, end-to-end example of the SCES data-driven pipeline for the **beverage
producer** pilot: a measured-batch run producing LCA impacts and ISO 59020
circular-economy indicators for a ready-to-drink aloe vera beverage, under two
electricity scenarios.

The connector and schema are in the parent directory (`../`). The example's
pilot-specific content is hosted on **Zenodo**.

## Zenodo deposit

> **DOI:** [10.5281/zenodo.25055665](https://doi.org/10.5281/zenodo.25055665)


The deposit contains:

- `lci-model-beverage.py` — the pilot LCI model (per-FU normalisation, ecoinvent
  background, circularity calculations).
- `beverage-example.json` — the completed instance (validates against
  `../schema-data.json`). The example's batch data is **embedded** in the
  instance as `data.source.records`, so there is no separate data file; a real
  pilot can instead point `data.source.file` at a `.csv` / `.xlsx`.
- `results/` — example output: the SCES results `.json` and `.xlsx`.

## Pilot at a glance

- **Functional unit:** 1 litre of ready-to-drink aloe vera beverage at the
  factory gate.
- **Data mode:** `per_batch` — one LCA/CE result per data row (here, one example
  batch of 1200 L).
- **Scenarios (two runs per batch):** `national_grid` and `symbiosis_tenant`.
  The symbiosis-tenant mix is a wind/PV + grid blend; the published/example
  instance carries a **generic** mix (`run.electricity_mix`), with the actual production
  shares kept in the pilot's private instance.
- **LCIA method:** EF v3.1, set in the instance's `run.lcia_method`.
- **CE indicators (ISO 59020):** energy intensity (I_EI), water intensity (I_WI),
  renewable energy share (P_REN).

## How to run it

1. Download the Zenodo deposit and unzip it.
2. Place `beverage-example.json` and `lci-model-beverage.py` **in the same directory**
   (the connector imports the LCI model from the instance's directory).
3. Verify that the Brightway project named in the instance's `run.project`
   exists, with ecoinvent + the LCIA methods imported — see `../../lca/README.md`.
4. From that directory, point the connector at the instance:

   ```bash
   python ../sces-data-connector.py beverage-example.json --schema ../schema-data.json
   ```

   This runs both scenarios and writes a timestamped
   `Beverage producer_SCES_results_*.json` and `.xlsx`.
   To see the raw inventories without the LCA, add `--inventory-only`.

**Prerequisites:** Python 3.12, the connector requirements
(`pip install -r ../requirements.txt`), and the Brightway project above.

## Version pairing

- Connector / schema: `sces-service` repository tag `<fill in — e.g. v1.0>`.
- Example data: Zenodo version `<fill in — e.g. v1.0>`.

Reproduce with a matching code tag and Zenodo version; mixing a newer connector
with an older instance is not guaranteed to run.
