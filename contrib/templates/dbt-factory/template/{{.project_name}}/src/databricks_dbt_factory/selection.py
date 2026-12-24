"""Reads the resource selection produced by `dbt ls`.

Selection is dbt's job: the factory never interprets a selector and never trims the manifest. A
pipeline runs `dbt ls --select <selector> --output json --output-keys unique_id --quiet` and hands the
output to `--select-file`; the factory then builds tasks for exactly those unique ids.

Two rules keep it that way:

* **Do not re-implement dbt's selection.** dbt alone resolves every selector form (`path:` globs,
  intersections, `config:`, `state:`, `--exclude`, YAML selectors) and decides which tests run
  (`--indirect-selection`). A factory-side matcher has to model that and drifts from it, so a selector
  dbt supports would silently select nothing or the wrong nodes.
* **Restrict which tasks are emitted, not what the factory can see.** Each task addresses its resource
  with a dbt selector that dbt resolves against the *whole* project at run time, so proving that
  selector exact needs the whole manifest. Exactness, test gating and ancestry are therefore computed
  from the full manifest, and a selected resource depends on its nearest *selected* ancestors
  (`SelectedAncestry`) so ordering survives a deselected model in between.
"""

import json

# Every manifest section an enabled resource that `dbt ls` lists can come from. The factory builds tasks
# for only some of them, but `dbt ls` lists the others too (user-defined functions included), so an id is
# "unknown" only when it is in none of them. `disabled` is deliberately absent: `dbt ls` never lists a
# disabled resource, so such an id means the selection file and the manifest come from different project
# states.
_MANIFEST_SECTIONS = (
    "nodes",
    "sources",
    "unit_tests",
    "exposures",
    "metrics",
    "semantic_models",
    "saved_queries",
    "groups",
    "functions",
)


def is_enabled(entry: dict) -> bool:
    """Whether a manifest entry is enabled. dbt can leave `config.enabled: false` entries in their section."""
    return (entry.get("config") or {}).get("enabled") is not False


# How many unknown ids an error names. Not a dbt limit: a selection file from a different project state can
# leave nearly every id unknown, and listing thousands would bury the message. The total is still reported
# ("and N more"), and the first few ids are enough to tell which project, manifest or target is mismatched.
_MAX_REPORTED_IDS = 10


def parse_selected_ids(text: str) -> frozenset[str]:
    """
    Parses `dbt ls --output json --output-keys unique_id` output into a set of unique ids.

    Each non-blank line must be a JSON object with a `unique_id` key. Any other line is rejected rather
    than skipped: a skipped line would silently shrink the job. A bare name is not accepted, because dbt's
    default output prints fqns and an fqn can equal another resource's unique id.

    Raises:
        ValueError: on a line that is not such an object, or when no id is present.
    """
    selected: set[str] = set()
    for number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        if not line.startswith("{"):
            raise ValueError(
                f"Cannot read line {number} of the selection file: {line!r} is not a JSON object with a "
                f"`unique_id`. Generate the file with `dbt ls --output json --output-keys unique_id --quiet`; "
                f"without `--quiet` dbt also prints log lines to stdout."
            )
        selected.add(_unique_id_of(line, number))
    if not selected:
        raise ValueError(
            "The selection file selects nothing, so the generated job would have no tasks. "
            "Check the selector passed to `dbt ls`."
        )
    return frozenset(selected)


def validate_selected_ids(selected_ids: frozenset[str], manifest: dict) -> None:
    """
    Refuses ids that are not an enabled entry of any section of the manifest.

    Such an id means the selection and the manifest come from different project states, so tasks
    built from them would not be the ones dbt selected.
    """
    known: set[str] = set()
    for section in _MANIFEST_SECTIONS:
        known.update(unique_id for unique_id, entry in (manifest.get(section) or {}).items() if is_enabled(entry))
    unknown = sorted(selected_ids - known)
    if unknown:
        shown = ", ".join(unknown[:_MAX_REPORTED_IDS])
        more = f" (and {len(unknown) - _MAX_REPORTED_IDS} more)" if len(unknown) > _MAX_REPORTED_IDS else ""
        raise ValueError(
            f"The selection lists ids that are not enabled in the manifest: {shown}{more}. Run `dbt parse` and "
            f"`dbt ls` against the same project state, target and vars."
        )


