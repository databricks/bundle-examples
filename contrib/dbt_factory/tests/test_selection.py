import json
import os

import pytest

from databricks_dbt_factory.selection import (
    SelectedAncestry,
    parse_selected_ids,
    read_selected_ids,
    validate_selected_ids,
)


def _lines(*unique_ids: str) -> str:
    """Renders ids the way `dbt ls --output json --output-keys unique_id --quiet` prints them."""
    return "\n".join(json.dumps({"unique_id": unique_id}) for unique_id in unique_ids) + "\n"


def test_parse_reads_dbt_ls_json_lines():
    text = _lines("model.pkg.a", "test.pkg.not_null_a_id.c1cebc1440", "unit_test.pkg.a.ut_a")

    assert parse_selected_ids(text) == {"model.pkg.a", "test.pkg.not_null_a_id.c1cebc1440", "unit_test.pkg.a.ut_a"}


def test_parse_ignores_blank_lines():
    assert parse_selected_ids(_lines("model.pkg.a") + "\n  \n" + _lines("model.pkg.b")) == {
        "model.pkg.a",
        "model.pkg.b",
    }


@pytest.mark.parametrize("line", ["model.pkg.a", "test.test.a"])
def test_parse_refuses_a_bare_name_because_dbts_default_output_can_equal_a_unique_id(line):
    """
    `dbt ls` prints a model's fqn by default. In a project named `test`, `models/test/a.sql` prints
    `test.test.a`, which is also the unique id of the singular test `tests/a.sql` (checked on dbt-core 1.12.0).
    Only `--output json` says which resource a line names.
    """
    with pytest.raises(ValueError, match=r"line 1.*--output json"):
        parse_selected_ids(line + "\n")


def test_parse_rejects_dbt_log_lines_and_names_the_remedy():
    """Without `--quiet`, dbt prints colored log lines to stdout ahead of the ids."""
    text = "\x1b[0m12:14:38  Running with dbt=1.12.0\n" + _lines("model.pkg.a")

    with pytest.raises(ValueError, match=r"line 1.*--quiet"):
        parse_selected_ids(text)


@pytest.mark.parametrize("stray", ["1.8.0.post1", "./target/x.y", "/tmp/dbt/x.y", "https://example.com/a.b"])
def test_parse_rejects_a_whitespace_free_line_that_is_not_a_unique_id(stray):
    """A stray stdout line must hit the `--quiet` guidance, not be taken for an id and fail later."""
    with pytest.raises(ValueError, match=r"line 1.*--quiet"):
        parse_selected_ids(stray + "\n")


def test_parse_rejects_malformed_json_and_names_the_line():
    with pytest.raises(ValueError, match=r"line 2.*invalid JSON"):
        parse_selected_ids(_lines("model.pkg.a") + '{"unique_id": \n')


@pytest.mark.parametrize("entry", [{"unique_id": ""}, {"unique_id": 7}, {"unique_id": None}])
def test_parse_rejects_a_unique_id_that_is_not_a_nonempty_string(entry):
    with pytest.raises(ValueError, match=r"line 1.*unique_id"):
        parse_selected_ids(json.dumps(entry) + "\n")


def test_parse_rejects_json_without_a_unique_id():
    with pytest.raises(ValueError, match=r"line 1.*unique_id"):
        parse_selected_ids(json.dumps({"name": "a"}) + "\n")


def test_parse_rejects_an_empty_selection():
    """An empty file means the selector matched nothing; it must not become a job with no tasks."""
    with pytest.raises(ValueError, match="selects nothing"):
        parse_selected_ids("\n\n")


def test_validate_rejects_ids_absent_from_the_manifest_and_names_them():
    manifest = {"nodes": {"model.pkg.a": {}}}

    with pytest.raises(ValueError, match=r"not enabled in the manifest.*model\.pkg\.gone"):
        validate_selected_ids(frozenset({"model.pkg.a", "model.pkg.gone"}), manifest)


@pytest.mark.parametrize(
    "section, unique_id",
    [
        ("nodes", "model.pkg.a"),
        ("sources", "source.pkg.raw.t"),
        ("unit_tests", "unit_test.pkg.a.ut_a"),
        ("exposures", "exposure.pkg.dash"),
        ("metrics", "metric.pkg.revenue"),
        ("semantic_models", "semantic_model.pkg.orders"),
        ("saved_queries", "saved_query.pkg.q"),
        ("functions", "function.pkg.double_it"),
    ],
)
def test_validate_accepts_an_id_from_any_manifest_section(section, unique_id):
    """`dbt ls` also lists resources the factory builds no task for; those must not be refused."""
    validate_selected_ids(frozenset({unique_id}), {section: {unique_id: {}}})


def test_validate_names_the_first_unknown_ids_and_counts_the_rest():
    """A mismatched manifest can leave almost every id unknown; the message stays short but reports the total."""
    unknown = frozenset(f"model.pkg.m{index:02d}" for index in range(25))

    with pytest.raises(ValueError, match=r"and 15 more") as error:
        validate_selected_ids(unknown, {"nodes": {}})

    message = str(error.value)
    assert "model.pkg.m00" in message
    assert "model.pkg.m09" in message
    assert "model.pkg.m10" not in message


def test_validate_refuses_an_id_the_manifest_only_lists_as_disabled():
    """`dbt ls` never lists a disabled resource, so such an id means the file and the manifest disagree."""
    manifest = {"nodes": {}, "disabled": {"model.pkg.off": [{}]}}

    with pytest.raises(ValueError, match=r"not enabled in the manifest.*model\.pkg\.off"):
        validate_selected_ids(frozenset({"model.pkg.off"}), manifest)


