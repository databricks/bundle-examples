"""Tests specific to this example (not synced from upstream databricks-dbt-factory).

These cover the notebook-task rendering this project uses and a saved snapshot of the generated tasks.
The upstream unit tests live next to this file and are vendored byte-identical (see CONTRIBUTING.md).
"""

import json
from pathlib import Path
import pytest
from databricks_dbt_factory.utils import read_dbt_manifest
from tests.example_factory import create_dbt_factory


BASE_PATH = str(Path(__file__).resolve().parent)


@pytest.fixture
def dbt_factory():
    return create_dbt_factory()


@pytest.fixture
def dbt_factory_bundled():
    return create_dbt_factory(bundle_tests=True)


def _model(package: str, name: str, depends_on: list[str] | None = None) -> tuple[str, dict]:
    full_name = f"model.{package}.{name}"
    return full_name, {
        "resource_type": "model",
        "name": name,
        "package_name": package,
        "fqn": [package, name],
        "depends_on": {"nodes": depends_on or []},
    }


def _test(
    package: str, name: str, depends_on: list[str], severity: str = "error", test_hash: str = ""
) -> tuple[str, dict]:
    full_name = f"test.{package}.{name}" + (f".{test_hash}" if test_hash else "")
    return full_name, {
        "resource_type": "test",
        "name": name,
        "package_name": package,
        "fqn": [package, name],
        "depends_on": {"nodes": depends_on},
        "config": {"severity": severity},
    }


def _seed(package: str, name: str) -> tuple[str, dict]:
    full_name = f"seed.{package}.{name}"
    return full_name, {
        "resource_type": "seed",
        "name": name,
        "package_name": package,
        "fqn": [package, name],
        "depends_on": {"nodes": []},
    }


def _snapshot(package: str, name: str, depends_on: list[str] | None = None) -> tuple[str, dict]:
    full_name = f"snapshot.{package}.{name}"
    return full_name, {
        "resource_type": "snapshot",
        "name": name,
        "package_name": package,
        "fqn": [package, name],
        "depends_on": {"nodes": depends_on or []},
    }


def _source(package: str, source_name: str, table: str) -> tuple[str, dict]:
    full_name = f"source.{package}.{source_name}.{table}"
    return full_name, {
        "resource_type": "source",
        "name": table,
        "source_name": source_name,
        "package_name": package,
        "fqn": [package, source_name, table],
    }


def _commands(task: dict) -> list[str]:
    """Extracts the dbt commands from a rendered (serverless notebook) task dict."""
    return json.loads(task["notebook_task"]["base_parameters"]["dbt_commands"])


def test_bundled_model_gates_on_tests_of_all_tested_upstreams(dbt_factory_bundled):
    nodes = dict(
        [
            _model("pkg", "customers"),
            _model("pkg", "products"),
            _model("pkg", "orders", depends_on=["model.pkg.customers", "model.pkg.products"]),
            _test("pkg", "unique_customers_id", ["model.pkg.customers"]),
            _test("pkg", "unique_products_id", ["model.pkg.products"]),
        ]
    )

    tasks = dbt_factory_bundled.create_tasks({"nodes": nodes})
    by_key = {t["task_key"]: t for t in tasks}

    assert "customers_test" in by_key
    assert "products_test" in by_key
    assert _commands(by_key["customers_test"]) == [
        "dbt test --select fqn:pkg.unique_customers_id,package:pkg,resource_type:test --target dev --indirect-selection empty"
    ]
    assert by_key["customers_test"]["depends_on"] == [{"task_key": "customers_model"}]

    # orders depends on both upstreams' bundled test tasks (rewired from their run tasks)
    assert {dep["task_key"] for dep in by_key["orders_model"]["depends_on"]} == {
        "customers_test",
        "products_test",
    }


def test_tests_on_source_produce_standalone_task(dbt_factory_bundled):
    nodes = dict(
        [
            _test("pkg", "unique_raw_customers_id", ["source.pkg.raw.customers"]),
        ]
    )
    sources = dict([_source("pkg", "raw", "customers")])

    tasks = dbt_factory_bundled.create_tasks({"nodes": nodes, "sources": sources})
    by_key = {t["task_key"]: t for t in tasks}

    assert "raw_customers_test" in by_key
    assert _commands(by_key["raw_customers_test"]) == [
        "dbt test --select fqn:pkg.unique_raw_customers_id,package:pkg,resource_type:test --target dev --indirect-selection empty"
    ]
    assert by_key["raw_customers_test"]["depends_on"] == []


