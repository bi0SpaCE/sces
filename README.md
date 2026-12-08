# sces-service
bi0SpaCE sustainability and circularity estimation service

[![Code licence: Apache-2.0](https://img.shields.io/badge/code-Apache--2.0-2E6E65.svg)](LICENSE)
[![Data: CC BY 4.0](https://img.shields.io/badge/data-CC%20BY%204.0-2B3752.svg)](https://creativecommons.org/licenses/by/4.0/)
[![DOI](https://img.shields.io/badge/DOI-pending-lightgrey.svg)](https://doi.org/)

<!-- TODO: confirm the code licence and add the Zenodo DOI badge once minted. -->

The Sustainability and Circularity Estimation Service (SCES) computes the environmental and
circularity indicators of a bio-based production process, **per production batch**, in a form that can
be reported in a Digital Product Passport (DPP). It takes a structured, per-batch description of a
process as input and returns, for that batch:

- the environmental impacts for the 16 Environmental Footprint (EF 3.1) categories,
- the circularity indicators of ISO 59020:2024 that apply to the pilot,
- a FAIR metadata header that makes each result self-describing.

Its central design principle is the **separation of the process representation from the impact
assessment**. The output of any simulation or data-driven model is first converted into a *standardised
inventory*, which is then processed by a single, common assessment engine. The same engine therefore
serves every pilot, regardless of the software or the modelling approach used to describe its process.

This repository holds the SCES component of the bi0SpaCE project (Horizon Europe, Task 3.3), delivered
with deliverable **D3.3 Data-driven LCA & CE modelling framework** (Technical University of Denmark /
Aarhus University, M24). The optimisation-under-uncertainty component (Task 3.4, OptiUncertainty) is a
separate component and is documented in its own repository.

---

## Contents

1. [What SCES is for](#what-sces-is-for)
2. [Repository layout](#repository-layout)
3. [Quick start: the offline self-test](#quick-start-the-offline-self-test)
4. [Running SCES](#running-sces)
5. [Inputs: the JSON instance and schema](#inputs-the-json-instance-and-schema)
6. [Outputs: the result](#outputs-the-result)
7. [How SCES works](#how-sces-works)
8. [Pilots](#pilots)
9. [Validation and reference checks](#validation-and-reference-checks)
10. [Adding a new pilot or connector](#adding-a-new-pilot-or-connector)
11. [Requirements and software versions](#requirements-and-software-versions)
12. [Limits and correct use](#limits-and-correct-use)
13. [How to cite](#how-to-cite)
14. [Licence and third-party content](#licence-and-third-party-content)
15. [Acknowledgement](#acknowledgement)

---

## What SCES is for

A central objective of bi0SpaCE WP3 is to give bio-based industries practical tools for measuring and
improving the sustainability and circularity of their products at the level of individual production
batches, so that this information can be attached to the corresponding DPP. In practice, the operational
data available from a production line are rarely sufficient or directly usable for a complete
environmental and circularity assessment: some inventory flows are not measured, and others depend on
process conditions that vary from one batch to the next.

SCES bridges this gap. It turns the available operational data — directly, or through a physics-based or
data-driven model — into a consistent life cycle inventory, and from that inventory it computes the
environmental and circularity indicators for the batch. In routine operation it is driven by the
Batch Digital Twin, which supplies the per-batch description and receives the indicators in return.

## Repository layout

```
.
├── README.md                     this file
├── LICENSE
├── requirements.txt              Python packages for SCES
│
├── connectors/
│   ├── SCES_Aspen_Connector.py   generic connector for Aspen Plus pilots (COM automation)
│   ├── SCES_COMSOL_Connector.py  generic connector for COMSOL pilots (comsolbatch, no LiveLink)
│   └── SCES_Data_Connector.py    generic connector for data-driven (measured) pilots
│
├── schemas/
│   ├── schema_aspen.json         JSON schema for an Aspen-based pilot instance
│   ├── schema_comsol.json        JSON schema for a COMSOL-based pilot instance
│   └── schema_data.json          JSON schema for a data-driven pilot instance
│
├── LCA_compute.py                generic assessment engine (Brightway2, EF 3.1 + ISO 59020)
│
├── lci_models/
│   ├── LCI_model_paperboard.py      pilot LCI model — paperboard (Aspen)
│   ├── LCI_model_hotwater.py     pilot LCI model — hot water supply (Aspen)
│   ├── LCI_model_bioplastic.py     pilot LCI model — seaweed bioplastic (COMSOL)
│   └── LCI_model_beverage.py      pilot LCI model — beverage (data-driven)   [in progress]
│
├── examples/
│   ├── paperboard.json              example single-batch instance
│   ├── paperboard_designspace.json  example design-space sweep instance
│   ├── hotwater.json
│   └── bioplastic.json
│
└── docs/
    └── figure2_sces_architecture.png   architecture figure (see "How SCES works")
```

<!-- TODO: align the file names and folder structure with the actual repository (the pilot
     LCI model module named in each instance's run.lci_model must match the file here). -->

## Quick start: the offline self-test

Every connector has an offline self-test that exercises the extraction, grouping and inventory logic with
canned values, so the plumbing can be checked **without Aspen, without COMSOL and without a Brightway
project**. This is the fastest way to confirm an installation.

```bash
python -m venv sces-env
source sces-env/bin/activate          # Windows: sces-env\Scripts\Activate.ps1
pip install -r requirements.txt

# offline plumbing check (no Aspen, no Brightway)
python connectors/SCES_Aspen_Connector.py examples/paperboard.json --self-test
```

The self-test opens a stand-in session that returns fixed node values, runs the extraction and the inventory
build, and prints the raw inventory. It does not call the LCA engine.

## Running SCES

A real run needs the pilot's model (or data), a Brightway2 project with the background database, and the
pilot LCI model named in the instance.

```bash
# single batch — one real batch described by one instance
python connectors/SCES_Aspen_Connector.py examples/paperboard.json --schema schemas/schema_aspen.json

# design-space sweep — the instance carries a non-empty design_space block
python connectors/SCES_Aspen_Connector.py examples/paperboard_designspace.json --schema schemas/schema_aspen.json

# extraction only — open the model, run, print the raw inventory, no LCA
python connectors/SCES_Aspen_Connector.py examples/paperboard.json --inventory-only
```

The COMSOL and data-driven connectors are called the same way, each against its own schema
(`schema_comsol.json`, `schema_data.json`). SCES can be run in two modes, told apart by the instance:

- **Single batch** — the instance describes one production batch and SCES returns one result. This is the
  mode used to generate the indicators reported in the DPP.
- **Design-space sweep** — the instance defines a design space (process parameters and the ranges of values
  they may take); SCES runs the model once per combination and returns a result for every point. The
  generation of these results is performed by SCES; the optimisation that builds on them is Task 3.4.

## Inputs: the JSON instance and schema

The input to SCES is a single structured instance file, in JSON format, that describes one production
batch and conforms to a predefined schema. The schema exists in three variants — one per connector type —
which share a common core and differ only in the part describing how the model is executed and read.

Common fields (all variants):

| Field | Meaning |
|---|---|
| `schema_version` | version of the schema the instance was written against |
| `pilot` | pilot / company name |
| `run` | Brightway project, ecoinvent version and system model, LCIA method, and the pilot LCI model to use |
| `lca_script` | the generic compute entry point (`LCA_compute.py`) |
| `ce_indicators` | the ISO 59020 indicators to compute, each flagged applicable or not for this pilot |
| `provenance` *(optional)* | who prepared the instance and from what data (traceability for the DPP) |
| `fair` *(optional)* | FAIR publication settings for the result dataset (access, licence, data type) |

Connector-specific part:

| Variant | Model / data | Inputs set | Outputs read |
|---|---|---|---|
| Aspen | `aspen_model_file` | `aspen_inputs` | `aspen_nodes` |
| COMSOL | `comsol_model_file` + `comsol_run` | `comsol_inputs` | `comsol_outputs` (exported CSV) |
| Data-driven | `data` (file or records) | — | `flows` (data columns) |

Each output flow carries its **direction** relative to the system boundary (`input`, `output`, `internal`),
which is the basis for the circular-economy in/out accounting. The production basis of the batch is marked
by the reserved flow `__basis__` (Aspen/COMSOL) or the `data.production` block (data-driven).

> **Note.** The functional unit, the per-unit normalisation and the links to the background datasets are
> defined in the **pilot LCI model**, not in the instance. The instance describes the batch and the run;
> the LCA logic lives in the LCI model.

## Outputs: the result

Each run produces a result for the batch, written both as a **JSON file** and as an **Excel spreadsheet**.
The result contains:

- the environmental impacts for the 16 EF 3.1 categories, each with its unit,
- the applicable ISO 59020 circularity indicators, each with its unit,
- a FAIR metadata header: project and grant agreement number, the tool and method used, the ecoinvent
  version and system model, the data licence and access level, and the information that identifies the
  batch and the run (batch identifier, pilot, functional unit, generation time).

Each applicable indicator is either computed or, when its input data are missing, reported as
not-computed, so that any gap remains visible rather than being silently dropped. A design-space sweep
writes one result per point (a per-month Excel plus a JSON list of every point's full result).

## How SCES works

```
Batch DT ──▶ JSON instance ──▶ connector ──▶ standardised inventory ──▶ pilot LCI model ──▶ assessment engine ──▶ results ──▶ Batch DT
                               (per simulator)   (common interface)      (pilot-specific)    (generic)            (JSON + Excel)
```

![SCES architecture](docs/figure2_sces_architecture.png)

1. **Connector** — the only part that depends on how the process is represented. The Aspen connector drives
   the model through a live connection; the COMSOL connector runs it as a single batch job and reads the
   exported CSV; the data-driven connector loads the measured batch data. In every case it returns raw
   values, without unit conversion or normalisation. One connector serves every pilot of its type.
2. **Standardised inventory** — the common interface. A simulator-agnostic set of named flows, each with
   its raw value and direction, plus the production basis. Everything downstream of it is independent of
   the originating software.
3. **Pilot LCI model** — the only pilot-specific part of the computation. It turns the raw flows into a
   complete life cycle inventory: unit conversions, normalisation to the functional unit, and the links to
   the ecoinvent background datasets. It also prepares the raw quantities the circularity indicators need.
4. **Assessment engine** (`LCA_compute.py`) — identical for every pilot. It writes the foreground to
   Brightway2, runs the life cycle impact assessment (EF 3.1), and applies the ISO 59020 formulas to obtain
   the circularity indicators from the same inventory.

## Pilots

| Pilot | Sector | Modelling approach | Connector | Status |
|---|---|---|---|---|
| paperboard pilot | Paperboard | Physics-based (Aspen Plus) | Aspen | Implemented |
| hot-water pilot | Hot water supply | Physics-based (Aspen Plus) | Aspen | Implemented |
| bioplastic pilot | Seaweed bioplastic | Physics-based (COMSOL) | COMSOL | Implemented |
| beverage pilot | Beverage | Data-driven (measured) | Data-driven | In progress |

## Validation and reference checks

SCES is a modelling and assessment pipeline rather than a predictive model, so it is checked by
reproducible reference runs rather than by an error table:

- the connector **self-test** reproduces a fixed raw inventory from canned values (no Aspen, no Brightway);
- each implemented pilot has a **known-good reference result** (impacts and circularity indicators for a
  reference batch) that a run should reproduce for the same instance and background database.

<!-- TODO: add the reference instance + expected values per pilot, as a small table or a tests/ folder. -->

## Adding a new pilot or connector

The architecture is designed to be extended without touching the assessment engine.

- **A new pilot on an existing connector** needs only (1) a filled JSON instance against the relevant
  schema and (2) a pilot LCI model (`LCI_model_<pilot>.py`) that maps the standardised inventory onto the
  foreground inventory, functional unit and background datasets. Nothing in the connector or the engine
  changes.
- **A new connector** (a new simulator) needs a connector that reads its own schema variant, runs the
  model, and returns a standardised inventory in the common form. Everything downstream is reused unchanged.

## Requirements and software versions

SCES runs on **Python 3.10** (CPU only). The exact tested versions are pinned in
[`requirements.txt`](requirements.txt) and documented in
[`SOFTWARE_VERSIONS.md`](SOFTWARE_VERSIONS.md). The main dependencies are:

| Software | Use |
|---|---|
| brightway2 / bw2calc | LCA engine and LCIA |
| ecoinvent (3.5, cutoff) | background database (user-provided, see licence) |
| jsonschema | mandatory instance validation |
| openpyxl | Excel output |
| pandas *(optional)* | CSV fallback output |
| pywin32 | **Aspen only** — COM automation (Windows + Aspen Plus) |
| COMSOL (`comsolbatch`) | **COMSOL only** — batch execution (no LiveLink) |

Install the Python packages into a fresh environment (the tested setup is a conda environment with
Python 3.10):

```bash
pip install -r requirements.txt
```

See [`SOFTWARE_VERSIONS.md`](SOFTWARE_VERSIONS.md) for the full environment, the process simulators
(Aspen Plus, COMSOL) and the background database.

## Limits and correct use

- The **Aspen** connector requires Windows with Aspen Plus installed and uses COM automation; it cannot run
  on a machine without Aspen.
- The **COMSOL** connector drives the model through `comsolbatch` (no LiveLink) and reads the CSV the model
  exports; the model's Export node must be configured to write that file.
- **ecoinvent is not included** and must be installed into the user's own Brightway2 project (see Licence).
- The **Batch Digital Twin interface** is specified but **not yet implemented**; it is the intended mode of
  integration, not a working component of this release.
- The **beverage** data-driven pilot is in progress and not yet validated.
- The assessment boundary is **cradle-to-gate**; outflow-side circularity indicators are out of scope.

## How to cite

Please cite the deliverable and, once minted, the SCES dataset:

> bi0SpaCE (2026). *D3.3 Data-driven LCA & CE modelling framework.* Horizon Europe project 101182453.

> bi0SpaCE (2026). *SCES — Sustainability and Circularity Estimation Service* (Version 1.0) [Software/Data set]. Zenodo. <!-- TODO: add DOI -->

The circularity indicators follow:

> International Organization for Standardization (2024). *ISO 59020:2024 — Circular economy — Measuring and assessing circularity performance.*

## Licence and third-party content

- **Code:** Apache License 2.0, see [LICENSE](LICENSE). <!-- TODO: confirm -->
- **Result datasets:** CC BY 4.0.
- **ecoinvent:** licensed third-party database, **not redistributed** with this repository. Users must hold
  their own ecoinvent licence and import it into their Brightway2 project.
- **Brightway2 / bw2calc:** open-source LCA framework, under its own licence.

## Acknowledgement

This research was funded by the European Union's Horizon Europe research and innovation programme under
Grant Agreement No. 101182453 (bi0SpaCE — Industry 4.0 Enhanced Digital Product Passports and Circular
Economy Dataspaces for Sustainable Bio-Based Industries). Views and opinions expressed are, however, those
of the authors only and do not necessarily reflect those of the European Union or the European Research
Executive Agency (REA). Neither the European Union nor the granting authority can be held responsible for
them.
