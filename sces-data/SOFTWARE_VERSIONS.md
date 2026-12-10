# Software versions

Exact versions the SCES data connector was developed and tested with. The
connector is pure Python (no external simulation software), so this is just the
Python environment used to run it.

Versions are those of the `bw2_env` conda environment — the one the pipeline
actually runs in (the connector imports `../lca/lca-compute.py`, which imports
Brightway, so both run in this one environment).

| Component   | Version |
|-------------|---------|
| OS          | Windows 11 Enterprise, 26H2 (OS build 26300.9911) |
| Python      | 3.10 (3.10.19 used) |
| jsonschema  | 4.25.0 |
| pandas      | 2.3.3 |
| openpyxl    | 3.1.5 |

Note: there is no `pywin32` or COMSOL row — this connector reads measured data
files with `pandas` and launches no external program, so it is not tied to any
OS or simulator.

The LCA/Brightway stack used by the generic compute (`../lca/`) is pinned
separately in `../lca/requirements.txt`.
