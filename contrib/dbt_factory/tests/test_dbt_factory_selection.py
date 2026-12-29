"""Task generation restricted to the unique ids `dbt ls` selected.

Selection is dbt's: the factory never interprets a selector. It receives the ids and emits tasks
for them only, while everything that must hold across the whole project — selector exactness, test
gating, ancestry — is still computed from the full manifest.
"""

import pytest

from databricks_dbt_factory.dbt_factory import DbtFactory
from tests.conftest import create_dbt_factory
from tests.test_dbt_factory import _model, _source, _test, _unit_test


def _keys(tasks: list[dict]) -> set[str]:
    return {task["task_key"] for task in tasks}


def _task(tasks: list[dict], key: str) -> dict:
    return next(task for task in tasks if task["task_key"] == key)


def _deps(task: dict) -> set[str]:
    return {dep["task_key"] for dep in task.get("depends_on", [])}


def _chain(*names: str) -> dict:
    """Models where each one refs the previous: a -> b -> c ..."""
    entries = []
    previous: str | None = None
    for name in names:
        entries.append(_model("pkg", name, depends_on=[previous] if previous else None))
        previous = f"model.pkg.{name}"
    return dict(entries)


def test_only_selected_resources_get_tasks(dbt_factory):
    nodes = _chain("a", "b", "c")

    tasks = dbt_factory.create_tasks({"nodes": nodes}, selected_ids=frozenset({"model.pkg.a", "model.pkg.c"}))

    assert _keys(tasks) == {"a_model", "c_model"}


def test_dependencies_are_rewired_through_a_deselected_model(dbt_factory):
    """`a -> b -> c` with `b` deselected: `c` must still run after `a`, as `dbt build --select 'a c'` does."""
    nodes = _chain("a", "b", "c")

    tasks = dbt_factory.create_tasks({"nodes": nodes}, selected_ids=frozenset({"model.pkg.a", "model.pkg.c"}))

    assert _deps(_task(tasks, "c_model")) == {"a_model"}


def test_dependencies_are_rewired_through_several_deselected_levels(dbt_factory):
    nodes = _chain("a", "b", "c", "d", "e")

    tasks = dbt_factory.create_tasks(
        {"nodes": nodes}, selected_ids=frozenset({"model.pkg.a", "model.pkg.b", "model.pkg.e"})
    )

    assert _deps(_task(tasks, "b_model")) == {"a_model"}
    assert _deps(_task(tasks, "e_model")) == {"b_model"}


def test_rewiring_stops_at_the_nearest_selected_ancestor(dbt_factory):
    """With the whole chain selected nothing is rewired: `c` waits for `b` only, not for `a` as well."""
    nodes = _chain("a", "b", "c")

    tasks = dbt_factory.create_tasks(
        {"nodes": nodes}, selected_ids=frozenset({"model.pkg.a", "model.pkg.b", "model.pkg.c"})
    )

    assert _deps(_task(tasks, "c_model")) == {"b_model"}


def test_rewiring_follows_every_branch_of_a_diamond(dbt_factory):
    nodes = dict(
        [
            _model("pkg", "root"),
            _model("pkg", "left", depends_on=["model.pkg.root"]),
            _model("pkg", "right", depends_on=["model.pkg.root"]),
            _model("pkg", "leaf", depends_on=["model.pkg.left", "model.pkg.right"]),
        ]
    )

    tasks = dbt_factory.create_tasks({"nodes": nodes}, selected_ids=frozenset({"model.pkg.root", "model.pkg.leaf"}))

    assert _deps(_task(tasks, "leaf_model")) == {"root_model"}


def test_selected_tasks_are_identical_to_the_same_tasks_of_a_full_run(dbt_factory):
    """Selection only removes tasks and rewires edges: every emitted command is the full run's."""
    nodes = _chain("a", "b", "c")
    manifest = {"nodes": nodes}

    full = {task["task_key"]: task for task in dbt_factory.create_tasks(manifest)}
    selected = dbt_factory.create_tasks(manifest, selected_ids=frozenset({"model.pkg.a", "model.pkg.c"}))

    for task in selected:
        assert task["dbt_task"] == full[task["task_key"]]["dbt_task"]


def test_exactness_is_still_checked_against_the_deselected_nodes(dbt_factory):
    """
    A deselected node can make a selector inexact, because dbt runs it against the whole project.

    `b` nests under `a` and their Windows-style paths leave no `file:` term to tell them apart, so
    `a` is refused even though `b` is not selected.
    """
    nodes = dict(
        [
            _model("pkg", "a", fqn=["pkg", "a"], path="models\\a.sql"),
            _model("pkg", "b", fqn=["pkg", "a", "b"], path="models\\a\\b.sql"),
        ]
    )

    with pytest.raises(ValueError, match=r"also runs model\.pkg\.b"):
        dbt_factory.create_tasks({"nodes": nodes}, selected_ids=frozenset({"model.pkg.a"}))


