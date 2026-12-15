"""One MLflow run per pipeline ID, with optional DagsHub authentication."""
import math
import os
from pathlib import Path

from .artifacts import read_json
from .training.train import log


class Tracker:
    def __init__(self, config, root, state, save_state):
        self.config = config
        self.root = root
        self.state = state
        self.save_state = save_state

    def open(self):
        import mlflow

        tracking = self.config.tracking
        uri = os.environ.get("MLFLOW_TRACKING_URI")
        token = os.environ.get("DAGSHUB_TOKEN")
        if token and not uri:
            uri = f"https://dagshub.com/{tracking.dagshub_repository}.mlflow"
        if token and uri and uri.startswith("https://dagshub.com/"):
            os.environ.setdefault("MLFLOW_TRACKING_USERNAME", tracking.dagshub_repository.split("/")[0])
            os.environ.setdefault("MLFLOW_TRACKING_PASSWORD", token)
        if not uri:
            data = self.root.parent / ".mlflow"
            data.mkdir(exist_ok=True)
            uri = f"sqlite:///{data / 'tracking.db'}"
        mlflow.set_tracking_uri(uri)
        client = mlflow.MlflowClient()
        if "mlflow_id" not in self.state:
            experiment = mlflow.set_experiment(tracking.experiment_name)
            matches = client.search_runs([experiment.experiment_id],
                                         f"tags.pipeline_run_id = '{self.root.name}'", max_results=1)
            model_name = self.config.model.pretrained_id.rsplit("/", 1)[-1]
            training = self.config.training
            display_name = (f"{model_name}_{self.config.dataset.version}_{self.config.execution.backend}_"
                            f"{training.epochs}ep_bs{training.batch_size}_s{self.config.project.seed}_"
                            f"{self.root.name}")
            run = matches[0] if matches else client.create_run(
                experiment.experiment_id, tags={"pipeline_run_id": self.root.name}, run_name=display_name)
            self.state["mlflow_id"] = run.info.run_id
            self.save_state()
        return client, self.state["mlflow_id"]

    def stage(self, stage, outputs):
        if not self.config.tracking.enabled:
            return
        client, run_id = self.open()
        ml = self.config
        client.set_tag(run_id, "pipeline_stage", stage)
        if stage == "download":
            if ml.energy.ood_repository:
                client.log_param(run_id, "ood.repository", ml.energy.ood_repository)
                client.log_param(run_id, "ood.revision", ml.energy.ood_revision)
            for key, value in {
                "dataset.repository": ml.dataset.repository, "dataset.revision": ml.dataset.revision,
                "model.id": ml.model.pretrained_id, "model.revision": ml.model.revision, "seed": ml.project.seed,
                "git_commit": self.state["git_commit"] or "unavailable", "source_sha256": self.state["source_sha256"],
                **{f"training.{key}": value for key, value in vars(ml.training).items()},
            }.items():
                client.log_param(run_id, key, value)
        if stage in {"download", "train"}:
            client.log_artifact(run_id, str(self.root / "config.resolved.yaml"))
        if stage == "train":
            result = read_json(self.root / "training/metrics.json")
            for tag in ("backend", "device", "hardware", "python"):
                client.set_tag(run_id, tag, result[tag])
            for name, version in result["versions"].items():
                client.set_tag(run_id, f"library.{name}", version)
            for row in result["history"]:
                self.metrics(client, run_id, "training", row, step=row["epoch"])
            self.metrics(client, run_id, "training", result)
            execution = self.state["stages"]["train"].get("execution", {})
            self.metrics(client, run_id, "execution", execution)
        if stage in {"evaluate_pytorch", "parity", "calibrate", "evaluate", "gate"}:
            for path in outputs:
                if path.endswith(".json"):
                    values = read_json(self.root / path)
                    self.metrics(client, run_id, stage, values)
                    if stage == "parity":
                        client.set_tag(run_id, "library.onnxruntime", values["onnxruntime_version"])
        if ml.tracking.log_artifacts and stage not in {"initialize", "export", "package"}:
            for relative in outputs:
                path = Path(relative)
                if path.suffix in {".json", ".png", ".npz"} and relative != "data/validated.json":
                    artifact_path = None if path.parent == Path(".") else path.parent.as_posix()
                    client.log_artifact(run_id, str(self.root / path), artifact_path)
            if stage == "publish":
                client.log_artifacts(run_id, str(self.root / "release"), "release")

    @staticmethod
    def metrics(client, run_id, prefix, values, step=0):
        for key, value in values.items():
            if type(value) in {int, float, bool} and math.isfinite(value):
                client.log_metric(run_id, f"{prefix}.{key}", float(value), step=step)

    def finish(self, status):
        if self.config.tracking.enabled and self.state.get("mlflow_id"):
            try:
                client, run_id = self.open()
                client.set_terminated(run_id, status)
            except Exception as error:
                log("tracking_status_failed", error=type(error).__name__)
