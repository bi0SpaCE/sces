# SCES — data connector

Generic connector for **data-driven pilots** in the bi0SpaCE SCES component
(Sustainability and Circularity Estimation Service), Deliverable **D3.3 —
Data-driven LCA & CE modelling framework**. The data-driven counterpart to the Aspen
and COMSOL connectors: it reads **measured batch data** (not a simulation).

One connector serves every data-driven pilot; nothing in it is pilot-specific.
The pilot-specific parts — the LCI model, the completed instance and the example
results — are **not** in this repository. They are deposited on Zenodo, one
deposit per pilot (see `example-beverage/`).

---

## Directory contents

| File | Purpose |
|------|---------|
| `sces-data-connector.py` | The connector. Reads a JSON instance, loads the measured batch data, sums the flow columns, and hands the raw inventory to the generic LCA compute. |
| `schema-data.json` | JSON Schema the instance is validated against. A pilot fills one instance of this schema. |
| `requirements.txt` | Python dependencies for the connector only. |
| `SOFTWARE_VERSIONS.md` | Exact OS / Python / package versions the connector was tested with. |
| `example-beverage/` | Zenodo link + run notes for the beverage-producer example. |

---

## Where the connector sits in the pipeline

```
JSON instance (schema-data.json)  +  measured batch data (.csv / .xlsx / embedded records)
        │
        ▼
sces-data-connector.py
   load rows → sum each flow's columns → raw inventory (+ __basis__ = production)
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

The connector does **no** division or normalisation. It sums the flow columns
and passes the raw totals plus the production basis (`__basis__`). All per–
functional-unit normalisation, unit conversion, the background (ecoinvent) system
and the circularity calculations are implemented in the **pilot LCI model**; the
LCIA and CE computation is implemented in the generic `lca-compute`.

### Two data modes

The connector reads `data.mode` from the instance:

- **`per_batch`** — one inventory and one LCA/CE result **per data row** (that
  row's summed flows + the row's production as the basis). The SCES
  one-result-per-batch model.
- **`aggregate`** — one inventory from **all rows'** summed flows + total
  production as the basis → one representative result (e.g. an annual figure).

A pilot can also list **`scenarios`** (named background mixes, e.g. electricity
mixes); the connector runs one result per batch × scenario. The scenario names
are *defined* in the pilot LCI model — only the selection is specified in the instance.

---

## Running an example requires two sources

Because the pilot-specific files are on Zenodo, a run assembles material from
**two** places:

- **this repository (GitHub):** `sces-data-connector.py`, `schema-data.json`
  and `../lca/lca-compute.py`;
- **the pilot's Zenodo deposit:** `lci-model-<pilot>.py`, the completed
  `<pilot>-example.json` instance (and its data file, if the instance points at
  one rather than embedding records) and the example results.

Place the instance and its `lci-model-<pilot>.py` **in the same directory** — the
connector adds the instance's directory to `sys.path`, so `lca-compute` can import
the pilot LCI model from there. `example-beverage/README.md` gives the exact
steps.

---

## Prerequisites

- **Python 3.12** and the packages in `requirements.txt` (`pandas` is required —
  it loads the batch data). The connector is pure Python and runs on any OS.
- **A Brightway2 project** with `biosphere3`, an ecoinvent background and the
  LCIA methods imported — initial setup in `../lca/README.md`.

```bash
pip install -r requirements.txt
```

---

## Usage

```bash
# Validate + build inventories + run the LCA script:
python sces-data-connector.py beverage-example.json --schema schema-data.json

# Test WITHOUT the LCA script (print the raw inventories + basis only):
python sces-data-connector.py beverage-example.json --inventory-only
```

The schema is found automatically if `schema-data.json` sits next to the
instance or next to the connector; otherwise pass `--schema`.

---

## Filling the schema (overview)

`schema-data.json` is self-documenting (every field has a `description`). The
main blocks:

- **`pilot`** — a generic product/process label, **not** a company name.
- **`run`** — Brightway project, ecoinvent version + system model, LCIA method
  (`EF v3.1` default), and `lci_model` (e.g. `lci-model-beverage`).
- **`lca_script`** — the generic compute to call (`lca-compute.py`).
- **`data`** — where the measured data comes from (`source.file` or embedded
  `source.records`), the `production` basis (a column or a constant), the
  `mode` (`per_batch` / `aggregate`), and optional per-row `batch_time`
  timestamps.
- **`flows`** — the inventory flows, each summing one or more data columns, with
  `kind` and `direction` (input/output/internal for CE in/out classification).
- **`scenarios`** — optional named background scenarios to run.
- **`ce_indicators`** — the ISO 59020:2024 indicators and whether each applies.
- **`fair`** — publication settings for the result dataset (Zenodo access mode,
  licence, keywords).

---

## Output

Each run writes **new, timestamped** files (never overwrites a previous run):

- `<pilot>_SCES_results_<YYYYmmdd_HHMMSS>.json` — the full result(s).
- `<pilot>_SCES_results_<YYYYmmdd_HHMMSS>.xlsx` — a vertical results sheet, one
  column per batch × scenario (run info, impacts, CE indicators).

---

## Repository context

This directory is one component of the **`sces-service`** repository. The generic
LCA compute it calls is located in the sibling `../lca/` directory. The simulation-fed
pilots have their own connector directories (`sces-aspen/`, `sces-comsol/`) built the
same way.

Part of bi0SpaCE (Horizon Europe), Deliverable D3.3.
