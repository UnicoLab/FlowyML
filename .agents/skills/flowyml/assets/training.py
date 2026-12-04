"""Fit a mean-demand baseline and evaluate it on the most recent observations."""

from statistics import fmean
from typing import Any

from flowyml import Dataset, Metrics, Model, Pipeline, context, step

DEFAULT_HOLDOUT = 2


@step(outputs=["observations"])
def load_observations() -> Dataset:
    return Dataset.create(name="daily_demand", data=[2.0, 4.0, 6.0, 8.0, 11.0, 16.0])


def split_holdout(observations: Dataset, holdout: int) -> tuple[Dataset, Dataset]:
    values = observations.data
    if not 0 < holdout < len(values):
        raise ValueError("holdout must leave at least one observation in each split")
    return (
        Dataset.create(name="train_demand", data=values[:-holdout], parent=observations),
        Dataset.create(name="test_demand", data=values[-holdout:], parent=observations),
    )


@step(inputs=["observations"], outputs=["train_data", "test_data"])
def split_observations(observations: Dataset, holdout: int = DEFAULT_HOLDOUT) -> Any:
    """Expose the typed split as two Dataset edges for the 2.1.1 edge validator."""
    return split_holdout(observations, holdout)


@step(inputs=["train_data"], outputs=["model"])
def fit_baseline(train_data: Dataset) -> Model:
    return Model.create(
        name="mean_demand",
        data={"prediction": fmean(train_data.data)},
        framework="baseline",
        parent=train_data,
    )


@step(inputs=["model", "test_data"], outputs=["metrics"])
def evaluate_baseline(model: Model, test_data: Dataset) -> Metrics:
    prediction = model.data["prediction"]
    mae = fmean(abs(actual - prediction) for actual in test_data.data)
    return Metrics.create(name="holdout_error", parent=model, mae=mae, n=len(test_data.data))


def create_pipeline() -> Pipeline:
    pipeline = Pipeline("training", context=context(holdout=DEFAULT_HOLDOUT), enable_cache=False)
    pipeline.add_steps([load_observations, split_observations, fit_baseline, evaluate_baseline])
    return pipeline


if __name__ == "__main__":
    result = create_pipeline().run(auto_start_ui=False)
    if not result.success:
        raise SystemExit(result.summary())
    print(result.outputs["metrics"].get_all_metrics())
