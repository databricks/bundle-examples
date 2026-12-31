# User-Defined Table Functions in Unity Catalog

This project registers a Python User-Defined Table Function (UDTF) in Unity Catalog using Declarative Automation Bundles. Deployment runs the registration job automatically, making the function available to SQL users with the required Unity Catalog privileges.

**Learn more:** [Introducing Python UDTFs in Unity Catalog](https://www.databricks.com/blog/introducing-python-user-defined-table-functions-udtfs-unity-catalog)

## Concrete example: Definition and Usage

This project includes a k-means clustering algorithm as a UDTF.

### Python Implementation

The handler in [`src/kmeans_udtf.py`](src/kmeans_udtf.py) has the following signatures (validation and clustering logic omitted):

```python
class SklearnKMeans:
    def __init__(self):
        self.id_col = None
        self.feature_cols = None
        self.k = None
        self.rows = []
        self.features = []

    def eval(self, row, id_column, columns, k):
        ...

    def terminate(self):
        ...
```

Spark constructs the handler without arguments, passes SQL arguments to `eval` for each input row, and calls `terminate` to fit the model and return cluster assignments. Missing column names and NULL values raise an error. Filter or impute NULLs before calling the function; zero is a valid feature value.

### SQL Usage

After deployment, replace the catalog and schema below with your configured values:

```sql
SELECT * FROM main.your_schema.k_means(
    input_data => TABLE(SELECT * FROM my_data) WITH SINGLE PARTITION,
    id_column => 'id',
    columns => array('feature1', 'feature2', 'feature3'),
    k => 3
)
```

`WITH SINGLE PARTITION` sends all input rows to one handler, so every cluster ID comes from the same fitted model. Without it, Spark can fit independent models per partition and return inconsistent cluster IDs. This example buffers all rows in memory, so use data that fits in one Python worker. Cluster labels are arbitrary; compare which rows belong together rather than the numeric label itself.

The UDTF can be called from SQL queries in notebooks, dashboards, or other SQL clients. See [`explorations/sample_notebook.ipynb`](explorations/sample_notebook.ipynb) for complete examples. Set its catalog and schema widgets to the deployed values; its sample data uses a session temporary view.

## Getting Started With This Project

### Prerequisites

* A Databricks workspace with Unity Catalog and serverless jobs enabled.
* Databricks CLI 1.13.0 or later, authenticated with a named profile. The bundle uses the direct deployment engine because `job_runs` deploy triggers require it.
* Python 3.10-3.12 and the `uv` package manager.
* Permission to use the catalog, create a schema if it does not exist, and create functions in the chosen schema. SQL callers need `USE CATALOG`, `USE SCHEMA`, and `EXECUTE` on the function.
* Compute that supports Unity Catalog Python UDTFs and includes NumPy and scikit-learn in the function's Python environment. Local `uv` dependencies do not install packages into that remote environment.

### Setup and Testing

Run these commands from this directory. Replace `PROFILE` with your chosen Databricks CLI profile:

```bash
uv sync --dev --locked
uv run pytest -m "not integration"
```

The local tests exercise the handler and registration SQL without connecting to a workspace. The integration test creates a uniquely named schema in the selected catalog, registers and executes the UDTF with multipartition input, and removes its function and empty schema afterwards:

```bash
DATABRICKS_CONFIG_PROFILE=PROFILE DATABRICKS_TEST_CATALOG=main uv run pytest -m integration
```

The integration test uses configured compute, falling back to serverless when no cluster is configured. Set `DATABRICKS_TEST_CATALOG` to a catalog where you can create schemas.

### Deployment

The selected profile supplies the workspace host. Configure the catalog/schema variables in `databricks.yml` or pass `--var catalog=CATALOG,schema=SCHEMA`. For production, also replace the example deployer identity in `workspace.root_path` and `permissions`.

Deploy to dev:

```bash
databricks bundle validate --strict --target dev --profile PROFILE
databricks bundle deploy --target dev --profile PROFILE
```

Deploy to production:

```bash
databricks bundle validate --strict --target prod --profile PROFILE
databricks bundle deploy --target prod --profile PROFILE
```

Every deployment runs `resources.job_runs.register_udtf`, which invokes `register_udtf_job`. The CLI waits for the registration job to succeed and fails deployment if the job fails. No schedule or separate `bundle run` command is needed, including in development mode.

If this target was previously deployed with Terraform, deploy once more after state migration to register the UDTF through the deploy-triggered job run.

The registration job creates the schema if needed, then creates or replaces `main.your_username.k_means` (dev) or `main.prod.k_means` (prod) with the default variables. Configure distinct schemas for separate deployments to avoid replacing the same function.

### Unregistering and Cleanup

Run the unregister action **before** destroying the bundle, using the same profile, target, and variable overrides used for deployment:

```bash
databricks bundle run register_udtf_job --target dev --profile PROFILE --params action=unregister
databricks bundle destroy --target dev --profile PROFILE
```

The unregister action runs `DROP FUNCTION IF EXISTS` for the configured function. Removing the job, removing the job-run resource, or running `bundle destroy` alone does not unregister the function. There is no destroy-time job trigger. A later deployment registers the function again.

The schema is left in place because it may already exist or contain other objects. It is intentionally not a bundle-managed schema, whose destruction would remove those contents too. Remove an unused empty schema separately if desired.

## Learn More

- [Introducing Python UDTFs in Unity Catalog](https://www.databricks.com/blog/introducing-python-user-defined-table-functions-udtfs-unity-catalog) - Blog post covering UDTF concepts and use cases
- [Python UDTFs Documentation](https://docs.databricks.com/udf/udtf-unity-catalog.html) - Official documentation
- [Databricks Asset Bundles](https://docs.databricks.com/dev-tools/bundles/index.html) - CI/CD and deployment framework
- [Unity Catalog Functions](https://docs.databricks.com/udf/unity-catalog.html) - Governance and sharing
- [Bundle CI/CD](https://docs.databricks.com/dev-tools/bundles/ci-cd.html)
