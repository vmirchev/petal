"""Configuration, stage dependencies, state recovery and release safety."""
from importlib.util import find_spec
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from pipeline import main
from src.artifacts import inventory, read_json, write_json
from src.config import Config, load_config
from src.data import checked_unknown
from src.release import activate, metric_checks, rollback, verify_bundle
from src.tracking import Tracker
from src.workflow import STAGES, Workflow, select_stages


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.root = self.directory / "run"
        self.config = Config()
        self.config.tracking.enabled = False
        self.config.storage.artifact_root = str(self.directory)
        self.config.storage.release_root = str(self.directory / "registry")

    def test_strict_yaml_and_deployment_thresholds(self):
        path = self.directory / "settings.yaml"
        path.write_text("training:\n  epochs: true\n")
        with self.assertRaisesRegex(ValueError, "training.epochs"):
            load_config(path)
        path.write_text("model:\n  typo: true\n")
        with self.assertRaisesRegex(ValueError, "Unknown settings"):
            load_config(path)
        self.config.deployment.enabled = True
        with self.assertRaisesRegex(ValueError, "explicit quality thresholds"):
            self.config.validate()
        self.config.quality_gates.min_accuracy = 0.9
        self.config.quality_gates.min_macro_f1 = 0.9
        self.config.quality_gates.min_ood_auroc = 0.7
        self.config.quality_gates.max_ood_fpr = 0.6
        self.config.validate()

    def test_dry_runs_are_read_only(self):
        for backend in ("local", "modal", "colab", "vastai"):
            with patch("src.workflow.backend_for") as factory:
                self.assertEqual(main(["--dry-run", "--backend", backend, "--artifact-root", str(self.directory)]), 0)
                factory.assert_not_called()
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_no_publish_ends_at_package(self):
        with patch("pipeline.log") as log:
            self.assertEqual(main(["--no-publish", "--dry-run", "--artifact-root", str(self.directory)]), 0)
            stages = [stage["stage"] for stage in log.call_args.kwargs["stages"]]
            self.assertEqual(stages[-1], "package")
            self.assertNotIn("publish", stages)
            self.assertNotIn("deploy", stages)
        with self.assertRaisesRegex(ValueError, "at or before package"):
            main(["--no-publish", "--stage", "publish", "--dry-run", "--artifact-root", str(self.directory)])

    def test_root_artifact_logs_without_destination_path(self):
        self.config.tracking.enabled = True
        tracker = Tracker(self.config, self.root, {}, lambda: None)
        client = Mock()
        with patch.object(tracker, "open", return_value=(client, "tracking-run")):
            tracker.stage("publish", ["release_published.json"])
        client.log_artifact.assert_called_once_with("tracking-run", str(self.root / "release_published.json"), None)
        client.log_artifacts.assert_called_once_with("tracking-run", str(self.root / "release"), "release")

    def test_dependencies_block_independent_stage(self):
        workflow = Workflow(self.config, self.root)
        with patch.object(workflow, "execute") as execute:
            with self.assertRaisesRegex(ValueError, "requires a verified download"):
                workflow.run(select_stages(self.config, only="calibrate"))
            execute.assert_not_called()

    @unittest.skipUnless(find_spec("PIL"), "Pillow is required to validate image inputs")
    def test_hub_ood_is_pinned_and_used_for_calibration_and_test(self):
        from PIL import Image

        config = self.config
        energy = config.energy
        energy.ood_repository = "example/ornamental-plants-ood"
        revision = "a" * 40
        snapshot = self.directory / "hub-cache"
        for split, species, color in (("unknown_dev", "begonia_maculata", "red"),
                                      ("unknown_test", "ficus_elastica", "green")):
            path = snapshot / split / species / "example.jpg"
            path.parent.mkdir(parents=True)
            Image.new("RGB", (16, 16), color).save(path)

        api = Mock()
        api.dataset_info.return_value = SimpleNamespace(sha=revision)
        download = Mock(side_effect=lambda repo, **_: snapshot if repo == energy.ood_repository else self.directory)
        known = {"classes": ["rose"], "known": {}, "export_class_to_idx": {"rose": 0}}
        workflow = Workflow(config, self.root)
        with patch.dict(sys.modules, {"huggingface_hub": SimpleNamespace(HfApi=lambda: api, snapshot_download=download)}), \
                patch("src.data.validate_known", return_value=({}, known)):
            workflow.run(STAGES[:2])
            api.dataset_info.assert_called_once_with(energy.ood_repository, revision=None)
            self.assertEqual(load_config(workflow.resolved_file).energy.ood_revision, revision)
            self.assertEqual(read_json(self.root / "data/download.json")["ood_revision"], revision)
            for role, child in (("calibration", "unknown_dev"), ("test", "unknown_test")):
                [(path, label)] = checked_unknown(config, self.root, role)
                self.assertEqual((path.relative_to(snapshot).parts[0], label), (child, -1))
            hub_calls = [call for call in download.call_args_list if call.args == (energy.ood_repository,)]
            self.assertTrue(hub_calls)
            for call in hub_calls:
                self.assertEqual(call.kwargs, {"repo_type": "dataset", "revision": revision,
                                               "allow_patterns": ["unknown_dev/*/*", "unknown_test/*/*"]})
            affected = snapshot / "unknown_dev/begonia_maculata/example.jpg"
            Image.new("RGB", (16, 16), "blue").save(affected)
            with self.assertRaisesRegex(ValueError, "Validated OOD calibration split has changed"):
                checked_unknown(config, self.root, "calibration")
            energy.ood_revision = "b" * 40
            with self.assertRaisesRegex(ValueError, "immutable dataset"):
                workflow.run(STAGES[:2])

    def test_resume_after_failure_and_corruption(self):
        workflow = Workflow(self.config, self.root)

        def download(name):
            self.assertEqual(name, "download")
            write_json(self.root / "data/download.json",
                       {"revision": self.config.dataset.revision, "model_revision": self.config.model.revision})

        with patch.object(workflow, "execute", side_effect=[RuntimeError("network"), AssertionError("ran downstream")]) as execute:
            with self.assertRaisesRegex(RuntimeError, "network"):
                workflow.run(STAGES[:2])
            execute.assert_called_once_with("download")
        self.assertEqual(read_json(workflow.state_file)["status"], "failed")
        with patch.object(workflow, "execute", side_effect=download) as execute:
            workflow.run(STAGES[:1])
            workflow.run(STAGES[:1])
            execute.assert_called_once_with("download")
        (self.root / "data/download.json").write_text("corrupted")
        with patch.object(workflow, "execute") as execute:
            with self.assertRaisesRegex(ValueError, "requires a verified download"):
                workflow.run(STAGES[1:2])
            execute.assert_not_called()
        with patch.object(workflow, "execute", side_effect=download) as execute:
            workflow.run(STAGES[:1])
            execute.assert_called_once_with("download")

    def test_failed_gate_cannot_publish_or_deploy(self):
        workflow = Workflow(self.config, self.root)
        seen = []

        def execute(stage):
            seen.append(stage)
            if stage == "gate":
                write_json(self.root / "evaluation/quality_gates.json", {"passed": False})
                raise ValueError("quality gate failed")
            for file in next(item.outputs for item in STAGES if item.name == stage):
                write_json(self.root / file, {})
            if stage == "export":
                write_json(self.root / "export/model_files.json", ["model.onnx"])
                write_json(self.root / "export/model.onnx", "fake model")

        with patch.object(workflow, "execute", side_effect=execute):
            with self.assertRaisesRegex(ValueError, "quality gate failed"):
                workflow.run(STAGES)
        self.assertEqual(seen[-1], "gate")
        self.assertFalse((Path(self.config.storage.release_root) / "deployment.json").exists())
        self.assertFalse(read_json(self.root / "evaluation/quality_gates.json")["passed"])

    def test_quality_gate_metric_boundaries(self):
        self.config.quality_gates.min_accuracy = 0.85
        self.config.quality_gates.max_ood_fpr = 0.25
        metrics = {"accuracy": 0.85, "macro_f1": 0.80, "ood_auroc": 0.77, "ood_fpr95": 0.25}
        self.assertTrue(all(result["passed"] for result in metric_checks(self.config, metrics).values()))
        current = {**metrics, "ood_fpr95": 0.2}
        self.assertFalse(metric_checks(self.config, metrics, current)["ood_fpr95"]["passed"])
        self.assertFalse(metric_checks(self.config, {**metrics, "accuracy": float("nan")})["accuracy"]["passed"])

    def bundle(self, name):
        root = Path(self.config.storage.release_root) / "releases" / name
        metadata = {"source_run_name": name}
        for filename in ["model.onnx", "model.onnx.data", "labels.json", "preprocessing.json", "energy_config.json"]:
            write_json(root / filename, filename)
        write_json(root / "metadata.json", metadata)
        write_json(root / "manifest.json", {"run_id": name, "schema_version": 1,
                                             "provenance": metadata, "files": inventory(root)})
        return root

    def test_release_integrity_includes_external_onnx_data(self):
        root = self.bundle("v1")
        self.assertEqual(verify_bundle(root)["run_id"], "v1")
        (root / "model.onnx.data").write_text("tampered")
        with self.assertRaisesRegex(ValueError, "checksum"):
            verify_bundle(root)

    def test_rollback_verifies_before_swapping_active_release(self):
        first = self.bundle("v1")
        self.bundle("v2")
        pointer = Path(self.config.storage.release_root) / "deployment.json"
        write_json(pointer, {"current": "v2", "previous": "v1"})
        with patch("src.release.production_check") as production:
            self.assertEqual(rollback(self.config), "v1")
            production.assert_called_once_with(first)
        self.assertEqual(read_json(pointer), {"current": "v1", "previous": "v2"})

    def test_failed_live_rollout_restores_prior_selection_and_service(self):
        registry = self.directory / "registry"
        pointer = registry / "deployment.json"
        previous = {"current": "v1", "previous": None}
        write_json(pointer, previous)
        compose = self.directory / "compose.yaml"
        compose.touch()
        self.config.deployment.compose_file = str(compose)
        with patch("src.release.MODELS_ROOT", self.directory), patch("src.release.shutil.which", return_value="docker"), \
                patch("src.release.compose_rollout", side_effect=[TimeoutError("new run never loaded"), None]) as rollout:
            with self.assertRaisesRegex(TimeoutError, "never loaded"):
                activate(self.config, pointer, previous, {"current": "v2", "previous": "v1"})
        self.assertEqual(read_json(pointer), previous)
        self.assertEqual([call.args[1:] for call in rollout.call_args_list], [("registry", "v2"), ("registry", "v1")])
