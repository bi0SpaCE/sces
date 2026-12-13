# SCES — COMSOL connector

Generic connector for **COMSOL-based pilots** in the bi0SpaCE SCES component
(Sustainability and Circularity Estimation Service), Deliverable **D3.3 —
Data-driven LCA & CE modelling framework**. The corresponding connector to the Aspen implementation, adapted for COMSOL-based pilots.

One connector serves every COMSOL pilot; nothing in it is pilot-specific. The
pilot-specific parts — the COMSOL model(s), the LCI model, the completed instance
and the example results — are **not** in this repository. They are deposited on
Zenodo, one deposit per pilot (see `example-bioplastic/`).

---

## Directory contents

| File | Purpose |
|------|---------|
| `sces-comsol-connector.py` | The connector. Reads a JSON instance, drives COMSOL in batch mode, reads the exported CSV(s), and hands the raw inventory to the generic LCA compute. |
| `schema-comsol.json` | JSON Schema the instance is validated against. A pilot fills one instance of this schema. |
| `requirements.txt` | Python dependencies for the connector only. |
| `SOFTWARE_VERSIONS.md` | Exact COMSOL / OS / Python versions the connector was tested with. |
| `example-bioplastic/` | Zenodo link + run notes for the bioplastic-producer example. |

---

## Where the connector sits in the pipeline

```
JSON instance (schema-comsol.json)
        │
        ▼
sces-comsol-connector.py
   run comsolbatch → read exported CSV(s) → raw inventory
        │
        ▼
../lca/lca-compute.py        (generic, pilot-agnostic)
   imports the pilot LCI model named in run.lci_model
        │
        ▼
lci-model-<pilot>.py         (per-FU normalisation, background system, circularity calculations)
        │
        ▼
result  →  timestamped JSON + Excel
```

The connector does **no** unit conversion or normalisation. It drives COMSOL and
reads the exported CSV columns. All per–functional-unit normalisation, unit
conversion, the background (ecoinvent) system and the circular-economy indicator
circularity calculations are implemented in the **pilot LCI model**; the LCIA and CE computation is implemented in the
generic `lca-compute`.

### How COMSOL is driven

COMSOL is run in **batch mode** (`comsolbatch.exe`, **no LiveLink**). For each
run the connector builds the `comsolbatch` command line from the instance —
setting the model parameters with `-pname` / `-plist` — COMSOL solves and its
Export node writes a CSV, and the connector reads the requested columns from that
CSV (by column index, or by header name in a sweep). Because it shells out to
`comsolbatch`, it is **not** tied to Windows COM the way the Aspen connector is.

---

## Three run modes

The connector picks the mode from the instance:

- **Single run** — no `design_space` and no `sweep`. Run COMSOL once with the
  `comsol_inputs` values, read the CSV, one LCA, one timestamped JSON + Excel.
- **Live design-space sweep** — a non-empty `design_space` block. The connector
  expands the parameter grid and drives COMSOL itself for every point (running
  `comsolbatch` once per model source), reads each CSV, builds the inventory,
  runs the LCA and records a row. One Excel + JSON for the whole grid. Failed
  points are logged and skipped so a long run never dies on one point.
- **CSV design-space sweep** — a `sweep` block (COMSOL already ran the grid and
  exported the multi-row CSV(s)); the connector only reads the CSV(s) and runs
  the LCA per row (no COMSOL launched). Useful to re-run the LCA from
  pre-computed CSVs.

If both `design_space` and `sweep` are present, the live design-space mode wins.

### Multi-source reads (the bioplastic split)

A pilot can read different flows from different model files. The bioplastic
producer takes the throughput and the mechanical energy from the
viscous-dissipation-**ON** model and the heater energy from the
viscous-dissipation-**OFF** model. Each model file (or sweep CSV) is a named
*source*, and each `comsol_output` names the source it is read from via its
`source` field. With no sources configured, the connector uses the standard single-file
behaviour.

---

