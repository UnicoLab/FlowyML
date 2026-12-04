"""Pandas materializer for DataFrame serialization."""

import json
from pathlib import Path
from typing import Any

from flowyml.storage.materializers.base import BaseMaterializer, register_materializer

try:
    import pandas as pd

    PANDAS_AVAILABLE = True
except ImportError:
    PANDAS_AVAILABLE = False


if PANDAS_AVAILABLE:

    class PandasMaterializer(BaseMaterializer):
        """Materializer for Pandas DataFrames and Series."""

        def save(self, obj: Any, path: Path) -> None:
            """Save Pandas object to path.

            Args:
                obj: Pandas DataFrame or Series
                path: Directory path where object should be saved
            """
            path.mkdir(parents=True, exist_ok=True)

            if isinstance(obj, pd.DataFrame):
                # Pickle preserves extension dtypes and indexes when a Parquet
                # engine is unavailable or cannot represent the frame.
                try:
                    data_path = path / "data.parquet"
                    obj.to_parquet(data_path, index=True)
                    format_used = "parquet"
                except Exception:
                    data_path.unlink(missing_ok=True)
                    obj.to_pickle(path / "data.pkl")
                    format_used = "pickle"

                # Save metadata
                metadata = {
                    "type": "pandas_dataframe",
                    "format": format_used,
                    "shape": list(obj.shape),
                    "columns": obj.columns.tolist(),
                    "dtypes": {str(col): str(dtype) for col, dtype in obj.dtypes.items()},
                    "index_name": obj.index.name,
                }

                with open(path / "metadata.json", "w") as f:
                    json.dump(metadata, f, indent=2, default=str)

            elif isinstance(obj, pd.Series):
                # Save Series
                try:
                    data_path = path / "data.parquet"
                    obj.to_frame().to_parquet(data_path, index=True)
                    format_used = "parquet"
                except Exception:
                    data_path.unlink(missing_ok=True)
                    obj.to_pickle(path / "data.pkl")
                    format_used = "pickle"

                metadata = {
                    "type": "pandas_series",
                    "format": format_used,
                    "shape": len(obj),
                    "name": obj.name,
                    "dtype": str(obj.dtype),
                    "index_name": obj.index.name,
                }

                with open(path / "metadata.json", "w") as f:
                    json.dump(metadata, f, indent=2, default=str)

        def load(self, path: Path) -> Any:
            """Load Pandas object from path.

            Args:
                path: Directory path from which to load object

            Returns:
                Loaded Pandas DataFrame or Series
            """
            # Load metadata
            metadata_path = path / "metadata.json"
            if metadata_path.exists():
                with open(metadata_path) as f:
                    metadata = json.load(f)
            else:
                metadata = {}

            obj_type = metadata.get("type", "pandas_dataframe")
            format_used = metadata.get("format", "parquet")
            if format_used == "pickle":
                return pd.read_pickle(path / "data.pkl")

            if obj_type == "pandas_dataframe":
                if format_used == "parquet":
                    data_path = path / "data.parquet"
                    return pd.read_parquet(data_path)
                else:
                    data_path = path / "data.csv"
                    return pd.read_csv(data_path, index_col=0)

            elif obj_type == "pandas_series":
                if format_used == "parquet":
                    data_path = path / "data.parquet"
                    df = pd.read_parquet(data_path)
                    series = df.iloc[:, 0]
                else:
                    data_path = path / "data.csv"
                    series = pd.read_csv(data_path, index_col=0)
                    if isinstance(series, pd.DataFrame):
                        series = series.iloc[:, 0]
                # to_frame() and CSV both assign a column header to an unnamed Series.
                name = metadata.get("name", series.name)
                series.name = tuple(name) if isinstance(name, list) else name
                return series

            else:
                raise ValueError(f"Unknown Pandas object type: {obj_type}")

        @classmethod
        def supported_types(cls) -> list[type]:
            """Return Pandas types supported by this materializer."""
            return [pd.DataFrame, pd.Series]

    # Auto-register
    register_materializer(PandasMaterializer)

else:
    # Placeholder when Pandas not available
    class PandasMaterializer(BaseMaterializer):
        """Placeholder materializer when Pandas is not installed."""

        def save(self, obj: Any, path: Path) -> None:
            raise ImportError("Pandas is not installed. Install with: pip install pandas")

        def load(self, path: Path) -> Any:
            raise ImportError("Pandas is not installed. Install with: pip install pandas")

        @classmethod
        def supported_types(cls) -> list[type]:
            return []
