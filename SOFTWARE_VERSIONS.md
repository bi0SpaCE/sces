# Software versions

bi0SpaCE T3.3, Sustainability and Circularity Estimation Service (SCES). The versions below are the ones
used and tested for this component; use them to reproduce the results. The Python packages are installed
from `requirements.txt`; the process simulators and the background database are not pip packages and are
listed separately.

## 1. Core SCES (run environment)

Conda environment `bw2_env`, CPU only, no GPU needed.

| Software | Version | Use |
|---|---|---|
| Python | 3.10 (3.10.19 used) | |
| brightway2 | 2.4.7 | LCA engine |
| bw2calc | 1.8.2 | LCIA calculation |
| bw2data | 3.6.6 | Brightway data layer (installed with brightway2) |
| bw2io | 0.8.12 | Brightway import/export (installed with brightway2) |
| jsonschema | 4.25.0 | Mandatory instance validation |
| openpyxl | 3.1.5 | Excel output |
| pandas | 2.3.3 | Optional CSV fallback output |
| NumPy | 1.26.4 | Installed with brightway2 |
| SciPy | 1.11.4 | Installed with brightway2 |
| pywin32 | 311 | **Aspen only** — COM automation (Windows) |

Operating system: Windows (required for the Aspen connector; the COM automation in `SCES_Aspen_Connector.py`
needs Windows + Aspen Plus). The COMSOL and data-driven connectors are platform-independent.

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
| Aspen Plus | `<version>` | paperboard pilot, hot-water pilot — driven by `SCES_Aspen_Connector.py` through COM automation (Windows only) |
| COMSOL Multiphysics | 6.4 | bioplastic pilot — driven by `SCES_COMSOL_Connector.py` through `comsolbatch` (batch mode, no LiveLink) |

<!-- TODO: fill in the Aspen Plus version used (e.g. V12 / V14), and confirm the COMSOL version. -->

## 3. Background database (not shipped — user-provided)

| Resource | Version | Use |
|---|---|---|
| ecoinvent | 3.5, cutoff | Background life cycle inventory datasets, imported into the Brightway2 project |

ecoinvent is a licensed database and is **not** distributed with the SCES repository. A user must hold their
own ecoinvent licence and import it into their Brightway2 project before running SCES. The impact assessment
method is EF v3.1 (16 PEF categories) by default.

<!-- TODO: confirm the ecoinvent version and system model (3.5 / cutoff) against the run.ecoinvent_version
     and run.system_model fields in the pilot instances. -->