def test_only_the_tests_dbt_selected_are_emitted(dbt_factory):
    nodes = dict(
        [
            _model("pkg", "a"),
            _model("pkg", "b"),
            _test("pkg", "t_a", ["model.pkg.a"], test_name="not_null"),
            _test("pkg", "t_b", ["model.pkg.b"], test_name="not_null"),
        ]
    )

    tasks = dbt_factory.create_tasks({"nodes": nodes}, selected_ids=frozenset({"model.pkg.a", "test.pkg.t_a"}))

    assert _keys(tasks) == {"a_model", "t_a_test"}
    assert _deps(_task(tasks, "t_a_test")) == {"a_model"}


def test_a_cross_model_test_keeps_only_its_selected_parents_as_dependencies(dbt_factory):
    """dbt's eager indirect selection runs a `relationships` test when either parent is selected."""
    nodes = dict(
        [
            _model("pkg", "a"),
            _model("pkg", "b"),
            _test("pkg", "rel", ["model.pkg.a", "model.pkg.b"], test_name="relationships"),
        ]
    )

    tasks = dbt_factory.create_tasks({"nodes": nodes}, selected_ids=frozenset({"model.pkg.a", "test.pkg.rel"}))

    assert _keys(tasks) == {"a_model", "rel_test"}
    assert _deps(_task(tasks, "rel_test")) == {"a_model"}


def test_a_test_of_a_deselected_resource_is_not_ordered_after_that_resources_ancestors(dbt_factory):
    """
    Known limitation: `a -> b` with `b` deselected and a test on `b` selected runs the test unordered against `a`.

    The job does not rebuild `b`, so the test reads whatever `b` already holds. `dbt build` would still order
    the test after `a` (checked on dbt-core 1.12.0 with duckdb), which matters only when `b` is a view over `a`.
    Pinned so the gap is recorded rather than looking handled.
    """
    nodes = dict(
        [
            _model("pkg", "a"),
            _model("pkg", "b", depends_on=["model.pkg.a"]),
            _test("pkg", "t_b", ["model.pkg.b"], test_name="not_null"),
        ]
    )

    tasks = dbt_factory.create_tasks({"nodes": nodes}, selected_ids=frozenset({"model.pkg.a", "test.pkg.t_b"}))

    assert _deps(_task(tasks, "t_b_test")) == set()


def test_ordering_survives_a_function_between_two_selected_models(dbt_factory):
    """
    `b -> plus_b (a UDF) -> d`: dbt lists `function.*` in its own manifest section, not under `nodes`, and
    `dbt ls --select +d` selects `b`, the function and `d` (checked on dbt-core 1.12.0). Ordering is read
    through the function, which gets no task of its own.
    """
    nodes = dict([_model("pkg", "b"), _model("pkg", "d", depends_on=["function.pkg.plus_b"])])
    functions = {"function.pkg.plus_b": {"resource_type": "function", "depends_on": {"nodes": ["model.pkg.b"]}}}

    tasks = dbt_factory.create_tasks(
        {"nodes": nodes, "functions": functions}, selected_ids=frozenset({"model.pkg.b", "model.pkg.d"})
    )

    assert _deps(_task(tasks, "d_model")) == {"b_model"}


def _function_between_b_and_d() -> dict:
    """`b -> plus_b (a UDF) -> d`, with a test on `b`: dbt keeps the function in its own manifest section."""
    nodes = dict(
        [
            _model("pkg", "b"),
            _model("pkg", "d", depends_on=["function.pkg.plus_b"]),
            _test("pkg", "t_b", ["model.pkg.b"], test_name="not_null"),
        ]
    )
    functions = {"function.pkg.plus_b": {"resource_type": "function", "depends_on": {"nodes": ["model.pkg.b"]}}}
    return {"nodes": nodes, "functions": functions}


def test_a_test_gate_survives_a_function_between_two_selected_models(dbt_factory):
    """`d` waits for `b`'s test, as `dbt build --select 'b d'` skips `d` when that test fails."""
    tasks = dbt_factory.create_tasks(
        _function_between_b_and_d(), selected_ids=frozenset({"model.pkg.b", "model.pkg.d", "test.pkg.t_b"})
    )

    assert _deps(_task(tasks, "d_model")) == {"b_model", "t_b_test"}


