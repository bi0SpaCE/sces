# SCES smoke tests

Fast, **offline** tests of the generic SCES machinery — the three connectors
(`sces-data`, `sces-aspen`, `sces-comsol`) and the shared `lca/lca-compute.py`.
They run through a tiny **toy pilot**, so they need **no ecoinvent licence and no
Aspen/COMSOL**. Their job is to catch regressions when the code changes.

## Requirements

- `brightway2` (the `bw2_env` environment), plus `pytest`, `jsonschema`, `pandas`,
  `openpyxl`.

```bash
pip install pytest        # the others come with the connectors' requirements
```

## Run

From the repository root:

```bash
pytest
```

The **first run** builds a small offline Brightway2 project called `toy_LCA`
(`bw2setup` + a 4-activity toy background) — about a minute. Later runs reuse it and
are fast. The toy project is separate from the pilot projects and never touches
them.

## What's covered

- **Schema validation** of the toy instances.
- **Data pipeline end-to-end**: 2 batches × 2 scenarios, with the climate-change
  result hand-checked at `0.12954 kg CO2-eq` and the CE indicators (I_EI, I_WI,
  P_REN) checked.
- **The report's fixes**: a batch with zero production is recorded as *skipped*;
  applicable-but-missing CE indicators appear in `ce_not_computed`; a project with
  no impact methods raises instead of writing empty results; the result header
  carries the real pilot label, SCES version, Brightway versions and provenance.
- **Aspen**: only per-batch amounts are divided by duration (a 500 kW rate stays
  500); bounds are checked on the per-batch value; the design-space sweep columns
  are generic (no hard-coded pilot columns).
- **COMSOL**: a non-numeric CSV cell is rejected; a swept parameter with no unit is
  refused; the optional batch id/month block is read.

## What's NOT covered (by design)

The four **real** pilots (paperboard, boiler, bioplastic, beverage) need ecoinvent
and Aspen/COMSOL, so they can't run here or in CI. Run those by hand from each
pilot's Zenodo deposit (see the `example-*/README.md` files) on a machine that has
the licences.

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
    ├── aspen-selftest.json    # connector --self-test inputs (Aspen / COMSOL)
    └── comsol-selftest.json
```
