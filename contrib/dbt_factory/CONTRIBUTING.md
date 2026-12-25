# Contributing to dbt-factory

Thanks for contributing! This guide covers the **dbt-factory** template
([`contrib/templates/dbt-factory`](../templates/dbt-factory)) and this ready-to-run example
([`contrib/dbt_factory`](.)). Most development happens from this example directory — it has the
`Makefile`, the unit tests, and the end-to-end test.

## First principles

- Keep a generated project **self-contained and dependency-light** — it should run with just `uv`
  and the Databricks CLI, with no per-model YAML to maintain.
- The factory core under `src/databricks_dbt_factory/` is **vendored**, not developed here — see
  [Vendored factory](#vendored-factory).
- **Expose the most performant defaults, not every option.** The template wires up the factory's
  recommended options; the upstream CLI offers more, and not all of it belongs in the template. When a
  sync brings a new upstream option, decide deliberately whether to expose it, and say so in the PR.
- **Serverless is the default** compute and the **job cluster** path is opt-in; keep both working.

## Local setup

Requirements:

- Python (`>=3.10,<3.13`, per `pyproject.toml`)
- The [`uv`](https://docs.astral.sh/uv/) package manager
- The [Databricks CLI](https://docs.databricks.com/dev-tools/cli/databricks-cli.html)

Install the development environment:

```
$ make setup      # == uv sync --dev  (into .venv)
```

`uv.lock` is git-ignored here, so the lockfile is regenerated locally. Tools that affect CI results
are therefore pinned in `pyproject.toml` — notably `ruff` (see [Ruff version](#ruff-version)).

Prefer the `make` targets over calling `uv`/`dbt`/`databricks` directly where one exists:
`make manifest`, `make validate`, `make deploy`, `make run`, `make test`, `make test-e2e`.

## Before you open a PR (Definition of Done)

Run these locally — they mirror the CI gates plus the manual checks:

1. **Format** — `uv run ruff format .` The `fmt` CI runs `ruff format --check`, so unformatted code
   fails the build. Use the pinned ruff from `uv run` — see [Ruff version](#ruff-version).
2. **Unit tests** — `make test` (offline; no workspace needed). This is the fast gate.
3. **End-to-end** — `make test-e2e` deploys, runs, verifies, and tears down a real job for **both**
   compute modes (serverless and job cluster). It is **not** a CI gate, so run it locally before
   merging any change to the factory or template. It needs `DATABRICKS_*` / `DBT_FACTORY_*`
   environment variables — see [`tests/e2e/README.md`](tests/e2e/README.md).
4. **Snapshot** — if you intentionally changed the generated task output, refresh the saved snapshot
   with `make test-update-expected-tasks` and commit the result.
5. **Docs** — update the relevant README(s) for any user-facing change.

### Ruff version

The shared `fmt` workflow ([`fmt.yml`](../../.github/workflows/fmt.yml)) runs `ruff format --check`
with a **pinned ruff** (currently `0.9.1`) from the repo root, and it checks both copies of this
project. `pyproject.toml` (and the template's `pyproject.toml.tmpl`) pin the **same** version so a
local `uv run ruff format --check .` gives the same answer as CI. If the workflow's version changes,
update both pins to match. Newer ruff releases format some things differently (for example Python
code blocks in Markdown), so don't "upgrade" the pin on its own.

The vendored `notebook/` directory is **excluded** from ruff (`extend-exclude` in this
`pyproject.toml`, in `pyproject.toml.tmpl`, and in
[`contrib/templates/dbt-factory/.ruff.toml`](../templates/dbt-factory/.ruff.toml), the config ruff
picks for the template's files). Upstream excludes it too, and reformatting it here would break the
byte-identical `vendor-sync` check.

## Testing

- **`make test`** — runs the vendored factory's unit tests plus an offline test of the PyDABs
  integration against the committed manifest; no workspace is required. One test compares the
  generated tasks with `tests/test_data/expected_tasks.json`, so unintended changes to the generated
  job fail the suite.
- **`make test-e2e`** — the real end-to-end check (generate → deploy → run → verify → destroy) for
  both compute modes. See [`tests/e2e/README.md`](tests/e2e/README.md) for the required environment
  and details.

### Scaffolding check

The unit tests run against the committed (pre-rendered) example, so they do **not** exercise the
template's prompts or rendering. When you change the template, scaffold a throwaway project with
`databricks bundle init` to confirm it still scaffolds correctly — do it once per compute mode
(`use_serverless = yes` and `= no`):

```
# from a neutral directory (not inside a bundle), pointing at the template:
$ databricks bundle init <repo-root>/contrib/templates/dbt-factory --output-dir /tmp/dbt-factory-check
$ cd /tmp/dbt-factory-check/<project_name>
$ make setup && make manifest && make test
```

This needs a configured Databricks CLI profile — the template resolves workspace values (such as
`smallest_node_type` and `workspace_host`) at init time. `make test-e2e` already runs `bundle init`
for both modes end-to-end, but this quick check catches rendering/prompt errors without a full
deploy.

## Keeping the template and example in sync

The template ([`contrib/templates/dbt-factory`](../templates/dbt-factory)) and this example are two
copies of the same project (the template's files are `*.tmpl`; this example is a rendered, serverless
copy). When you change a shared file — the factory core, `resources/__init__.py`, the tests, the
`Makefile`, `dbt_profiles/profiles.yml` — update **both** so the template's serverless rendering
still matches this example.

### Vendored factory

`src/databricks_dbt_factory/` is vendored from
[databricks-dbt-factory](https://github.com/mwojtyczka/databricks-dbt-factory) and pinned to the
commit recorded in [`NOTICE`](NOTICE). The `dbt-factory vendor-sync` CI check enforces that:

- each vendored file is byte-identical to that upstream commit, and
- the example and template copies are byte-identical to each other, and
- upstream's unit tests (`tests/`, minus `TESTS_EXCLUDE`) are vendored byte-identical in both copies.

So **never edit the factory here** — not even for a one-line fix. The upstream repo is the single
source of truth, and any local edit makes `vendor-sync` fail.

The workflow is always **upstream first, then sync here**:

1. **Change upstream.** Open a PR in
   [databricks-dbt-factory](https://github.com/mwojtyczka/databricks-dbt-factory) (see its
   [contributing guide](https://github.com/mwojtyczka/databricks-dbt-factory/blob/main/CONTRIBUTING.md),
   which uses its own Hatch-based `make dev`/`fmt`/`lint`/`test`/`integration` workflow). Keep the
   code formatted so it needs no reformatting when vendored (this repo's `ruff format` style, with
   the ruff version in [Ruff version](#ruff-version)) — the copies here must stay byte-identical.
   The `notebook/` directory is the exception: it is excluded from ruff here and upstream.
2. **Merge and release upstream**, and note the resulting commit SHA (40 hex chars) and version.
   CI fetches that exact commit, so it must already exist on the upstream repo.
3. **Sync here, in a separate PR**, copying the files from that commit into **both** locations:
   - `contrib/dbt_factory/src/databricks_dbt_factory/`
   - `contrib/templates/dbt-factory/template/{{.project_name}}/src/databricks_dbt_factory/`

   Only `main.py` (the CLI entry point) is intentionally left out (`VENDOR_EXCLUDE` in
   [`dbt-factory-vendor-sync.yml`](../../.github/workflows/dbt-factory-vendor-sync.yml)). If upstream
   adds, removes or renames a file, either vendor it or update `VENDOR_EXCLUDE`.
4. **Update both `NOTICE` files** (`contrib/dbt_factory/NOTICE` and the template's
   `{{.project_name}}/NOTICE`) with the same `commit <sha> (vX.Y.Z)` line. CI reads the pinned commit
   from there.
5. **Adapt the consumers if the API changed** — `resources/__init__.py`, the tests, and
   `tests/test_data/expected_tasks.json` (`make test-update-expected-tasks`) — in both copies, then
   run the Definition-of-Done checks above.

   Syncing the library does **not** expose new upstream options: `resources/__init__.py` decides what
   the template uses. Leave it unchanged unless the option belongs in the template (see
   [First principles](#first-principles)), and state the decision in the PR description.

   A stale `expected_tasks.json` after a sync is normal when upstream changed what it generates
   (for example v0.5.0 dropped the `file:` term from generic-test selectors). Refresh it, review the
   diff to confirm it contains only the intended upstream change, and call it out in the PR.

   **Upstream's unit tests are vendored too, byte-identical.** Copy these from the same upstream
   commit into `tests/` in **both** copies, together with every file in upstream's `tests/test_data/`:
   `__init__.py`, `conftest.py`, `test_dbt_factory.py`, `test_dbt_factory_selection.py`,
   `test_dbt_task.py`, `test_file_io.py`, `test_job_partition.py`, `test_job_spec.py`,
   `test_runner_secret_env.py`, `test_selection.py`, `test_task_factory.py` and `test_utils.py`.
   Not vendored: `test_app.py` and `test_app_select_file.py` (they test `main.py`) and
   `tests/integration/` (they need dbt and a workspace). `vendor-sync` checks all of them: every
   upstream test file except those matching `TESTS_EXCLUDE` in the workflow must be present and
   byte-identical in both copies. If upstream adds a unit test
   that only needs vendored modules, vendor it; if it needs something not vendored, add it to
   `TESTS_EXCLUDE`. You can reproduce the check with the diff in [Testing a sync](#testing-a-sync).

   Everything else under `tests/` is local to this project and is **not** synced:
   `test_example_tasks.py` and `example_factory.py` (notebook-task rendering and the snapshot test),
   `update_expected_tasks.py`, `test_load_resources.py` (the PyDABs glue), `e2e/` (example only), and
   `test_data/example_manifest.json` / `test_data/expected_tasks.json`. Keep local tests out of the
   upstream file names so a sync never overwrites them.

#### Testing a sync

Run these in order after syncing (or after touching anything under the vendored directories):

1. **Byte-identical check** — reproduces the `vendor-sync` CI job. From `contrib/dbt_factory`:

   ```
   $ SHA=$(grep -oE 'commit [0-9a-f]{40}' NOTICE | head -1 | awk '{print $2}')
   $ UP=$(mktemp -d) && git init -q "$UP" \
       && git -C "$UP" remote add origin https://github.com/mwojtyczka/databricks-dbt-factory \
       && git -C "$UP" fetch -q --depth 1 origin "$SHA" && git -C "$UP" checkout -q FETCH_HEAD
   $ EXCL="-x main.py -x __pycache__"
   $ diff -r $EXCL "$UP/src/databricks_dbt_factory" src/databricks_dbt_factory   # example vs upstream
   $ diff -r -x __pycache__ src/databricks_dbt_factory \
       "../templates/dbt-factory/template/{{.project_name}}/src/databricks_dbt_factory"  # example vs template
   $ T="../templates/dbt-factory/template/{{.project_name}}/tests"
   $ (cd "$UP/tests" && find . -type f -not -path '*/__pycache__/*' -not -path './integration/*' \
       -not -name 'test_app*.py') | while read -r f; do \
       cmp "$UP/tests/$f" "tests/$f"; cmp "$UP/tests/$f" "$T/$f"; done   # the vendored unit tests
   ```

   No output means success. Also confirm both `NOTICE` files cite the same commit and version.
2. **`make test`** — offline unit tests; catches API changes that break `resources/__init__.py` or
   the generated tasks (`expected_tasks.json`).
3. **Scaffolding check** — run `databricks bundle init` for both `use_serverless` values (see
   [Scaffolding check](#scaffolding-check)) to confirm the template still renders with the new code.
4. **`make test-e2e`** — deploy, run and tear down a real job in both compute modes. It isn't a CI
   gate, so run it locally for any non-trivial upstream bump and say so in the PR description.

#### Prompt for AI coding assistants

If you use an AI assistant (Claude Code, Cursor, Copilot, ...) to sync a new upstream version, you
can start from this prompt:

```
Sync the vendored databricks-dbt-factory to upstream commit <SHA> (vX.Y.Z).

First read contrib/dbt_factory/CONTRIBUTING.md in full and follow it exactly — in particular
"Vendored factory", "Testing a sync", "Before you open a PR (Definition of Done)" and
"Opening the PR". Treat it as the source of truth; if this prompt and the guide disagree,
follow the guide and tell me.

Rules:
- Never hand-edit files under src/databricks_dbt_factory/. Copy them verbatim from
  https://github.com/mwojtyczka/databricks-dbt-factory at that commit, into BOTH copies.
- If anything needs changing in the factory itself, stop and tell me — it must be fixed upstream
  first.
- Run every check from "Testing a sync" and the Definition of Done, and report the actual output.
  For checks you can't run (e.g. make test-e2e needs workspace credentials), say so explicitly
  rather than skipping silently.
- Work on a feature branch; don't push or open the PR until I confirm.
```

The "stop and tell me" rule matters most: it stops an assistant from "fixing" vendored code in
place.

## Opening the PR

Unless you have write access to
[`databricks/bundle-examples`](https://github.com/databricks/bundle-examples), work from a **fork**:

1. Fork the repo and clone your fork (keep its `main` in sync with upstream). If you have write
   access, you can branch directly in the upstream repo instead.
2. Create a feature branch from `main`, make your change, and run the Definition-of-Done checks
   above.
3. Push the branch (to your fork, or upstream if you have access) and open a PR against
   `databricks/bundle-examples` `main`, with a clear description and `Resolves #NNN` if it fixes an
   issue.
