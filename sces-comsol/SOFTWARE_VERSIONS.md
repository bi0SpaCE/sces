# Software versions

Exact versions the SCES COMSOL connector was developed and tested with. The
connector drives COMSOL through `comsolbatch`, so the COMSOL build matters: a
different version can change the exported-CSV layout (column order / headers)
that `comsol_outputs` reads.

The Python versions are those of the `bw2_env` conda environment — the one the
pipeline actually runs in (the connector imports `../lca/lca-compute.py`, which
imports Brightway, so both run in this one environment).

| Component            | Version |
|----------------------|---------|
| OS                   | Windows 11 Enterprise, 26H2 (OS build 26300.9911) |
| COMSOL Multiphysics  | 6.4 |
| Python               | 3.10 (3.10.19 used) |
| jsonschema           | 4.25.0 |
| openpyxl             | 3.1.5 |

Note: unlike the Aspen connector there is no `pywin32` row — the COMSOL
connector shells out to `comsolbatch` and uses no COM automation.

The LCA/Brightway stack used by the generic compute (`../lca/`) is pinned
separately in `../lca/requirements.txt`.
