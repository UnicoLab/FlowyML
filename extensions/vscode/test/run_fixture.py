"""Write a changing run into the disposable integration workspace."""

import sys

from flowyml.storage.metadata import SQLiteMetadataStore
from flowyml.utils.config import get_config


def main(status):
    store = SQLiteMetadataStore(str(get_config().metadata_db))
    run_id = "forecast-dev-042"
    failed = status == "failed"
    chain = ["load_orders", "build_features", "train_forecast", "evaluate_forecast"]
    store.save_run(
        run_id,
        {
            "run_id": run_id,
            "project": "forecasting",
            "pipeline_name": "Weekly demand forecast",
            "stack_name": "local",
            "status": status,
            "start_time": "2026-03-10T10:00:00Z",
            "end_time": "2026-03-10T10:01:14Z" if failed else None,
            "duration": 74 if failed else 50,
            "metrics": {"rows_processed": 6248, "missing_targets": 0},
            "dag": {
                "nodes": [{"id": step, "name": step} for step in chain],
                "edges": [{"source": a, "target": b} for a, b in zip(chain, chain[1:])],
            },
            "steps": {
                "load_orders": {"status": "completed", "duration": 8.6, "outputs": ["orders"]},
                "build_features": {
                    "status": "cached",
                    "duration": 0.024,
                    "inputs": ["orders"],
                    "outputs": ["features"],
                },
                "train_forecast": {
                    "status": status,
                    "duration": 62.4 if failed else None,
                    "inputs": ["features"],
                    "outputs": ["forecast"],
                    "resources": {"memory": "2Gi", "cpu": "1"},
                    "error": "ValueError: 14 rows are missing the target column 'units'." if failed else None,
                },
                "evaluate_forecast": {"status": "skipped" if failed else "pending", "inputs": ["forecast"]},
            },
        },
    )
    if not failed:
        store.record_step_heartbeat(
            run_id,
            "train_forecast",
            {"memory_mb": 321.5, "cpu_percent": 37.5},
            "2026-03-10T10:00:00Z",
        )
        store.save_metric(run_id, "validation_loss", 0.32, step=0)
        store.save_metric(run_id, "validation_loss", 0.155, step=1)
        store.save_artifact(
            "features-table",
            {
                "run_id": run_id,
                "step_name": "build_features",
                "name": "features",
                "type": "Dataset",
                "output_name": "features",
                "path": "artifacts/features.parquet",
                "size_bytes": 780032,
                "properties": {
                    "samples": 6248,
                    "columns": ["units", "price"],
                    "column_stats": {
                        "units": {"dtype": "numeric", "count": 6234, "mean": 18.5, "min": 0, "max": 78},
                        "price": {"dtype": "numeric", "count": 6248, "mean": 6.25, "min": 1.5, "max": 42.8},
                    },
                },
            },
        )
        model_run = "forecast-baseline-019"
        store.save_run(
            model_run,
            {
                "run_id": model_run,
                "project": "forecasting",
                "pipeline_name": "Forecast baseline",
                "status": "completed",
                "stack_name": "local",
                "duration": 68.5,
                "steps": {"fit": {"status": "completed", "duration": 68.5, "outputs": ["trained_model"]}},
                "dag": {"nodes": [{"id": "fit", "outputs": ["trained_model"]}], "edges": []},
            },
        )
        store.save_artifact(
            "baseline-model",
            {
                "run_id": model_run,
                "step": "fit",
                "output_name": "trained_model",
                "name": "Demand forecaster",
                "type": "Model",
                "path": "artifacts/baseline.keras",
                "size_bytes": 1416032,
                "properties": {
                    "framework": "keras",
                    "architecture": "Sequential",
                    "parameters": 14529,
                    "num_layers": 4,
                    "input_shape": [None, 24],
                    "output_shape": [None, 1],
                },
                "training_history": {
                    "epochs": [1, 2, 3, 4, 5, 6],
                    "loss": [0.94, 0.64, 0.48, 0.36, 0.28, 0.22],
                    "val_loss": [1.01, 0.78, 0.58, 0.49, 0.43, 0.44],
                },
            },
        )


if __name__ == "__main__":
    main(sys.argv[1])
