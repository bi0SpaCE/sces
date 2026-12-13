# Example — Heat supplier / electric boiler (SCES Aspen)

A worked, end-to-end example of the SCES Aspen pipeline for the **heat
supplier** pilot: an electric boiler supplying useful heat, with LCA impacts
and ISO 59020 circular-economy indicators.

The connector and schema are in the parent directory (`../`). The example's
pilot-specific artifacts are hosted on **Zenodo**.

## Zenodo deposit

> **DOI:** [10.5281/zenodo.25054750](https://doi.org/10.5281/zenodo.25054750)

The deposit contains:

- `lci-model-boiler.py` — the pilot LCI model (per-FU normalisation, ecoinvent
  background, circularity calculations).
- `boiler-model1.bkp` — the Aspen model file.
- `boiler-example.json` — the completed instance (validates against
  `../schema-aspen.json`).
- `results/` — example output: the SCES results `.json` and `.xlsx`.

## Pilot at a glance

- **Functional unit:** 1 MWh of useful heat.
- **Electricity:** a custom foreground mix (wind / PV + national grid). The
  published/example instance carries a **generic** mix; the actual production shares remain in
  the pilot's private instance. The mix can be overridden per run via the
  instance's `run.electricity_mix` block.
- **CE indicators (ISO 59020):** renewable energy share (P_REN) and the other
  indicators marked applicable in the instance.

## How to run it

1. Download the Zenodo deposit and unzip it.
2. Place `boiler-example.json` and `lci-model-boiler.py` **in the same directory**
   (the connector imports the LCI model from the instance's directory).
3. Verify that the Brightway project named in the instance's `run.project`
   exists, with ecoinvent + the LCIA methods imported — see `../../lca/README.md`.
4. From that directory, point the connector at the instance:

   ```bash
   python ../sces-aspen-connector.py boiler-example.json --schema ../schema-aspen.json
   ```

   This writes a timestamped `boiler_SCES_results_*.json` and `.xlsx`.
   To perform connector validation without Aspen or Brightway, add `--self-test`.

**Prerequisites:** Windows + Aspen Plus V14, Python 3.12, the connector
requirements (`pip install -r ../requirements.txt`), and the Brightway project
above.

## Version pairing

- Connector / schema: `sces-service` repository tag `<fill in — e.g. v1.0>`.
- Example data: Zenodo version `<fill in — e.g. v1.0>`.

Reproduce with a matching code tag and Zenodo version; mixing a newer connector
with an older instance is not guaranteed to run.
