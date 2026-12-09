# SCES Aspen Connector

This folder contains the Aspen Plus integration for the Sustainability and
Circularity Estimation Service (SCES). The connector reads a validated JSON
instance, opens and runs an Aspen Plus model, extracts process inventory
flows, and passes those raw flows to the generic LCA calculation component.

The connector is generic: pilot-specific LCA conversion, functional-unit
normalisation, background datasets, LCIA, and circularity calculations remain
in the LCI/LCA model referenced by the input instance.

## Contents

| File | Description |
| --- | --- |
| `sces-aspen-connector.py` | Connector implementation and command-line entry point. |
| `schema-aspen.json` | JSON Schema used to validate Aspen pilot configuration instances. |

## Processing flow

1. Load a pilot JSON instance.
2. Validate it against `schema-aspen.json`.
3. Open the configured Aspen `.bkp` model through COM automation.
4. Set the configured `aspen_inputs`.
5. Run the Aspen simulation.
6. Read the configured `aspen_nodes`.
7. Group node values by flow name. The reserved `__basis__` flow represents
   the production basis.
8. Pass the raw inventory to the configured LCA entry point.
9. Write JSON and tabular results.

The connector only extracts and groups Aspen values. Unit conversion,
stoichiometric calculations, per-functional-unit normalisation, background
process selection, LCIA, and circularity calculations are handled elsewhere.

## Run modes

### Single batch

When `design_space` is absent or empty, the instance describes a real batch.
The `batch_start` and `batch_stop` timestamps are used to derive the batch
duration and UTC month. By default, `aspen_inputs` are interpreted as
per-batch totals and converted to per-hour rates; setpoints such as
temperature and pressure are not divided.

### Design-space sweep

When `design_space` is non-empty, the connector evaluates the configured
parameter combinations. Each point is run in a fresh Aspen session, and the
results are written as a JSON result set and an Excel training file. This mode
is intended for design-space exploration and optimisation workflows rather
than a Batch Digital Twin production run.

### Offline self-test

`--self-test` uses a fake Aspen session with canned values. It checks instance
validation, input handling, node extraction, grouping, and inventory creation
without requiring Aspen Plus or a Brightway project.

## Input schema

An Aspen instance normally contains:

- `schema_version` and `pilot` metadata
- `run` settings, including the Brightway project, ecoinvent version,
  system model, LCIA method, and pilot LCI model
- `aspen_model_file`, the path to the Aspen `.bkp` file
- `lca_script`, the generic LCA calculation entry point
- `batch` metadata for a single-batch run
- `aspen_inputs`, the Aspen tree nodes to set
- `aspen_nodes`, the Aspen tree nodes to read
- `ce_indicators`, the circularity indicators applicable to the pilot
- optional provenance, FAIR metadata, report outputs, and design-space settings

The schema requires strict validation and rejects unknown properties. For a
single-batch run, `batch.batch_start` and `batch.batch_stop` are required. A
non-empty `design_space` switches validation and execution to sweep mode.

## Usage

Run commands from this directory or provide absolute paths:

```bash
# Single-batch run
python sces-aspen-connector.py /path/to/instance.json \
  --schema schema-aspen.json

# Design-space sweep
python sces-aspen-connector.py /path/to/design-space.json \
  --schema schema-aspen.json

# Extract and print the raw inventory without running LCA
python sces-aspen-connector.py /path/to/instance.json \
  --inventory-only

# Offline plumbing check
python sces-aspen-connector.py /path/to/instance.json \
  --self-test
```

By default, output files use a `<pilot>_SCES_results` prefix in the instance
directory. Use `--out` to provide a different output prefix.

Single runs write JSON and, when the optional tabular dependencies are
available, Excel or CSV output. Sweep runs write a JSON file containing
results and failures, plus an Excel training file.

## Requirements

- Python 3.10 or later is recommended by the repository environment.
- `jsonschema` is required for instance validation.
- `openpyxl` is used for Excel output.
- `pandas` provides the CSV fallback for single-run output.
- Real Aspen execution requires Windows, Aspen Plus, and `pywin32`.
- A Brightway project and the configured pilot LCI model are required for
  full LCA execution.

Install the repository dependencies from the project root:

```bash
python -m pip install -r ../requirements.txt
```

The offline self-test does not require Aspen Plus or Brightway, but it does
require the Python dependencies needed to load and validate the instance.

## Important limitations

- Aspen COM automation is Windows-specific.
- The `.bkp` model path and Aspen node paths must exist and match the model.
- The connector does not perform pilot-specific LCA or circularity modelling.
- A missing Aspen node is treated as an error; a resolved node with a zero or
  empty value may represent a legitimate zero flow.
- Design-space sweep failures are recorded and skipped so the remaining
  parameter points can continue.