def test_a_full_project_run_keeps_the_gate_across_a_function(dbt_factory):
    """Generating without a selection must order the same way as selecting every resource."""
    tasks = dbt_factory.create_tasks(_function_between_b_and_d())

    assert _deps(_task(tasks, "d_model")) == {"b_model", "t_b_test"}


@pytest.mark.parametrize("selected", [None, frozenset({"model.pkg.b", "model.pkg.d", "test.pkg.t_b"})])
def test_a_bundled_model_waits_for_the_bundle_across_a_function(selected):
    """In bundled mode the tests of `b` run in `b_test`, so `d` waits for that task."""
    tasks = create_dbt_factory(bundle_tests=True).create_tasks(_function_between_b_and_d(), selected_ids=selected)

    assert _deps(_task(tasks, "d_model")) == {"b_test"}


def test_a_disabled_function_is_not_walked_through(dbt_factory):
    nodes = dict([_model("pkg", "b"), _model("pkg", "d", depends_on=["function.pkg.plus_b"])])
    functions = {
        "function.pkg.plus_b": {
            "resource_type": "function",
            "config": {"enabled": False},
            "depends_on": {"nodes": ["model.pkg.b"]},
        }
    }

    tasks = dbt_factory.create_tasks(
        {"nodes": nodes, "functions": functions}, selected_ids=frozenset({"model.pkg.b", "model.pkg.d"})
    )

    assert _deps(_task(tasks, "d_model")) == set()


def test_the_library_refuses_an_id_the_manifest_does_not_hold(dbt_factory):
    """Validation is the library's, not only the CLI's: a typo next to a valid id must not be dropped silently."""
    nodes = _chain("a")

    with pytest.raises(ValueError, match=r"model\.pkg\.typo"):
        dbt_factory.create_tasks({"nodes": nodes}, selected_ids=frozenset({"model.pkg.a", "model.pkg.typo"}))


def test_partitioning_refuses_an_id_the_manifest_does_not_hold(dbt_factory):
    nodes = _chain("a")

    with pytest.raises(ValueError, match=r"model\.pkg\.typo"):
        dbt_factory.create_partitions(
            {"nodes": nodes}, ["domain:x"], selected_ids=frozenset({"model.pkg.a", "model.pkg.typo"})
        )


def test_the_library_refuses_a_selected_id_that_is_disabled(dbt_factory):
    nodes = _chain("a", "b")
    nodes["model.pkg.b"]["config"] = {"enabled": False}

    with pytest.raises(ValueError, match=r"model\.pkg\.b"):
        dbt_factory.create_tasks({"nodes": nodes}, selected_ids=frozenset({"model.pkg.a", "model.pkg.b"}))


def test_test_gates_are_computed_from_the_full_graph(dbt_factory):
    """
    `a -> b -> c` with a test on `a` and `b` deselected: `c` must still wait for the test on `a`.

    Whether a test can gate a node depends on the node's ancestors, so reading them from a trimmed
    graph would lose the gate together with `b`.
    """
    nodes = {**_chain("a", "b", "c"), **dict([_test("pkg", "t_a", ["model.pkg.a"], test_name="not_null")])}

    tasks = dbt_factory.create_tasks(
        {"nodes": nodes}, selected_ids=frozenset({"model.pkg.a", "model.pkg.c", "test.pkg.t_a"})
    )

    assert _deps(_task(tasks, "c_model")) == {"a_model", "t_a_test"}


def test_bundled_tests_are_emitted_only_for_resources_with_selected_tests():
    factory = create_dbt_factory(bundle_tests=True)
    nodes = dict(
        [
            _model("pkg", "a"),
            _model("pkg", "b"),
            _test("pkg", "t_a", ["model.pkg.a"], test_name="not_null"),
            _test("pkg", "t_b", ["model.pkg.b"], test_name="not_null"),
        ]
    )

    tasks = factory.create_tasks(
        {"nodes": nodes}, selected_ids=frozenset({"model.pkg.a", "model.pkg.b", "test.pkg.t_a"})
    )

    assert _keys(tasks) == {"a_model", "b_model", "a_test"}


def test_unit_tests_are_emitted_only_when_selected(dbt_factory):
    nodes = dict([_model("pkg", "a")])
    unit_tests = dict(
        [
            _unit_test("pkg", "a", "ut_one", depends_on=["model.pkg.a"]),
            _unit_test("pkg", "a", "ut_two", depends_on=["model.pkg.a"]),
        ]
    )

    tasks = dbt_factory.create_tasks(
        {"nodes": nodes, "unit_tests": unit_tests},
        selected_ids=frozenset({"model.pkg.a", "unit_test.pkg.a.ut_one"}),
    )

    assert len(tasks) == 2
    assert not any("ut_two" in task["task_key"] for task in tasks)


