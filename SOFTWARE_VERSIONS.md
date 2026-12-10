# Software versions

bi0SpaCE T3.3, Sustainability and Circularity Estimation Service (SCES). The versions below are the ones
used and tested for this component; use them to reproduce the results. The Python packages are installed
from `requirements.txt`; the process simulators and the background database are not pip packages and are
listed separately. Each component folder (`lca/`, `sces-aspen/`, `sces-comsol/`, `sces-data/`) also carries
its own scoped `requirements.txt`, and the connector folders their own `SOFTWARE_VERSIONS.md`.

## 1. Core SCES (run environment)

Conda environment `bw2_env`, CPU only, no GPU needed. This is the environment the full pipeline runs in:
every connector imports `lca-compute.py`, which imports `brightway2`, so the connector and the assessment
engine share this one environment.

| Software | Version | Use |
|---|---|---|
| Python | 3.10 (3.10.19 used) | |
| brightway2 | 2.4.7 | LCA engine |
| bw2calc | 1.8.2 | LCIA calculation |
| bw2data | 3.6.6 | Brightway data layer (installed with brightway2) |
| bw2io | 0.8.12 | Brightway import/export (installed with brightway2) |
| jsonschema | 4.25.0 | Mandatory instance validation |
| openpyxl | 3.1.5 | Excel output; reads .xlsx batch-data files |
| pandas | 2.3.3 | Required by the data connector; CSV fallback for the others |
| NumPy | 1.26.4 | Installed with brightway2 |
| SciPy | 1.11.4 | Installed with brightway2 |
| pywin32 | 311 | **Aspen only** — COM automation (Windows) |

Operating system: Windows 11 Enterprise, 26H2 (OS build 26300.9911) — required for the Aspen connector
(the COM automation in `sces-aspen-connector.py` needs Windows + Aspen Plus). The COMSOL and data-driven
connectors are platform-independent.

Install: `pip install -r requirements.txt`

```
brightway2==2.4.7
bw2calc==1.8.2
jsonschema==4.25.0
openpyxl==3.1.5
pandas==2.3.3
pywin32==311; sys_platform == "win32"
```

## 2. Process simulators (per pilot — not pip packages)

| Software | Version | Use |
|---|---|---|
| Aspen Plus | V14 | Paperboard producer, Heat supplier — driven by `sces-aspen-connector.py` through COM automation (Windows only) |
| COMSOL Multiphysics | 6.4 | Bioplastic producer — driven by `sces-comsol-connector.py` through `comsolbatch` (batch mode, no LiveLink) |

The data-driven pilot (Beverage producer) uses no simulator — it is driven by `sces-data-connector.py`
from measured batch data.

## 3. Background database (not shipped — user-provided)

| Resource | Version | Use |
|---|---|---|
| ecoinvent | 3.5, cutoff | Background life cycle inventory datasets, imported into the Brightway2 project |

ecoinvent is a licensed database and is **not** distributed with the SCES repository. A user must hold their
own ecoinvent licence and import it into their Brightway2 project before running SCES. The impact assessment
method is EF v3.1 (16 PEF categories) by default.

<!-- Note: the paperboard pilot uses ecoinvent 3.5 cutoffV2; the other pilots use 3.5 cutoff. Each is set
     per instance in run.ecoinvent_version and run.system_model. -->
