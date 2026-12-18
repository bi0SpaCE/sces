"""
Shared pytest setup for the SCES smoke tests.

These tests run the GENERIC machinery (the three connectors + lca-compute) through
a tiny TOY pilot, with no ecoinvent licence and no Aspen/COMSOL. The toy Brightway2
project is built offline by fixtures/make-toy-project.py (bw2setup + a 4-activity
toy background). Tests that need Brightway are skipped automatically if brightway2
is not installed.
"""

import importlib.util
import shutil

import pytest

from pathlib import Path

# --- repo layout (tests/ sits at the repo root, next to lca/ and sces-*/) --------
TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
FIXTURES = TESTS_DIR / "fixtures"

LCA_COMPUTE = REPO_ROOT / "lca" / "lca-compute.py"
DATA_CONNECTOR = REPO_ROOT / "sces-data" / "sces-data-connector.py"
ASPEN_CONNECTOR = REPO_ROOT / "sces-aspen" / "sces-aspen-connector.py"
COMSOL_CONNECTOR = REPO_ROOT / "sces-comsol" / "sces-comsol-connector.py"
SCHEMA_DATA = REPO_ROOT / "sces-data" / "schema-data.json"
SCHEMA_ASPEN = REPO_ROOT / "sces-aspen" / "schema-aspen.json"
SCHEMA_COMSOL = REPO_ROOT / "sces-comsol" / "schema-comsol.json"


def load_module(mod_name, path):
    """Import a .py file (including a hyphenated connector script) as a module."""
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# --- connector modules (imported once per test session) --------------------------
@pytest.fixture(scope="session")
def data_connector():
    return load_module("sces_data_connector", DATA_CONNECTOR)


@pytest.fixture(scope="session")
def aspen_connector():
    return load_module("sces_aspen_connector", ASPEN_CONNECTOR)


@pytest.fixture(scope="session")
def comsol_connector():
    return load_module("sces_comsol_connector", COMSOL_CONNECTOR)


# --- the offline toy Brightway2 project (built once; skips if no brightway2) ------
@pytest.fixture(scope="session")
def toy_project():
    """Build the 'toy_LCA' Brightway2 project (biosphere + EF v3.1 methods via
    bw2setup, plus the toy background). Skips Brightway-dependent tests when
    brightway2 is not installed."""
    pytest.importorskip("brightway2")
    mtp = load_module("make_toy_project", FIXTURES / "make-toy-project.py")
    mtp.main()
    return "toy_LCA"


# --- a self-contained run directory for a data instance --------------------------
@pytest.fixture
def prepared_instance(tmp_path):
    """Copy a data instance + the toy LCI model + lca-compute into ONE temp dir, so
    the connector's relative lca_script / lci_model resolution works in isolation.
    Returns prepare(instance_filename) -> Path to the instance in the temp dir."""
    def _prepare(instance_filename):
        shutil.copy(FIXTURES / "lci-model-toy.py", tmp_path / "lci-model-toy.py")
        shutil.copy(LCA_COMPUTE, tmp_path / "lca-compute.py")
        dst = tmp_path / instance_filename
        shutil.copy(FIXTURES / instance_filename, dst)
        return dst
    return _prepare
