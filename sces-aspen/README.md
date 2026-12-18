# SCES — Aspen connector

Generic connector for **Aspen Plus–based pilots** in the bi0SpaCE SCES
component (Sustainability and Circularity Estimation Service), Deliverable
**D3.3 — Data-driven LCA & CE modelling framework**.

One connector serves every Aspen pilot; nothing in it is pilot-specific. The
pilot-specific parts — the Aspen model, the LCI model, the completed instance and
the example results — are **not** in this repository. They are deposited on
Zenodo, one deposit per pilot (see `example-paperboard/` and
`example-boiler/`).

---

## Directory contents

| File | Purpose |
|------|---------|
| `sces-aspen-connector.py` | The connector. Reads a JSON instance, drives Aspen, extracts the raw inventory, and hands it to the generic LCA compute. |
| `schema-aspen.json` | JSON Schema the instance is validated against. A pilot fills one instance of this schema. |
| `requirements.txt` | Python dependencies for the connector only. |
| `SOFTWARE_VERSIONS.md` | Exact Aspen / OS / Python versions the connector was tested with. |
| `example-paperboard/` | Zenodo link + run notes for the paperboard example. |
| `example-boiler/` | Zenodo link + run notes for the heat-supplier (electric boiler) example. |

---

## Where the connector sits in the pipeline

```
JSON instance (schema-aspen.json)
        │
        ▼
sces-aspen-connector.py
   open Aspen → set inputs → run → read nodes → raw inventory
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

The connector does **not** convert or normalise extracted inventory values. It
does, however, convert extensive per-batch input totals to the per-hour rates
required by Aspen; power, explicit per-time rates, and setpoints are left
unchanged. All per–functional-unit normalisation, unit/stoichiometric conversion,
the background (ecoinvent) system and the circularity calculations are implemented
in the **pilot LCI model**; the LCIA and CE computation is implemented in the
generic `lca-compute`.

---

## Running an example requires two sources

Because the pilot-specific files are on Zenodo, a run assembles material from
**two** places:

- **this repository (GitHub):** `sces-aspen-connector.py`, `schema-aspen.json`
  and `../lca/lca-compute.py`;
- **the pilot's Zenodo deposit:** `lci-model-<pilot>.py`, the Aspen `.bkp`
  model, the completed `<pilot>-example.json` instance and the example results.

Place the instance and its `lci-model-<pilot>.py` **in the same directory** — the
connector adds the instance's directory to `sys.path`, so `lca-compute` can import
the pilot LCI model from there. Each `example-*/README.md` gives the exact
steps.

---

## Prerequisites

- **Windows + Aspen Plus** — the connector drives Aspen through COM
  (`pywin32`). It will not run on Linux/macOS. Tested with Aspen Plus V14; see
  `SOFTWARE_VERSIONS.md`.
- **A Brightway2 project** with the `biosphere3` database, an ecoinvent
  background and the LCIA methods already imported. Setting this up is a
  initial setup described in `../lca/README.md`.
- Python 3.10 and the packages in `requirements.txt`.

```bash
pip install -r requirements.txt
```

---

## Usage

```bash
# 1. Offline connector validation — no Aspen, no Brightway (predefined test node values).
python sces-aspen-connector.py <pilot>-example.json --self-test

# 2. Extraction only — open Aspen, run, print the raw inventory; no LCA.
python sces-aspen-connector.py <pilot>-example.json --inventory-only

# 3. Full run — Aspen + LCA, writes a timestamped JSON + Excel.
python sces-aspen-connector.py <pilot>-example.json --schema schema-aspen.json
```

The schema is found automatically if `schema-aspen.json` sits next to the
instance or next to the connector; otherwise pass `--schema`.

### Two run modes

The connector picks the mode from the instance's `design_space` block:

- **`design_space` absent or empty → single batch run.** The standard
  “run only the SCES component” path: a single production batch (timestamps come from the Batch
  DT), one LCA, one timestamped JSON + Excel.
- **`design_space` non-empty → design-space sweep.** The parameter grid is
  expanded and each point gets a new Aspen session (cold start + Reinit),
  its own run, extraction and LCA. Failed points are logged and skipped so the
  sweep continues. Output is one Excel workbook with one sheet per month when
  a `month` parameter is present, or a single `Runs` sheet otherwise, plus a
  JSON object containing `results` and `failures`.

---

## Filling the schema (overview)

`schema-aspen.json` is self-documenting (every field has a `description`). The
main blocks:

- **`pilot`** — a generic product/process label, **not** a company name.
- **`run`** — Brightway project, ecoinvent version + system model, LCIA method
  (`EF v3.1` default, `ReCiPe 2016 … midpoint` supported), and `lci_model`
  (the pilot LCI module name, e.g. `lci-model-paperboard`).
- **`aspen_model_file`** — path to the `.bkp`.
- **`lca_script`** — the generic compute to call (`lca-compute.py`).
- **`aspen_inputs`** — nodes to set before the run (with optional
  min/max/allowed bounds).
- **`aspen_nodes`** — nodes to read after the run, grouped by `flow`; the
  production basis is the reserved flow `__basis__`. `direction`
  (input/output/internal) feeds the CE in/out classification.
- **`ce_indicators`** — the ISO 59020:2024 indicators to compute and whether
  each applies to this pilot.
- **`batch`** — Batch DT timestamps (required for a single batch run only).
- **`design_space`** / **`report_outputs`** — only for a design-space sweep.
- **`fair`** — publication settings for the result dataset (Zenodo access
  mode, licence, keywords). Set `access` to match the pilot's data sensitivity.

---

## Output

Each single-batch run writes **new, timestamped** files (never overwrites a
previous run):

- `<pilot>_SCES_results_<YYYYmmdd_HHMMSS>.json` — the full result(s).
- `<pilot>_SCES_results_<YYYYmmdd_HHMMSS>.xlsx` — a readable vertical results
  sheet (run info, impacts, CE indicators).

A design-space sweep instead writes `<pilot>_designspace_runs.xlsx` and
`<pilot>_designspace_runs.json` by default, using the sheet layout described
above. These default sweep files may be overwritten by a later sweep; provide
an output prefix when separate sweep runs must be retained.

---

## Repository context

This directory is one component of the **`sces`** repository. The generic
LCA compute it calls is located in the sibling `../lca/` directory. The COMSOL- and
data-based pilots have their own connector directories (`sces-comsol/`,
`sces-data/`) built the same way.

Part of bi0SpaCE (Horizon Europe), Deliverable D3.3.