def read_selected_ids(path: str) -> frozenset[str]:
    """Reads and parses the selection file at `path`; `DbtFactory` validates the ids against the manifest."""
    try:
        with open(path, encoding="utf-8") as selection_file:
            text = selection_file.read()
    except FileNotFoundError:
        raise
    except OSError as error:
        raise ValueError(f"Cannot read the selection file {path}: {error.strerror or error}.") from error
    except UnicodeDecodeError as error:
        raise ValueError(
            f"The selection file {path} is not UTF-8 text ({error.reason}). Save the output of "
            f"`dbt ls --output json --output-keys unique_id --quiet` as UTF-8."
        ) from error
    return parse_selected_ids(text)


class SelectedAncestry:
    """
    Resolves a selected node's dependencies to its nearest *selected* ancestors.

    A deselected node between two selected ones is walked through rather than dropped, so `a -> b -> c`
    selected as `a c` still orders `c` after `a`, as `dbt build --select 'a c'` does. Dependencies that
    are not deselected nodes (selected nodes, sources) are kept as they are. The walk is iterative and
    memoised, so deep or wide deselected regions cost one visit per node.

    `selected` is the set of nodes that stay as dependencies. The factory passes the nodes that become
    tasks, so a selected node that gets no task is walked through like a deselected one: a dependency on
    it would resolve to no task key and silently drop the ordering behind it.
    """

    def __init__(self, dbt_nodes: dict, selected: frozenset[str]):
        self._nodes = dbt_nodes
        self._selected = selected
        self._through: dict[str, list[str]] = {}

    def dependencies_of(self, full_name: str) -> list[str]:
        """`full_name`'s dependencies, each deselected one replaced by what it depends on, transitively."""
        for dependency in self._direct(full_name):
            if self._is_deselected(dependency):
                self._through_deselected(dependency)
        return self._flatten(full_name)

    def _direct(self, full_name: str) -> list[str]:
        return self._nodes[full_name].get("depends_on", {}).get("nodes", [])

    def _is_deselected(self, dependency: str) -> bool:
        return dependency in self._nodes and dependency not in self._selected

    def _through_deselected(self, full_name: str) -> list[str]:
        """What a deselected node stands for: its own dependencies with deselected ones resolved the same way."""
        if full_name not in self._through:
            self._walk(full_name)
        return self._through[full_name]

    def _walk(self, start: str) -> None:
        """
        Post-order walk from `start`, memoising every deselected node it resolves.

        A node is on the current path only once the walk has *entered* it. A dependency that is merely
        queued behind a sibling is not: it must still be resolved first, or the sibling is memoised
        without its ancestors.
        """
        on_path: set[str] = set()
        stack = [start]
        while stack:
            current = stack[-1]
            if current in self._through:
                stack.pop()
                continue
            on_path.add(current)
            pending: list[str] = []
            for dependency in self._direct(current):
                if self._is_deselected(dependency) and dependency not in self._through and dependency not in on_path:
                    pending.append(dependency)
            if pending:
                stack.extend(pending)
                continue
            self._through[current] = self._flatten(current)
            on_path.discard(current)
            stack.pop()

    def _flatten(self, full_name: str) -> list[str]:
        """Direct dependencies with each memoised deselected one replaced by its resolution.

        A dependency still unresolved here is on a dependency cycle (which dbt never writes) and contributes nothing.
        """
        resolved: list[str] = []
        for dependency in self._direct(full_name):
            resolved.extend(self._through.get(dependency, []) if self._is_deselected(dependency) else [dependency])
        return list(dict.fromkeys(resolved))


def _unique_id_of(line: str, number: int) -> str:
    try:
        entry = json.loads(line)
    except json.JSONDecodeError as error:
        raise ValueError(f"Cannot read line {number} of the selection file: invalid JSON ({error.msg}).") from error
    unique_id = entry.get("unique_id") if isinstance(entry, dict) else None
    if not isinstance(unique_id, str) or not unique_id:
        raise ValueError(
            f"Cannot read line {number} of the selection file: it has no `unique_id`. Generate the file with "
            f"`dbt ls --output json --output-keys unique_id --quiet`."
        )
    return unique_id
