import json
import os
import sys
import types
from importlib import resources

import pytest

SECRET_NAME = "DBT_ENV_SECRET_PASSWORD"
RUNNER_SOURCE = (resources.files("databricks_dbt_factory") / "notebook" / "run_dbt_command.py").read_text("utf-8")


class _Secrets:
    def __init__(self, values):
        self.values = values
        self.calls = []

    def get(self, scope, key):
        self.calls.append((scope, key))
        if (scope, key) not in self.values:
            raise RuntimeError(f"Secret does not exist with scope: {scope} and key: {key}")
        return self.values[(scope, key)]


class _Widgets:
    def __init__(self, values):
        self.values = values

    def text(self, name, default):
        self.values.setdefault(name, default)

    def get(self, name):
        return self.values[name]


def _run_runner(monkeypatch, tmp_path, widgets, secrets, dbt_success=True):
    """Executes the packaged runner against stubbed Databricks and dbt modules; returns env seen by dbt."""
    seen = {}

    class FakeRunner:
        def __init__(self, manifest=None):
            pass

        def invoke(self, _args):
            seen["env"] = dict(os.environ)
            return types.SimpleNamespace(success=dbt_success, exception=None, result=None)

    class FakeWorkspaceClient:
        config = types.SimpleNamespace(
            host="https://example.databricks.com/", authenticate=lambda: {"Authorization": "Bearer t"}
        )

    for name, attrs in {
        "databricks": {},
        "databricks.sdk": {"WorkspaceClient": FakeWorkspaceClient},
        "dbt": {},
        "dbt.cli": {},
        "dbt.cli.main": {"dbtRunner": FakeRunner},
    }.items():
        module = types.ModuleType(name)
        module.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.chdir(tmp_path)
    dbutils = types.SimpleNamespace(widgets=_Widgets(widgets), secrets=secrets)
    try:
        exec(compile(RUNNER_SOURCE, "run_dbt_command.py", "exec"), {"dbutils": dbutils})  # pylint: disable=exec-used  # noqa: S102
    finally:
        seen["env_after"] = dict(os.environ)
    return seen


def _widgets(secret_env=None):
    values = {"dbt_commands": json.dumps(["dbt run --select a"])}
    if secret_env is not None:
        values["secret_env"] = json.dumps(secret_env)
    return values


def test_runner_exposes_secrets_to_dbt_and_removes_them_afterwards(monkeypatch, tmp_path):
    monkeypatch.delenv(SECRET_NAME, raising=False)
    secrets = _Secrets({("scope", "key"): "s3cret"})

    seen = _run_runner(monkeypatch, tmp_path, _widgets({SECRET_NAME: ["scope", "key"]}), secrets)

    assert seen["env"][SECRET_NAME] == "s3cret"
    assert SECRET_NAME not in seen["env_after"]
    assert secrets.calls == [("scope", "key")]


def test_runner_without_secret_env_reads_no_secrets(monkeypatch, tmp_path):
    secrets = _Secrets({})

    _run_runner(monkeypatch, tmp_path, _widgets(), secrets)

    assert not secrets.calls


def test_runner_fails_naming_the_entry_when_a_secret_is_missing(monkeypatch, tmp_path):
    monkeypatch.delenv(SECRET_NAME, raising=False)
    secrets = _Secrets({})

    with pytest.raises(RuntimeError) as error:
        _run_runner(monkeypatch, tmp_path, _widgets({SECRET_NAME: ["scope", "key"]}), secrets)

    assert SECRET_NAME in str(error.value)
    assert "scope/key" in str(error.value)
    assert SECRET_NAME not in os.environ


def test_runner_clears_every_secret_when_a_later_one_fails(monkeypatch, tmp_path):
    first, second = "DBT_ENV_SECRET_FIRST", "DBT_ENV_SECRET_SECOND"
    monkeypatch.delenv(first, raising=False)
    monkeypatch.delenv(second, raising=False)
    secrets = _Secrets({("scope", "a"): "one"})

    with pytest.raises(RuntimeError):
        _run_runner(monkeypatch, tmp_path, _widgets({first: ["scope", "a"], second: ["scope", "b"]}), secrets)

    assert first not in os.environ
    assert second not in os.environ


def test_runner_clears_secrets_when_dbt_fails(monkeypatch, tmp_path):
    monkeypatch.delenv(SECRET_NAME, raising=False)
    secrets = _Secrets({("scope", "key"): "s3cret"})

    with pytest.raises(RuntimeError, match="dbt command failed"):
        _run_runner(monkeypatch, tmp_path, _widgets({SECRET_NAME: ["scope", "key"]}), secrets, dbt_success=False)

    assert SECRET_NAME not in os.environ
