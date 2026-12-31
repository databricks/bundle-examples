"""K-Means UDTF for Unity Catalog"""

import inspect

from pyspark.sql import SparkSession


class SklearnKMeans:
    """K-means clustering UDTF handler"""

    def __init__(self):
        self.id_col = None
        self.feature_cols = None
        self.k = None
        self.rows = []
        self.features = []

    def eval(self, row, id_column, columns, k):
        """Process each row"""
        if self.id_col is None:
            self.id_col = id_column
            self.feature_cols = columns
            self.k = max(1, int(k))

        row_dict = row.asDict(recursive=False)
        for column in [self.id_col, *self.feature_cols]:
            if column not in row_dict:
                raise ValueError(f"column {column!r} not in input")
            if row_dict[column] is None:
                raise ValueError(
                    f"column {column!r} contains NULL; filter or impute it before clustering"
                )

        feats = [float(row_dict[c]) for c in self.feature_cols]
        self.rows.append(row_dict)
        self.features.append(feats)

    def terminate(self):
        """Emit cluster assignments"""
        if not self.rows:
            return

        # Imports must be inline: only this class's source is sent to Unity Catalog
        import numpy as np
        from sklearn.cluster import KMeans

        X = np.asarray(self.features, dtype=float)
        n_clusters = min(self.k, X.shape[0])

        model = KMeans(n_clusters=n_clusters, n_init=10, random_state=42)
        labels = model.fit_predict(X)

        for row_dict, label in zip(self.rows, labels):
            yield str(row_dict[self.id_col]), int(label)


def _quote_identifier(identifier: str) -> str:
    """Quote a Unity Catalog identifier, including embedded backticks."""
    return "`" + identifier.replace("`", "``") + "`"


def register(catalog: str, schema: str, name: str = "k_means"):
    """Register k_means UDTF in Unity Catalog"""
    spark = SparkSession.builder.getOrCreate()
    source = inspect.getsource(SklearnKMeans)
    schema_name = f"{_quote_identifier(catalog)}.{_quote_identifier(schema)}"
    function_name = f"{schema_name}.{_quote_identifier(name)}"
    spark.sql(f"CREATE SCHEMA IF NOT EXISTS {schema_name}")

    # Use SQL CREATE FUNCTION since the Python API for registering UDTFs is still experimental
    spark.sql(f"""
        CREATE OR REPLACE FUNCTION {function_name}(
            input_data TABLE,
            id_column STRING,
            columns ARRAY<STRING>,
            k INT
        )
        RETURNS TABLE (id STRING, cluster_id INT)
        LANGUAGE PYTHON
        HANDLER 'SklearnKMeans'
        AS $$
{source}
        $$
    """)

    return f"{catalog}.{schema}.{name}"


def unregister(catalog: str, schema: str, name: str = "k_means"):
    """Remove the UDTF without deleting its schema or other objects."""
    spark = SparkSession.builder.getOrCreate()
    function_name = ".".join(
        _quote_identifier(part) for part in (catalog, schema, name)
    )
    spark.sql(f"DROP FUNCTION IF EXISTS {function_name}")
    return f"{catalog}.{schema}.{name}"
