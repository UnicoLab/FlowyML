"""Select a moving-average window using a child pipeline built from upstream data."""

from statistics import fmean

from flowyml import LocalStack, Pipeline, context, dynamic, step


@step(outputs=["series"])
def load_series() -> list[float]:
    return [3.0, 5.0, 7.0, 6.0, 8.0]


@step(inputs=["series"], outputs=["windows"])
def propose_windows(series: list[float], max_window: int = 3) -> list[int]:
    largest = min(max_window, len(series) - 1)
    if largest < 1:
        raise ValueError("supply at least two observations and a positive max_window")
    return list(range(1, largest + 1))


def make_trial(series: list[float], width: int):
    @step(name=f"score_window_{width}", outputs=[f"error_{width}"], register=False)
    def score_window() -> float:
        forecast = fmean(series[-width - 1 : -1])
        return abs(series[-1] - forecast)

    return score_window


@dynamic
def build_trials(series: list[float], windows: list[int]) -> Pipeline:
    trials = [make_trial(series, width) for width in windows]
    return Pipeline.from_steps(
        *trials,
        name="window_trials",
        stack=LocalStack(),
        enable_cache=False,
        enable_experiment_tracking=False,
    )


@step(inputs=["series", "windows"], outputs=["window_errors"], cache=False)
def score_candidates(series: list[float], windows: list[int]) -> dict[int, float]:
    child = build_trials(series, windows).results
    if not child.success:
        raise RuntimeError(child.summary())
    return {width: child.outputs[f"error_{width}"] for width in windows}


@step(inputs=["window_errors"], outputs=["selection"])
def select_window(window_errors: dict[int, float]) -> dict:
    best = min(window_errors, key=lambda width: (window_errors[width], width))
    return {"window": best, "absolute_error": window_errors[best]}


def create_pipeline() -> Pipeline:
    return Pipeline.from_steps(
        load_series,
        propose_windows,
        score_candidates,
        select_window,
        name="sweep",
        context=context(max_window=3),
        enable_cache=False,
    )


if __name__ == "__main__":
    result = create_pipeline().run(auto_start_ui=False)
    if not result.success:
        raise SystemExit(result.summary())
    print(result.outputs["selection"])