def test_ids_of_resources_without_a_task_are_ignored(dbt_factory):
    """`dbt ls` also lists exposures, metrics and the like, for which the factory builds nothing."""
    nodes = dict([_model("pkg", "a")])

    tasks = dbt_factory.create_tasks(
        {"nodes": nodes, "exposures": {"exposure.pkg.dashboard": {}}},
        selected_ids=frozenset({"model.pkg.a", "exposure.pkg.dashboard"}),
    )

    assert _keys(tasks) == {"a_model"}


def test_bundled_mode_emits_selected_cross_model_and_unit_tests_only():
    """Cross-model and zero-reference tests are emitted as their own tasks; unselected ones are not."""
    factory = create_dbt_factory(bundle_tests=True)
    nodes = dict(
        [
            _model("pkg", "a"),
            _model("pkg", "b"),
            _test("pkg", "rel_ab", ["model.pkg.a", "model.pkg.b"], test_name="relationships"),
            _test("pkg", "rel_ba", ["model.pkg.b", "model.pkg.a"], test_name="relationships"),
            _test("pkg", "singular", []),
        ]
    )
    unit_tests = dict(
        [
            _unit_test("pkg", "a", "ut_one", depends_on=["model.pkg.a"]),
            _unit_test("pkg", "a", "ut_two", depends_on=["model.pkg.a"]),
        ]
    )

    tasks = factory.create_tasks(
        {"nodes": nodes, "unit_tests": unit_tests},
        selected_ids=frozenset(
            {"model.pkg.a", "test.pkg.rel_ab", "test.pkg.singular", "unit_test.pkg.a.ut_one"},
        ),
    )

    keys = _keys(tasks)
    assert {"a_model", "rel_ab_test", "singular_test", "a_test"} <= keys
    assert "b_model" not in keys
    assert "rel_ba_test" not in keys
    assert _deps(_task(tasks, "rel_ab_test")) == {"a_model"}


def test_seeds_and_snapshots_are_selected_and_rewired_like_models(dbt_factory):
    nodes = dict(
        [
            ("seed.pkg.s", {**_model("pkg", "s")[1], "resource_type": "seed"}),
            _model("pkg", "mid", depends_on=["seed.pkg.s"]),
            (
                "snapshot.pkg.snap",
                {**_model("pkg", "snap", depends_on=["model.pkg.mid"])[1], "resource_type": "snapshot"},
            ),
        ]
    )

    tasks = dbt_factory.create_tasks({"nodes": nodes}, selected_ids=frozenset({"seed.pkg.s", "snapshot.pkg.snap"}))

    assert _keys(tasks) == {"s_seed", "snap_snapshot"}
    assert _deps(_task(tasks, "snap_snapshot")) == {"s_seed"}


def test_task_keys_do_not_depend_on_the_selection(dbt_factory):
    """
    A resource keeps the task key it has in a full run, however few others are selected.

    Two packages both define `orders`, so a full run disambiguates both keys. Deriving keys from the
    selected ids alone would hand the survivor the plain `orders_model`, so the same model would be a
    different task, with different run history and alerts, in every job it appears in.
    """
    manifest = {"nodes": dict([_model("pkg_a", "orders"), _model("pkg_b", "orders")])}

    full = _keys(dbt_factory.create_tasks(manifest))
    selected = _keys(dbt_factory.create_tasks(manifest, selected_ids=frozenset({"model.pkg_a.orders"})))

    assert full == {"pkg_a_orders_model", "pkg_b_orders_model"}
    assert selected == {"pkg_a_orders_model"}


def test_bundled_task_keys_do_not_depend_on_the_selection():
    factory = create_dbt_factory(bundle_tests=True)
    nodes = dict(
        [
            _model("pkg_a", "orders"),
            _model("pkg_b", "orders"),
            _test("pkg_a", "t_a", ["model.pkg_a.orders"], test_name="not_null"),
            _test("pkg_b", "t_b", ["model.pkg_b.orders"], test_name="not_null"),
        ]
    )

    tasks = factory.create_tasks({"nodes": nodes}, selected_ids=frozenset({"model.pkg_a.orders", "test.pkg_a.t_a"}))

    assert _keys(tasks) == {"pkg_a_orders_model", "pkg_a_orders_test"}


