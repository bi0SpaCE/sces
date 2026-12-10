# Software versions

Exact versions the SCES Aspen connector was developed and tested with. Aspen
Plus is driven through Windows COM automation, which is **version- and
OS-sensitive**, so reproduce with these where possible. A different Aspen build
can expose node paths differently and cause silent COM failures.

Versions are those of the `bw2_env` conda environment — the one the pipeline
actually runs in (the connector imports `../lca/lca-compute.py`, which imports
Brightway, so both run in this one environment).

| Component   | Version |
|-------------|---------|
| OS          | Windows 11 Enterprise, 26H2 (OS build 26300.9911) |
| Aspen Plus  | V14 |
| Python      | 3.10 (3.10.19 used) |
| pywin32     | 311 |
| jsonschema  | 4.25.0 |
| openpyxl    | 3.1.5 |

The LCA/Brightway stack used by the generic compute (`../lca/`) is pinned
separately in `../lca/requirements.txt`.
