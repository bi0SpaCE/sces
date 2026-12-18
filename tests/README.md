# SCES test suite

This directory contains fast, **offline** regression tests for the generic SCES
pipeline: the three connectors (`sces-data`, `sces-aspen`, `sces-comsol`) and the
shared `lca/lca-compute.py` assessment engine. The tests use a small toy pilot
and therefore do not require an ecoinvent licence, Aspen Plus, or COMSOL. They
are intended to detect regressions in schema validation, inventory construction,
assessment, and connector behaviour.

## Requirements

- Python and the dependencies listed in the repository requirements files.
- Brightway2, preferably in the `bw2_env` environment.
- `pytest`, `jsonschema`, `pandas`, and `openpyxl`.

```bash
# From the repository root, activate the environment used for Brightway2.
conda activate bw2_env

python -m pip install -r requirements.txt
python -m pip install pytest
```

## Run

Run the complete test suite from the repository root:

```bash
pytest
```

To run only the tests in this directory:

```bash
pytest tests
```

On the **first run**, the suite creates a small offline Brightway2 project called
`toy_LCA` using `bw2setup` and a four-activity toy background. This may take
approximately one minute. Later runs reuse the project and should complete more
quickly. The toy project is separate from the pilot projects and does not modify
them.

The test summary reports passed, failed, and skipped tests. A failure generally
indicates a regression or an incomplete local setup; skipped tests should be
reviewed to confirm that an optional dependency or environment-specific check is
the reason.

## Coverage

- **Schema validation** of the toy instances.
- **Data pipeline end to end**: two batches and two scenarios, including a
  hand-checked climate-change result of `0.12954 kg CO2-eq` and the CE
  indicators `I_EI`, `I_WI`, and `P_REN`.
- **Error handling and metadata**: zero-production batches are recorded as
  *skipped*; applicable-but-missing CE indicators appear in `ce_not_computed`;
  a project with no impact methods raises an error instead of writing empty
  results; and the result header carries the pilot label, SCES version, Brightway
  versions, and provenance.
- **Aspen**: only per-batch amounts are divided by duration (a 500 kW rate stays
  500); bounds are checked on the per-batch value; the design-space sweep columns
  are generic (no hard-coded pilot columns).
- **COMSOL**: a non-numeric CSV cell is rejected; a swept parameter with no unit is
  refused; the optional batch id/month block is read.

## Out of scope

The four **real** pilots (paperboard, boiler, bioplastic, and beverage) require
licensed ecoinvent data and, for the Aspen and COMSOL cases, the corresponding
commercial software. They are not exercised by this offline suite or in CI.
Execute those pilot examples separately from their Zenodo deposits, as described
in the relevant `example-*/README.md` files, on a machine with the required
licences.

This suite does not validate licensed software integrations, real pilot data,
production-scale performance, or numerical results from the pilot deposits.

## Layout

```
tests/
├── test_pipeline.py     # the tests
├── conftest.py          # shared setup (builds the toy project, resolves paths)
├── README.md            # this file
└── fixtures/            # the toy stand-ins
    ├── toy-instance.json      # toy pipeline fixtures (used by test_pipeline.py)
    ├── toy-edge.json
    ├── lci-model-toy.py
    ├── make-toy-project.py
    ├── aspen-selftest.json    # Aspen connector --self-test input
    └── comsol-selftest.json
```