def test_ordering_survives_a_selected_node_that_gets_no_task():
    """A snapshot with no registered factory is selected but never becomes a task; `c` must still follow `a`."""
    factory = create_dbt_factory()
    del factory.task_factories["snapshot"]
    snapshot = {**_model("pkg", "snap", depends_on=["model.pkg.a"])[1], "resource_type": "snapshot"}
    nodes = dict(
        [
            _model("pkg", "a"),
            ("snapshot.pkg.snap", snapshot),
            _model("pkg", "c", depends_on=["snapshot.pkg.snap"]),
        ]
    )

    tasks = factory.create_tasks(
        {"nodes": nodes}, selected_ids=frozenset({"model.pkg.a", "snapshot.pkg.snap", "model.pkg.c"})
    )

    assert _keys(tasks) == {"a_model", "c_model"}
    assert _deps(_task(tasks, "c_model")) == {"a_model"}


def test_rewiring_keeps_a_nodes_own_unique_id_and_supplies_one_when_missing():
    """`_own_ids` recognises a node by `unique_id`; the rewired copy must neither lose nor change it."""
    _, with_id = _model("pkg", "a")
    with_id["unique_id"] = "model.pkg.a"
    _, without_id = _model("pkg", "b", depends_on=["model.pkg.a"])
    nodes = {"model.pkg.a": with_id, "model.pkg.b": without_id}

    rewired = DbtFactory._rewire_to_emitted(  # pylint: disable=protected-access
        nodes, {}, frozenset({"model.pkg.a", "model.pkg.b"})
    )

    assert rewired["model.pkg.a"]["unique_id"] == "model.pkg.a"
    assert rewired["model.pkg.b"]["unique_id"] == "model.pkg.b"


def test_a_bundled_source_gate_exists_only_when_dbt_selected_the_source_tests():
    """
    A source is never selected itself; a model gates on its bundled tests only if `dbt ls` listed them.

    dbt does not select a source's tests when only the model that reads the source is selected, so the
    factory adds no gate there either.
    """
    factory = create_dbt_factory(bundle_tests=True)
    source_id, source = _source("pkg", "raw", "t")
    nodes = dict(
        [
            _model("pkg", "stg", depends_on=[source_id]),
            _test("pkg", "nn", [source_id], test_name="not_null"),
        ]
    )
    manifest = {"nodes": nodes, "sources": {source_id: source}}

    with_tests = factory.create_tasks(manifest, selected_ids=frozenset({"model.pkg.stg", "test.pkg.nn"}))
    without_tests = factory.create_tasks(manifest, selected_ids=frozenset({"model.pkg.stg"}))

    assert _deps(_task(with_tests, "stg_model")) == {"raw_t_test"}
    assert _keys(without_tests) == {"stg_model"}
    assert not _deps(_task(without_tests, "stg_model"))


def test_bundled_tests_of_a_deselected_resource_are_refused():
    """A bundled test task runs after its resource's task, so tests without their resource cannot be honoured."""
    factory = create_dbt_factory(bundle_tests=True)
    nodes = dict([_model("pkg", "a"), _test("pkg", "t_a", ["model.pkg.a"], test_name="not_null")])

    with pytest.raises(ValueError, match=r"tests of 'model\.pkg\.a' but not 'model\.pkg\.a' itself"):
        factory.create_tasks({"nodes": nodes}, selected_ids=frozenset({"test.pkg.t_a"}))


def test_a_unit_test_whose_model_is_absent_does_not_count_as_a_selected_task(dbt_factory):
    """Such a unit test gets no task, so selecting only it must be refused rather than yield an empty job."""
    unit_tests = dict([_unit_test("pkg", "gone", "ut_gone", depends_on=["model.pkg.gone"])])

    with pytest.raises(ValueError, match="selects nothing"):
        dbt_factory.create_tasks(
            {"nodes": _chain("a"), "unit_tests": unit_tests},
            selected_ids=frozenset({"unit_test.pkg.gone.ut_gone"}),
        )


def test_an_empty_selection_is_refused(dbt_factory):
    with pytest.raises(ValueError, match="selects nothing"):
        dbt_factory.create_tasks({"nodes": _chain("a")}, selected_ids=frozenset())


def test_a_selection_naming_no_resource_the_factory_builds_is_refused(dbt_factory):
    """Only an exposure was selected: the generated job would have no tasks."""
    with pytest.raises(ValueError, match="selects nothing"):
        dbt_factory.create_tasks(
            {"nodes": _chain("a"), "exposures": {"exposure.pkg.dashboard": {}}},
            selected_ids=frozenset({"exposure.pkg.dashboard"}),
        )


def test_without_a_selection_every_resource_is_emitted(dbt_factory):
    tasks = dbt_factory.create_tasks({"nodes": _chain("a", "b")})

    assert _keys(tasks) == {"a_model", "b_model"}
