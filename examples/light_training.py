"""Run with python examples/light_training.py or follow with flowyml run examples/light_training.py:job --tui."""

from statistics import mean

from flowyml.light import Dataset, Metrics, Model, Pipeline, step

training = Dataset("data/training", list, "Observed delivery times in minutes")
validation = Dataset("data/validation", list, "Held-out delivery times")
baseline = Model("models/mean", float, "Predict the average delivery time")
scores = Metrics("evaluation/scores", dict, "Errors on the validation set, in minutes")


@step(outputs=[training, validation])
def load_times():
    return [12, 14, 17, 15, 12], [13, 16, 15, 12]


@step(inputs=training, outputs=baseline, cache=True, tags={"method": "mean"})
def fit_baseline(samples):
    return float(mean(samples))


@step(inputs={"samples": validation, "prediction": baseline}, outputs=scores, cache=True)
def evaluate(samples, prediction):
    errors = [abs(actual - prediction) for actual in samples]
    return {"mae": round(mean(errors), 2), "max_error": max(errors), "samples": len(samples)}


job = Pipeline.from_steps(load_times, fit_baseline, evaluate, name="delivery-time-baseline")

if __name__ == "__main__":
    result = job.run()
    print(result[scores])
    print(result.summary())
