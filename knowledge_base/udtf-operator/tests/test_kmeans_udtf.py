"""Offline handler tests and isolated Databricks integration coverage."""

import inspect
import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pyspark.sql import Row

src_path = Path(__file__).parent.parent / "src"
sys.path.insert(0, str(src_path))

import kmeans_udtf


POINTS = [
    ("0", -10.2, -10.1),
    ("1", -10.0, -9.9),
    ("2", -9.9, -10.2),
    ("3", -9.8, -10.0),
    ("4", 9.8, 10.0),
    ("5", 9.9, 10.2),
    ("6", 10.0, 9.9),
    ("7", 10.2, 10.1),
]


def _cluster_members(assignments):
    clusters = {}
    for row_id, cluster_id in assignments:
        clusters.setdefault(cluster_id, set()).add(row_id)
    return {frozenset(members) for members in clusters.values()}


def _cluster_points():
    handler = kmeans_udtf.SklearnKMeans()
    for row_id, x, y in POINTS:
        handler.eval(Row(id=row_id, x=x, y=y), "id", ["x", "y"], 2)
    return list(handler.terminate())


def test_handler_clusters_well_separated_groups():
    result = _cluster_points()

    assert len(result) == len(POINTS)
    assert _cluster_members(result) == {
        frozenset({"0", "1", "2", "3"}),
        frozenset({"4", "5", "6", "7"}),
    }


def test_handler_empty_input():
    assert list(kmeans_udtf.SklearnKMeans().terminate()) == []


def test_handler_accepts_zero():
    handler = kmeans_udtf.SklearnKMeans()

    handler.eval(Row(id=0, feature=0), "id", ["feature"], 1)

    assert handler.features == [[0.0]]
    assert list(handler.terminate()) == [("0", 0)]


@pytest.mark.parametrize("row", [Row(id=1), Row(id=1, Feature=2)])
def test_handler_rejects_missing_or_case_mismatched_feature(row):
    handler = kmeans_udtf.SklearnKMeans()

    with pytest.raises(ValueError, match="feature"):
        handler.eval(row, "id", ["feature"], 1)


def test_handler_rejects_null_feature():
    handler = kmeans_udtf.SklearnKMeans()

    with pytest.raises(ValueError, match="feature"):
        handler.eval(Row(id=1, feature=None), "id", ["feature"], 1)


@pytest.mark.parametrize("row", [Row(feature=2), Row(ID=1, feature=2)])
def test_handler_rejects_missing_or_case_mismatched_id(row):
    handler = kmeans_udtf.SklearnKMeans()

    with pytest.raises(ValueError, match="id"):
        handler.eval(row, "id", ["feature"], 1)


def test_handler_rejects_null_id():
    handler = kmeans_udtf.SklearnKMeans()

    with pytest.raises(ValueError, match="id"):
        handler.eval(Row(id=None, feature=2), "id", ["feature"], 1)


@pytest.fixture()
def captured_sql(monkeypatch):
    statements = []
    spark = SimpleNamespace(sql=statements.append)
    monkeypatch.setattr(
        kmeans_udtf,
        "SparkSession",
        SimpleNamespace(builder=SimpleNamespace(getOrCreate=lambda: spark)),
    )
    return statements


def test_register_creates_schema_and_quotes_identifiers(captured_sql):
    result = kmeans_udtf.register("test-catalog`", "test-schema`", "test-function`")

    assert result == "test-catalog`.test-schema`.test-function`"
    assert len(captured_sql) == 2
    assert (
        captured_sql[0].strip()
        == "CREATE SCHEMA IF NOT EXISTS `test-catalog```.`test-schema```"
    )
    assert (
        captured_sql[1]
        .strip()
        .startswith(
            "CREATE OR REPLACE FUNCTION `test-catalog```.`test-schema```.`test-function```("
        )
    )
    assert "HANDLER 'SklearnKMeans'" in captured_sql[1]
    assert inspect.getsource(kmeans_udtf.SklearnKMeans) in captured_sql[1]


def test_unregister_only_drops_quoted_function(captured_sql):
    kmeans_udtf.unregister("test-catalog`", "test-schema`", "test-function`")

    assert [statement.strip() for statement in captured_sql] == [
        "DROP FUNCTION IF EXISTS `test-catalog```.`test-schema```.`test-function```"
    ]


@pytest.mark.integration
def test_kmeans_udtf_uses_all_input_partitions(spark):
    """Cluster a distributed input as one dataset, using isolated UC resources."""
    catalog = os.environ.get("DATABRICKS_TEST_CATALOG", "main")
    suffix = uuid4().hex
    schema = f"udtf_test_{suffix}"
    name = f"k_means_{suffix}"
    view = f"k_means_input_{suffix}"
    quoted_catalog = "`" + catalog.replace("`", "``") + "`"
    quoted_schema = f"{quoted_catalog}.`{schema}`"
    quoted_function = f"{quoted_schema}.`{name}`"

    try:
        data = spark.createDataFrame(POINTS, ["id", "x", "y"]).repartitionByRange(
            4, "x"
        )
        input_partitions = {}
        for row in data.selectExpr(
            "spark_partition_id() AS partition_id", "x"
        ).collect():
            input_partitions.setdefault(row.partition_id, []).append(row.x)
        assert len(input_partitions) == 4
        assert all(
            len(points) >= 2 and (max(points) < 0 or min(points) > 0)
            for points in input_partitions.values()
        )
        data.createOrReplaceTempView(view)
        kmeans_udtf.register(catalog, schema, name)

        result = spark.sql(
            f"""
            SELECT * FROM {quoted_function}(
                input_data => TABLE(SELECT * FROM `{view}`) WITH SINGLE PARTITION,
                id_column => 'id',
                columns => array('x', 'y'),
                k => 2
            )
            """
        ).collect()

        assert len(result) == len(POINTS)
        assert _cluster_members(
            (row.id, row.cluster_id) for row in result
        ) == _cluster_members(_cluster_points())
    finally:
        test_failed = sys.exc_info()[0] is not None
        cleanup_errors = []
        for cleanup in (
            lambda: kmeans_udtf.unregister(catalog, schema, name),
            lambda: spark.sql(f"DROP SCHEMA IF EXISTS {quoted_schema}"),
            lambda: spark.catalog.dropTempView(view),
        ):
            try:
                cleanup()
            except Exception as exc:
                cleanup_errors.append(exc)
                logging.exception("Failed to clean up integration test resource")
        if cleanup_errors and not test_failed:
            raise cleanup_errors[0]