def test_flat_mode_tests_gate_downstream_regardless_of_severity(dbt_factory):
    # Gating follows dbt's dependency graph, not a test's severity: a warn test can still fail the
    # run under `--warn-error`, so both warn- and error-severity tests gate their downstream models.
    nodes = dict(
        [
            _model("pkg", "customers"),
            _model("pkg", "orders", depends_on=["model.pkg.customers"]),
            _test("pkg", "unique_customers_id", ["model.pkg.customers"], severity="warn"),
            _test("pkg", "not_null_customers_id", ["model.pkg.customers"], severity="error"),
        ]
    )

    tasks = dbt_factory.create_tasks({"nodes": nodes})
    by_key = {t["task_key"]: t for t in tasks}

    assert "unique_customers_id_test" in by_key
    assert "not_null_customers_id_test" in by_key

    # orders gates on customers and both attached tests, warn and error alike
    assert {dep["task_key"] for dep in by_key["orders_model"]["depends_on"]} == {
        "customers_model",
        "unique_customers_id_test",
        "not_null_customers_id_test",
    }


def test_flat_mode_two_tests_sharing_a_name_and_fqn_are_refused(dbt_factory):
    # dbt lets the same custom test name land twice with the same fqn, telling the nodes apart only
    # via the unique_id hash — which dbt exposes as no selector method. The factory cannot prove a
    # selector addresses one without also running the other before its own dependencies are ready,
    # so it refuses rather than emit a task that runs the wrong node.
    nodes = dict(
        [
            _model("pkg", "customers"),
            _model("pkg", "orders", depends_on=["model.pkg.customers"]),
            _test("pkg", "dup_check", ["model.pkg.customers"], test_hash="6ea6b2ac82"),
            _test("pkg", "dup_check", ["model.pkg.customers"], test_hash="a9ab3a6e12"),
        ]
    )

    with pytest.raises(ValueError, match="also runs"):
        dbt_factory.create_tasks({"nodes": nodes})


def test_flat_mode_cross_package_models_get_package_prefixed_keys(dbt_factory):
    # Two packages may ship a model with the same name (materialized to different schemas).
    nodes = dict(
        [
            _model("shop", "stg_orders"),
            _model("subpkg", "stg_orders"),
            _model("shop", "mart", depends_on=["model.shop.stg_orders", "model.subpkg.stg_orders"]),
        ]
    )

    tasks = dbt_factory.create_tasks({"nodes": nodes})
    by_key = {t["task_key"]: t for t in tasks}

    assert "shop_stg_orders_model" in by_key
    assert "subpkg_stg_orders_model" in by_key
    assert {dep["task_key"] for dep in by_key["mart_model"]["depends_on"]} == {
        "shop_stg_orders_model",
        "subpkg_stg_orders_model",
    }


def test_bundled_mode_singular_test_named_like_tested_model_keeps_keys_unique(dbt_factory_bundled):
    # The bundled test task for model `orders` claims `orders_test`, and so does a singular
    # test file named `orders`. Both stay unique (and deploy cannot fail on a duplicate key).
    nodes = dict(
        [
            _model("pkg", "orders"),
            _test("pkg", "unique_orders_id", ["model.pkg.orders"], test_hash="9a1b2c3d4e"),
            _test("pkg", "orders", []),
        ]
    )

    tasks = dbt_factory_bundled.create_tasks({"nodes": nodes})
    keys = [t["task_key"] for t in tasks]
    by_key = {t["task_key"]: t for t in tasks}

    assert len(keys) == len(set(keys))
    assert _commands(by_key["pkg_orders_test"]) == [
        "dbt test --select fqn:pkg.unique_orders_id,package:pkg,resource_type:test --target dev --indirect-selection empty"
    ]
    assert _commands(by_key["pkg_orders_test_2"]) == [
        "dbt test --select fqn:pkg.orders,package:pkg,resource_type:test --target dev --indirect-selection empty"
    ]


def test_generated_tasks_match_expected(dbt_factory):
    """Safety check: the full set of tasks generated for the sample manifest matches the saved
    copy in test_data/expected_tasks.json. If you change the generated output on purpose, refresh
    that file with `make test-update-expected-tasks`.
    """
    manifest = read_dbt_manifest(BASE_PATH + "/test_data/example_manifest.json")
    tasks = dbt_factory.create_tasks(manifest)

    expected = json.loads(Path(BASE_PATH + "/test_data/expected_tasks.json").read_text())
    assert tasks == expected
