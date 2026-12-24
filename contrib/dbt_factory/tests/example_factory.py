"""Builds the factory the way this example configures it (serverless notebook tasks).

Used by the example-specific tests and by update_expected_tasks.py, so the saved snapshot can't
drift from what the tests expect. Not synced from upstream.
"""

from databricks_dbt_factory.dbt_factory import DbtFactory
from databricks_dbt_factory.dbt_task import DbtTaskOptions
from databricks_dbt_factory.task_factory import (
    DbtDependencyResolver,
    ModelTaskFactory,
    SeedTaskFactory,
    SnapshotTaskFactory,
    TestTaskFactory,
)


def create_dbt_factory(bundle_tests: bool = False) -> DbtFactory:
    resolver = DbtDependencyResolver()
    task_options = DbtTaskOptions(
        environment_key="Default",
        notebook_path="./notebooks/dbt_runner.py",
    )
    dbt_options = "--target dev"

    task_factories = {
        "model": ModelTaskFactory(resolver, task_options, dbt_options),
        "snapshot": SnapshotTaskFactory(resolver, task_options, dbt_options),
        "seed": SeedTaskFactory(resolver, task_options, dbt_options),
        "test": TestTaskFactory(resolver, task_options, dbt_options),
    }

    return DbtFactory(task_factories, bundle_tests=bundle_tests)
