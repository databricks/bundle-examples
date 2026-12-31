"""Pytest configuration providing Spark session and fixture loading."""

import csv
import json
import os
import pathlib
import sys
from contextlib import contextmanager

import pytest


@pytest.fixture()
def spark(request, monkeypatch):
    """Connect to the explicitly selected Databricks test profile."""
    profile = os.environ.get("DATABRICKS_CONFIG_PROFILE", "").strip()
    if not profile:
        pytest.skip(
            "Set DATABRICKS_CONFIG_PROFILE explicitly to run integration tests."
        )

    try:
        from databricks.connect import DatabricksSession
        from databricks.sdk import WorkspaceClient
    except ImportError as exc:
        raise ImportError(
            "Test dependencies not found.\n\nRun tests using 'uv run pytest'. See http://docs.astral.sh/uv to learn more about uv."
        ) from exc

    with _allow_stderr_output(request.config):
        conf = WorkspaceClient(profile=profile).config
        if not (
            conf.serverless_compute_id
            or conf.cluster_id
            or os.environ.get("SPARK_REMOTE")
        ):
            url = "https://docs.databricks.com/dev-tools/databricks-connect/cluster-config"
            print(
                "No compute specified, falling back to serverless compute",
                file=sys.stderr,
            )
            print(f"  see {url} for manual configuration", file=sys.stdout)
            monkeypatch.setenv("DATABRICKS_SERVERLESS_COMPUTE_ID", "auto")

        builder = DatabricksSession.builder.profile(profile)
        if hasattr(builder, "validateSession"):
            builder = builder.validateSession()
        return builder.getOrCreate()


@pytest.fixture()
def load_fixture(spark):
    """Provide a callable to load JSON or CSV from fixtures/ directory.

    Example usage:

        def test_using_fixture(load_fixture):
            data = load_fixture("my_data.json")
            assert data.count() >= 1
    """

    def _loader(filename: str):
        path = pathlib.Path(__file__).parent.parent / "fixtures" / filename
        suffix = path.suffix.lower()
        if suffix == ".json":
            rows = json.loads(path.read_text())
            return spark.createDataFrame(rows)
        if suffix == ".csv":
            with path.open(newline="") as f:
                rows = list(csv.DictReader(f))
            return spark.createDataFrame(rows)
        raise ValueError(f"Unsupported fixture type for: {filename}")

    return _loader


@contextmanager
def _allow_stderr_output(config: pytest.Config):
    """Temporarily disable pytest output capture."""
    capman = config.pluginmanager.get_plugin("capturemanager")
    if capman:
        with capman.global_and_fixture_disabled():
            yield
    else:
        yield