@pytest.mark.parametrize("section", ["nodes", "sources", "unit_tests", "functions"])
def test_validate_refuses_an_id_whose_entry_is_disabled(section):
    """dbt can leave a disabled entry in its section; `dbt ls` never lists it and the factory never builds it."""
    manifest = {section: {"x.pkg.off": {"config": {"enabled": False}}}}

    with pytest.raises(ValueError, match=r"not enabled in the manifest.*x\.pkg\.off"):
        validate_selected_ids(frozenset({"x.pkg.off"}), manifest)


def test_validate_accepts_an_entry_without_a_config():
    validate_selected_ids(frozenset({"model.pkg.a"}), {"nodes": {"model.pkg.a": {}}})


def _nodes(**dependencies: list[str]) -> dict:
    return {f"model.pkg.{name}": {"depends_on": {"nodes": deps}} for name, deps in dependencies.items()}


def test_ancestry_survives_a_deselected_chain_deeper_than_the_recursion_limit():
    depth = 5000
    chain = {"model.pkg.n0": {"depends_on": {"nodes": []}}}
    for index in range(1, depth):
        chain[f"model.pkg.n{index}"] = {"depends_on": {"nodes": [f"model.pkg.n{index - 1}"]}}
    chain["model.pkg.top"] = {"depends_on": {"nodes": [f"model.pkg.n{depth - 1}"]}}

    ancestry = SelectedAncestry(chain, frozenset({"model.pkg.n0", "model.pkg.top"}))

    assert ancestry.dependencies_of("model.pkg.top") == ["model.pkg.n0"]


def test_ancestry_keeps_sources_and_selected_dependencies_and_removes_duplicates():
    nodes = _nodes(
        a=[],
        b=["model.pkg.a", "source.pkg.raw.t"],
        c=["model.pkg.b", "model.pkg.a", "source.pkg.raw.t"],
    )

    ancestry = SelectedAncestry(nodes, frozenset({"model.pkg.a", "model.pkg.c"}))

    assert ancestry.dependencies_of("model.pkg.c") == ["model.pkg.a", "source.pkg.raw.t"]


def test_ancestry_resolves_a_diamond_of_deselected_nodes_completely():
    """
    `w -> [x, y]` and `y -> [x, b]` with `x -> a`, all three deselected: both `s` (via `w`) and `t` (via
    `y`) must reach `a` and `b`. `x` is queued behind `y` but unresolved when `y` is resolved, which
    must not be mistaken for a dependency cycle.
    """
    nodes = _nodes(
        a=[],
        b=[],
        x=["model.pkg.a"],
        y=["model.pkg.x", "model.pkg.b"],
        w=["model.pkg.x", "model.pkg.y"],
        s=["model.pkg.w"],
        t=["model.pkg.y"],
    )

    ancestry = SelectedAncestry(nodes, frozenset({f"model.pkg.{name}" for name in "sabt"}))

    assert sorted(ancestry.dependencies_of("model.pkg.s")) == ["model.pkg.a", "model.pkg.b"]
    assert sorted(ancestry.dependencies_of("model.pkg.t")) == ["model.pkg.a", "model.pkg.b"]


def test_ancestry_terminates_on_a_dependency_cycle():
    """dbt never writes a cycle, but a malformed manifest must not hang generation."""
    nodes = _nodes(x=["model.pkg.y"], y=["model.pkg.x"], top=["model.pkg.x"])

    ancestry = SelectedAncestry(nodes, frozenset({"model.pkg.top"}))

    assert not ancestry.dependencies_of("model.pkg.top")


def test_read_selected_ids_reports_a_missing_file_by_path(tmp_path):
    missing = tmp_path / "selected.json"

    with pytest.raises(FileNotFoundError, match="selected.json"):
        read_selected_ids(str(missing))


def test_read_selected_ids_reports_a_directory_by_path(tmp_path):
    directory = tmp_path / "selected_dir"
    directory.mkdir()

    with pytest.raises(ValueError, match=r"Cannot read the selection file .*selected_dir"):
        read_selected_ids(str(directory))


def test_read_selected_ids_reports_an_unreadable_file_by_path(tmp_path):
    selected = tmp_path / "selected.json"
    selected.write_text(_lines("model.pkg.a"), encoding="utf-8")
    selected.chmod(0)
    try:
        if os.access(selected, os.R_OK):
            pytest.skip("file permissions are not enforced for this user")
        with pytest.raises(ValueError, match=r"Cannot read the selection file .*selected\.json"):
            read_selected_ids(str(selected))
    finally:
        selected.chmod(0o600)


def test_read_selected_ids_names_the_encoding_when_the_file_is_not_utf8(tmp_path):
    selected = tmp_path / "selected.json"
    selected.write_bytes(_lines("model.pkg.a").encode("utf-16"))

    with pytest.raises(ValueError, match=r"selected\.json is not UTF-8 text"):
        read_selected_ids(str(selected))


def test_read_selected_ids_returns_the_ids(tmp_path):
    selected = tmp_path / "selected.json"
    selected.write_text(_lines("model.pkg.a"), encoding="utf-8")

    assert read_selected_ids(str(selected)) == {"model.pkg.a"}


def test_read_selected_ids_does_not_check_the_manifest(tmp_path):
    """The factory validates against the manifest once, for the CLI and library alike; reading only parses."""
    selected = tmp_path / "selected.json"
    selected.write_text(_lines("model.pkg.not_in_any_manifest"), encoding="utf-8")

    assert read_selected_ids(str(selected)) == {"model.pkg.not_in_any_manifest"}
