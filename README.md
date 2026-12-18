# sces
bi0SpaCE sustainability and circularity estimation service

[![Code licence: Apache-2.0](https://img.shields.io/badge/code-Apache--2.0-2E6E65.svg)](LICENSE)
[![Data: CC BY 4.0](https://img.shields.io/badge/data-CC%20BY%204.0-2B3752.svg)](https://creativecommons.org/licenses/by/4.0/)
[![DOI](https://img.shields.io/badge/DOI-pending-lightgrey.svg)](https://doi.org/)

<!-- TODO: add the Zenodo DOI badge once minted. -->

The bi0SpaCE Sustainability and Circularity Estimation Service (SCES) computes relevant environmental sustainability and
circular economy indicators for a bio-based production process, **per production batch**, in a form that can
be reported in associated Digital Product Passports (DPPs). It takes a structured, per-batch description of a
process as an input and returns, for that batch:

- environmental impact indicator results for the 16 Environmental Footprint (EF 3.1) categories,
- relevant circular economy indicators based on ISO 59020:2024,
- a FAIR-compliant metadata header that makes each result self-describing.

The central design principle in SCES is the **separation of process representation from impact
assessment**. The output of any simulation or data-driven model is first converted into a *standardised
inventory*, which is then processed by a common assessment engine. The same engine can be adapted to
different bio-based processes, regardless of the software or the modelling approach used to describe its process.

This repository holds the SCES component of the bi0SpaCE project (Horizon Europe, Task 3.3), delivered
within deliverable **D3.3 Data-driven LCA & CE modelling framework** (Technical University of Denmark /
Aarhus University). The optimisation-under-uncertainty component (Task 3.4) is a separate component
and is documented in its own repository.

---

## Contents

1. [What SCES is for](#what-sces-is-for)
2. [Repository layout](#repository-layout)
3. [Quick start](#quick-start)
4. [Running SCES](#running-sces)
5. [Inputs: the JSON instance and schema](#inputs-the-json-instance-and-schema)
6. [Outputs: the result](#outputs-the-result)
7. [SCES architecture](#sces-architecture)
8. [Pilots](#pilots)
9. [Examples and reference checks](#examples-and-reference-checks)
10. [Adding a new pilot or connector](#adding-a-new-pilot-or-connector)
11. [Requirements and software versions](#requirements-and-software-versions)
12. [Limits and correct use](#limits-and-correct-use)
13. [How to cite](#how-to-cite)
14. [Licence and third-party content](#licence-and-third-party-content)
15. [Acknowledgement](#acknowledgement)

---

## What SCES is for

A central objective of bi0SpaCE WP3 is to give bio-based industries practical tools for measuring and
improving the environmental sustainability and circularity of their products at the level of individual production
batches, so that this information can be attached to a corresponding DPP. In practice, the operational
data available from a production line are rarely sufficient or directly usable for a complete
environmental sustainability and circularity assessment: some inventory flows are not measured, and others depend on
process conditions that can vary from one batch to the next.

SCES seeks to bridge this gap. It turns the available operational data — directly, or through a physics-based or
data-driven model — into a consistent life cycle inventory, and from that inventory it computes the
environmental sustainability and circularity indicators for the batch. SCES can be driven by the
bi0SpaCE Batch Digital Twin, which supplies the per-batch description and receives the computed indicators in return.

## Repository layout

SCES is organised as one **generic assessment engine** plus one **connector directory per modelling
approach**. The pilot-specific files (life cycle inventory models, completed instances, simulation models and example
results) are **not** stored in this repository — they are deposited on Zenodo.  Each
`example-*/` directory holds a short README with the corresponding Zenodo link.

```
.
├── README.md                     this file
├── LICENSE
├── pipeline.txt                  plain-text data-flow diagram
├── requirements.txt              umbrella package list for the whole service
├── SOFTWARE_VERSIONS.md          exact tested environment
│
├── lca/                          generic assessment engine (pilot-agnostic)
│   ├── lca-compute.py            Brightway2, EF 3.1 + ISO 59020
│   ├── README.md
│   └── requirements.txt
│
├── sces-aspen/                   connector for Aspen Plus pilots (COM automation)
│   ├── sces-aspen-connector.py
│   ├── schema-aspen.json
│   ├── README.md · requirements.txt · SOFTWARE_VERSIONS.md
│   ├── example-paperboard/       README → Zenodo deposit
│   └── example-boiler/           README → Zenodo deposit
│
├── sces-comsol/                  connector for COMSOL pilots (comsolbatch, no LiveLink)
│   ├── sces-comsol-connector.py
│   ├── schema-comsol.json
│   ├── README.md · requirements.txt · SOFTWARE_VERSIONS.md
│   └── example-bioplastic/       README → Zenodo deposit
│
├── sces-data/                    connector for data-driven (measured) pilots
│   ├── sces-data-connector.py
│   ├── schema-data.json
│   ├── README.md · requirements.txt · SOFTWARE_VERSIONS.md
│   └── example-beverage/         README → Zenodo deposit
│
└── tests/                        offline smoke tests (pytest), no ecoinvent/Aspen/COMSOL
    ├── test_pipeline.py          drives the whole pipeline through a toy pilot
    ├── conftest.py               and checks the results against known values
    ├── README.md
    └── fixtures/                 toy instance, stub LCI model, toy background setup
```

The pilot life cycle inventory (LCI) model referenced by each instance's `run.lci_model` (e.g. `lci-model-paperboard`) resides within the same Zenodo deposit as the populated instance; the connector resolves and imports this model from the local instance directory at runtime.

## Quick start

The quickest check needs **nothing external** — no ecoinvent, no Aspen, no COMSOL, no Zenodo download.
From the repository root, run the offline test suite:

```bash
pip install -r requirements.txt
pip install pytest
pytest
```

It drives the whole pipeline — the three connectors and the assessment engine — through a tiny toy pilot
and checks the results against known values, including a hand-checked climate-change figure. The first run
builds a small offline Brightway2 project (about a minute) and later runs are fast. See
[`tests/README.md`](tests/README.md) for details. This is the recommended way to confirm a working setup.

For a check closer to a real simulator run, the Aspen and COMSOL connectors each also have an offline
self-test that exercises the extraction, grouping and inventory logic with canned values, so the plumbing
can be checked **without Aspen, without COMSOL and without a Brightway project**. The self-test needs an
example instance, which lives in the pilot's Zenodo deposit (see the `example-*/README.md`).

```bash
python -m venv sces-env
source sces-env/bin/activate          # Windows: sces-env\Scripts\Activate.ps1
pip install -r requirements.txt

# download a pilot's Zenodo deposit (see sces-aspen/example-paperboard/README.md), then:
python sces-aspen/sces-aspen-connector.py paperboard-example.json --self-test
```

The self-test opens a stand-in session that returns fixed node values, runs the extraction and the
inventory build, and prints the raw inventory. It does not call the assessment engine. The data connector
has no `--self-test`; use `--inventory-only` to print the inventory it builds from the measured data.

## Running SCES

Executing a run requires the pilot's model (or data), a Brightway2 project with the background database, and the
pilot LCI model named in the instance. Connectors share a consistent invocation pattern tailored to each connector's schema:

```bash
# single batch — one production batch described by one instance
python sces-aspen/sces-aspen-connector.py paperboard-example.json --schema sces-aspen/schema-aspen.json

# design-space sweep — the instance carries a non-empty design_space block
python sces-aspen/sces-aspen-connector.py paperboard-example-designspace.json --schema sces-aspen/schema-aspen.json

# extraction only — open the model, run, print the raw inventory, no LCA
python sces-aspen/sces-aspen-connector.py paperboard-example.json --inventory-only
```

SCES can be run in two modes, differentiated by the following instances:

- **Single batch** — the instance describes one production batch and SCES returns one result. This 
  mode generates the relevant indicators for reporting in a DPP.
- **Design-space sweep** — the instance defines a design space (process parameters and the ranges of
  values they may take); SCES runs the model once per combination and returns a result for every point.
  These results are the input to the separate optimisation-under-uncertainty component.

## Inputs: the JSON instance and schema

The input to SCES is a single structured instance file, in JSON format, that describes one production
batch and conforms to a predefined schema. The schema exists in three variants — one per connector type —
which share a common core and differ only in the part describing how the model is executed and read.

Common fields (all variants):

| Field | Meaning |
|---|---|
| `schema_version` | version of the schema the instance was written against |
| `pilot` | a generic product/process label (not a company name) |
| `run` | Brightway project, ecoinvent version and system model, LCIA method, and the pilot LCI model to use |
| `lca_script` | the generic compute entry point (`lca-compute.py`) |
| `ce_indicators` | the ISO 59020 indicators to compute, each flagged applicable or not for this pilot |
| `provenance` *(optional)* | who prepared the instance and from what data (traceability for the DPP) |
| `fair` *(optional)* | FAIR publication settings for the result dataset (access, licence, data type) |

Connector-specific part:

| Variant | Model / data | Inputs set | Outputs read |
|---|---|---|---|
| Aspen | `aspen_model_file` | `aspen_inputs` | `aspen_nodes` |
| COMSOL | `comsol_model_file` + `comsol_run` | `comsol_inputs` | `comsol_outputs` (exported CSV) |
| Data-driven | `data` (file or records) | — | `flows` (data columns) |

Each output flow carries its **direction** relative to the system boundary (`input`, `output`,
`internal`), which is the basis for the circular-economy in/out accounting. The production basis of the
batch is marked by the reserved flow `__basis__` (Aspen/COMSOL) or the `data.production` block
(data-driven).

> **Note.** The functional unit, the per-unit normalisation and the links to the background datasets are
> defined in the **pilot LCI model**, not in the instance. The instance describes the batch and the run;
> the LCA logic is implemented in the LCI model.

## Outputs: the result

Each run produces a result for the batch, written both as a **JSON file** and as an **Excel spreadsheet**.
The result contains:

- the environmental impact indicator results for the 16 EF 3.1 categories, each with its unit,
- the applicable ISO 59020 circular economy indicators, each with its unit,
- a FAIR-compliant metadata header: project and grant agreement number, the tool and method used, the 
  ecoinvent version and system model, the data licence and access level, and the information that identifies 
  the batch and the run (batch identifier, pilot, functional unit, generation time).

Each applicable indicator is either computed or, when its input data are missing, reported as
not-computed, so that any gap remains visible rather than being silently dropped. A design-space sweep
writes one result per point (an Excel plus a JSON object containing `results` and `failures`).

## SCES architecture

```
Batch DT ──▶ JSON instance ──▶ connector ──▶ standardised inventory ──▶ pilot LCI model ──▶ assessment engine ──▶ results ──▶ Batch DT
                               (per approach)   (common interface)      (pilot-specific)    (generic)            (JSON + Excel)
```

See `pipeline.txt` for the full plain-text data-flow diagram.

1. **Connector** — connects the process simulation to inventory estimation. It depends on how a process
   is represented. For example, the Aspen connector drives the model through a live connection with ASPEN
   Plus; the COMSOL connector runs COMSOL Multiphysics as a single batch job and reads the exported CSV;
   the data-driven connector loads the measured batch data. In every case it returns raw values, without
   unit conversion or normalisation. Each connector serves a specific type of simulation software.
2. **Standardised inventory** — a simulation-agnostic set of named flows, each specifying the flow
   type, value and direction (input/output), plus the production basis. Everything downstream of it
   is independent of the originating software.
3. **Pilot LCI model** — the pilot-specific part of the computation which turns the raw flows into a
   complete life cycle inventory model: unit conversions, normalisation to the functional unit, and
   the links to the ecoinvent background datasets. It also prepares the raw quantities the
   circular economy indicators need.
4. **Assessment engine** (`lca-compute.py`) — identical for each case. It writes the foreground to
   Brightway2, runs the life cycle impact assessment (EF 3.1), and applies the ISO 59020 formulas to
   obtain the circularity indicators from the same inventory.

## Pilots

As a demonstration of the SCES, four pilot-relevant cases are implemented, one per modelling approach. 
Note that they do not model the exact processes/products from the bi0SpaCE pilots (for confidentiality
reasons). Rather they represent generic products/processes relevant to specific industry sectors.

| Pilot | Sector | Modelling approach | Connector | Status |
|---|---|---|---|---|
| Paperboard producer | Recycled paperboard | Physics-based (Aspen Plus) | Aspen | Implemented |
| Heat supplier | Power-to-heat (electric boiler) | Physics-based (Aspen Plus) | Aspen | Implemented |
| Bioplastic producer | Seaweed-based bioplastic | Physics-based (COMSOL) | COMSOL | Implemented |
| Beverage producer | Beverage | Data-driven (measured) | Data-driven | Implemented |

## Examples and reference checks

SCES is a modelling and assessment pipeline rather than a predictive model, so it is validated by
reproducible reference runs rather than by an error table:

- the connector **self-test** reproduces a fixed raw inventory from synthetic values (independent of
  Aspen, COMSOL, and Brightway);
- each pilot has a **worked example** — a completed instance plus a known-good reference result (impacts and
  circularity indicators) — deposited on Zenodo, which a run should reproduce for the same instance and
  background database. See each `sces-*/example-*/README.md` for the deposit and the run command.

## Adding a new pilot or connector

The architecture is designed to be extended without needing to modify the assessment engine.

- **A new pilot on an existing connector** needs (1) a completed JSON instance against the relevant
  schema and (2) a pilot LCI model (`lci-model-<pilot>.py`) that maps the standardised inventory onto the
  foreground inventory, functional unit and background datasets. 
- **A new connector** (a new simulator) needs a connector that reads its own schema variant, runs the
  model, and returns a standardised inventory in the common form. Everything downstream is reused
  unchanged.

## Requirements and software versions

SCES runs on **Python 3.10** (CPU only). The exact tested versions are pinned in
[`requirements.txt`](requirements.txt) (an umbrella list for the whole service) and documented in
[`SOFTWARE_VERSIONS.md`](SOFTWARE_VERSIONS.md). Each component directory also carries a **scoped**
`requirements.txt` for installing only that connector. The main dependencies are:

| Software | Use |
|---|---|
| brightway2 / bw2calc | LCA engine and LCIA |
| ecoinvent (3.5, cutoff) | background database (user-provided, see licence) |
| jsonschema | mandatory instance validation |
| openpyxl | Excel output (and reading `.xlsx` batch data) |
| pandas | required by the data connector; CSV fallback output for the others |
| pywin32 | **Aspen only** — COM automation (Windows + Aspen Plus) |
| COMSOL (`comsolbatch`) | **COMSOL only** — batch execution (no LiveLink) |

```bash
pip install -r requirements.txt
```

Running the offline test suite additionally needs `pytest` (`pip install pytest`); it is a test-only
dependency and is not required to run SCES. See [`SOFTWARE_VERSIONS.md`](SOFTWARE_VERSIONS.md) for the full
environment, the process simulators (Aspen Plus, COMSOL) and the background database.

## Limits and correct use

- The **Aspen** connector requires Windows with Aspen Plus installed and uses COM automation; it cannot
  run on a machine without Aspen.
- The **COMSOL** connector drives the model through `comsolbatch` (no LiveLink) and reads the CSV the model
  exports; the model's Export node must be configured to write that file.
- The **data-driven** connector is pure Python and runs on any OS; it reads measured data and launches no
  external program.
- **ecoinvent is not included** and must be installed into the user's own Brightway2 project (see Licence).
- The **Batch Digital Twin interface** is specified but **not yet implemented**; it is the intended mode
  of integration, not a working component of this release.
- The foreground is modelled **gate-to-gate**, with upstream inputs included through the background
  database (to be extended to a full cradle-to-gate foreground); outflow-side circularity indicators are
  out of scope.

## How to cite

Please cite the deliverable and, once minted, the SCES dataset:

> Pitsios M. & Ramanujan D. (2026). bi0SpaCE Sustainability and Circularity Estimation Service: D3.3 Data-driven
  LCA & CE modelling framework. `https://cordis.europa.eu/project/id/101182453/results`. 

Each pilot's worked example (filled instance, LCI model and reference result) is deposited separately on
Zenodo; see the relevant `sces-*/example-*/README.md` for its citation and DOI.

The circular economy indicators follow:

> International Organization for Standardization (2024). *ISO 59020:2024 — Circular economy — Measuring and assessing circularity performance.*

## Licence and third-party content

- **Code:** Apache License 2.0, see [LICENSE](LICENSE).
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
