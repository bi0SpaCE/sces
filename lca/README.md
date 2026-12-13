# `lca/` — Generic LCA & circularity computation

This directory contains the **pilot-agnostic core** of the Sustainability and
Circularity Estimation Service (SCES): `lca-compute.py`.

`lca-compute.py` takes a finished **Life Cycle Inventory (LCI)** — built by a
pilot-specific LCI model — and performs only the pure calculation: it writes the
foreground to Brightway2, runs the Life Cycle Impact Assessment (LCIA), applies
the ISO 59020 circularity formulas, and returns a FAIR-tagged result.

It contains **no** pilot knowledge — no ecoinvent dataset names, no
stoichiometry, no scenario definitions. All of that is defined in the pilot LCI
models (`lci-model-<pilot>.py`), which are imported at run time. One LCA layer
therefore serves every pilot, regardless of the modelling tool.

---

## Where it sits in the pipeline

```
 pilot instance (JSON)
        │
        ▼
 connector            (sces-aspen / sces-comsol / sces-data)
   reads the instance, runs the model / reads the data,
   assembles a RAW inventory, then calls:
        │
        ▼
 lca-compute.py : run(inventory, scenario, meta)
   ├─ imports the pilot LCI model named in meta["run"]["lci_model"]
   ├─ the pilot LCI model's build(inventory, scenario, meta) -> LCI
   └─ compute(LCI) -> result
        │
        ▼
 result  (FAIR metadata + impacts + units + circularity indicators)
```

The **LCI model** does the pilot knowledge (per-FU normalisation, unit and
stoichiometric conversions, the background datasets, the raw circular-economy
quantities). **`lca-compute.py`** does the generic calculation. This separation is
the central design principle of SCES.