## Running an example requires two sources

Because the pilot-specific files are on Zenodo, a run assembles material from
**two** places:

- **this repository (GitHub):** `sces-comsol-connector.py`, `schema-comsol.json`
  and `../lca/lca-compute.py`;
- **the pilot's Zenodo deposit:** `lci-model-<pilot>.py`, the COMSOL `.mph`
  model(s), the completed `<pilot>-example.json` instance and the example results.

Place the instance and its `lci-model-<pilot>.py` **in the same directory** — the
connector adds the instance's directory to `sys.path`, so `lca-compute` can import
the pilot LCI model from there. `example-bioplastic/README.md` gives the exact
steps.

---

## Prerequisites

- **COMSOL Multiphysics** with a working `comsolbatch` (batch licence). Needed
  for a COMSOL execution (single run or COMSOL-driven sweep); a CSV sweep and `--self-test` do not
  need COMSOL. Tested with the version in `SOFTWARE_VERSIONS.md`.
- **A Brightway2 project** with `biosphere3`, an ecoinvent background and the
  LCIA methods imported — initial setup in `../lca/README.md`.
- Python 3.12 and the packages in `requirements.txt`.

```bash
pip install -r requirements.txt
```

---

## Usage

```bash
# Live design-space sweep (needs COMSOL + the .mph models + the Brightway project):
python sces-comsol-connector.py bioplastic-example.json --schema schema-comsol.json

# Build the inventory and print it; do not call the LCA script.
python sces-comsol-connector.py bioplastic-example.json --inventory-only

# Offline connector validation — no COMSOL, no Brightway (predefined test CSV values).
python sces-comsol-connector.py bioplastic-example.json --self-test
```

The schema is found automatically if `schema-comsol.json` sits next to the
instance or next to the connector; otherwise pass `--schema`.

---

## Filling the schema (overview)

`schema-comsol.json` is self-documenting (every field has a `description`). The
main blocks, and how they differ from the Aspen schema:

- **`pilot`** — a generic product/process label, **not** a company name.
- **`run`** — Brightway project, ecoinvent version + system model, LCIA method
  (`EF v3.1` default; the bioplastic example uses `ReCiPe 2016 … midpoint (H)`),
  and `lci_model` (e.g. `lci-model-bioplastic`). Identical to the Aspen schema.
- **`comsol_model_file`** + **`comsol_run`** — the `.mph` and how `comsolbatch`
  is called (`exe`, `job`, `result_csv`, optional `extra_args`, `timeout_s`).
- **`comsol_inputs`** — model parameters set per run via `-pname` / `-plist`
  (each `value[unit]`, e.g. `150[RPM]`).
- **`comsol_outputs`** — flows read from the exported CSV by column index
  (`csv_column`) or header name (`csv_header`); the production basis is the
  reserved flow `__basis__`. Each can name its `source`.
- **`comsol_models`** / **`default_source`** — named model files when flows come
  from several `.mph` (the VD-on / VD-off split).
- **`sweep`** / **`design_space`** / **`report_outputs`** — the sweep machinery.
- **`ce_indicators`** — the ISO 59020:2024 indicators and whether each applies.
- **`fair`** — publication settings for the result dataset (Zenodo access mode,
  licence, keywords).

---

## Output

Each run writes **new, timestamped** files (never overwrites a previous run):

- `<pilot>_SCES_results_<YYYYmmdd_HHMMSS>.json` — the full result(s).
- `<pilot>_SCES_results_<YYYYmmdd_HHMMSS>.xlsx` — a single-run vertical results
  sheet, or (for a sweep) a flat `Results` sheet with one row per design point.

---

## Repository context

This directory is one component of the **`sces-service`** repository. The generic
LCA compute it calls is located in the sibling `../lca/` directory. The Aspen- and
data-based pilots have their own connector directories (`sces-aspen/`, `sces-data/`)
built the same way.

Part of bi0SpaCE (Horizon Europe), Deliverable D3.3.