> The pilot LCI models (`lci-model-<pilot>.py`) and example instances are **not**
> in this repository; they are deposited per pilot on Zenodo (see each
> connector's example directory). Only the generic core is included here.

---

## What `lca-compute.py` does

1. **Writes the foreground database** (`LCI["foreground"]`) to Brightway2.
2. **Runs the LCIA** across the selected method family:
   * `EF v3.1` (default) → the 16 Environmental Footprint (PEF) categories;
   * `ReCiPe 2016 v1.03, midpoint` → 18 midpoint categories (Hierarchist by
     default; Individualist/Egalitarian and the `no LT` variant are selectable
     from the method string). Endpoint is out of scope and raises.
3. **Applies the ISO 59020:2024 circularity formulas** to the raw CE quantities,
   for the indicators the pilot marked `applicable: true`.
4. **Returns a FAIR-tagged result** — a standard metadata header, the impacts and
   their units, and the circularity indicators.

---

## Input — the LCI hand-off object

`compute()` consumes the object a pilot LCI model returns:

```python
LCI = {
    "foreground": {"db_name": "<pilot>", "data": {<activity>: {...}, ...}},
    "functional_unit": {"activity": ("<pilot>", "<code>"), "amount": <float>},
    "ce_flows": {"energy_MJ": ..., "water_m3": ..., "renewable_fraction": ...},
    "meta": {"project", "lcia_method", "ce_indicators", "batch_id",
             "scenario", "month", "functional_unit"},
}
```

Every reference inside `data` is already a resolved `(database, code)` key.

---

## Output — the result object

```python
{
  "metadata": { project, grant_agreement, keywords, data_type, tool,
                tool_reference, dataset_version, access, license, pilot,
                functional_unit, lcia_method, ecoinvent_version, system_model,
                brightway_project, lci_model, batch_id, scenario, month,
                generated_utc },
  "impacts": { "<category>": <score>, ... },
  "ce":      { "<ISO 59020 code>": <value>, ... },
  "ce_not_computed": [ { "code", "reason" }, ... ],
  "units":   { "impacts": {...}, "ce": {...} },
}
```

The **FAIR metadata header** (bi0SpaCE DMP, D1.5 §2.5) makes every output
Findable (project + keywords), Interoperable (data type, GA number, tool id,
version) and Reusable (licence, units, full provenance). Publication fields
(`access`, `license`, `keywords`, …) default here and can be overridden per
pilot through the instance's optional `fair` block.

---

## Circularity indicators (ISO 59020:2024)

The formula registry is generic and in one place. Each pilot enables only the
indicators it computes; the rest are left out. Supported codes include the
energy/water intensities (`I_EI`, `I_WI`), the renewable energy share (`P_REN`),
the water reuse ratio (`R_WRR`), and the resource-inflow/outflow and economic
indicators of ISO 59020 Annex A, plus the Annex-B process intensities.

---

## Entry points

```python
# generic core: run the LCIA + CE on a finished LCI
compute(lci, meta=None) -> result

# connector entry: import the pilot LCI model, build the LCI, then compute
run(inventory, scenario=None, meta=None) -> result
```

You normally do **not** call this file directly — the connectors call `run()`.

---

## Prerequisites

* Python ≥ 3.8 and the packages in [`requirements.txt`](requirements.txt).
* A **Brightway2 project** named as the instance's `run.project`
  (e.g. `paperboard_LCA`), containing **ecoinvent 3.5** (cut-off / cutoffV2) and
  the **`biosphere3`** biosphere. `lca-compute.py` resolves names → keys and runs
  the LCIA there, so it **cannot run without this background set up**.
* **ecoinvent is a licensed database** and is not distributed with this
  repository — see `requirements.txt`.

---

## Initial Brightway project setup

`lca-compute.py` needs a Brightway2 project that already contains `biosphere3` and
your licensed **ecoinvent 3.5**. You set this up once, before any run.

> **ecoinvent is licensed.** You supply your own copy — download the release
> from your ecoinvent account and extract it; the importer below points at the
> extracted `datasets` directory. We can neither distribute it nor link to it.

Using the classic `bw2io` ecospold2 importer (matches the `brightway2` stack
these scripts use):

```python
import brightway2 as bd
from bw2io import SingleOutputEcospold2Importer

PROJECT = "paperboard_LCA"              # must match the instance's run.project
EI_NAME = "ecoinvent 3.5 cutoffV2"      # must match run.ecoinvent_version + system_model
EI_DATASETS = r"C:\path\to\ecoinvent 3.5 cutoffV2\datasets"   # your extracted licence

bd.projects.set_current(PROJECT)
bd.bw2setup()                           # installs biosphere3 + the LCIA methods

imp = SingleOutputEcospold2Importer(EI_DATASETS, EI_NAME)
imp.apply_strategies()
imp.statistics()                        # check the link rate
if imp.all_linked:                      # only write if everything linked cleanly
    imp.write_database()
```

Two names must line up exactly, or the LCA won't find the background:

* **The database name** `EI_NAME` has to equal what the pilot LCI model builds,
  i.e. `"ecoinvent <ecoinvent_version> <system_model>"`. In this project that is
  `"ecoinvent 3.5 cutoffV2"` for the paperboard pilot and `"ecoinvent 3.5 cutoff"`
  for the others — so match it to each instance's `run`.
* **The project name** `PROJECT` has to equal the instance's `run.project`
  (`paperboard_LCA`, `boiler_LCA`, `beverage_LCA`, `bioplastic_LCA`).

**Shortcut:** import ecoinvent once into one project, then duplicate it to the
other pilot names instead of importing four times:

```python
bd.projects.set_current("paperboard_LCA")
bd.projects.copy_project("boiler_LCA", switch=True)   # repeat for the others
```

**Notes**
* `bw2setup()` installs `biosphere3` and a standard set of LCIA methods. Make
  sure your `bw2io` version ships **EF v3.1** and **ReCiPe 2016 v1.03 (midpoint)**
  (the methods these scripts select); if not, update `bw2io` or import those
  methods separately.
* If you obtained ecoinvent through the newer **`ecoinvent_interface`** package,
  you can import it that way instead — the only requirement is that the resulting
  database ends up named as `EI_NAME` above.
