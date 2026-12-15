"""Energy, numerical parity, and a tiny real CPU training-to-release run."""
from contextlib import ExitStack
from copy import deepcopy
from importlib.util import find_spec
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


@unittest.skipUnless(find_spec("numpy"), "Install the ml extra for numerical tests")
class MlNumericsTest(unittest.TestCase):
    def test_energy_is_stable_and_orders_ood_above_id(self):
        import numpy as np
        from app.energy import energy
        from src.evaluation import select_threshold

        scores = energy([[10000, 9999], [-10000, -10001]], 2.0)
        np.testing.assert_allclose(scores, [-10000, 10000] - 2 * np.log(1 + np.exp(-0.5)))
        self.assertLess(scores[0], scores[1])
        known = np.arange(20)
        unknown = np.array([18.5, 200])
        self.assertEqual(select_threshold(known, unknown, "target_id_tpr", 0.95), 18)
        self.assertEqual(select_threshold(known, unknown, "balanced_accuracy", 0.95), 18)
        with self.assertRaises(ValueError):
            energy([[1, 2]], 0)

    def test_parity_requires_agreement_and_matching_preprocessing(self):
        import numpy as np
        from src.evaluation import parity_report

        logits = np.array([[0.001, 0.0], [1.0, 3.0]])
        self.assertTrue(parity_report(logits, logits + 1e-6, 0.002, 0.001, 0)["passed"])
        self.assertFalse(parity_report(logits, logits + 1e-6, 0.002, 0.001, 0.01)["passed"])
        swapped = logits.copy()
        swapped[0] = logits[0, ::-1]
        result = parity_report(logits, swapped, 0.002, 0.001, 0)
        self.assertTrue(result["logits_allclose"])
        self.assertFalse(result["passed"])

    @unittest.skipUnless(find_spec("sklearn"), "Install scikit-learn for ROC evaluation")
    def test_fpr95_uses_ood_positive_class(self):
        import numpy as np
        from src.evaluation import ood_metrics

        result = ood_metrics(np.array([1.0, 3.0]), np.array([2.0, 4.0]), 3)
        self.assertEqual(result["ood_positive_class"], "OOD")
        self.assertEqual(result["ood_auroc"], 0.75)
        self.assertEqual(result["ood_fpr95"], 0.5)
        self.assertEqual(result["known_acceptance_rate"], 1)
        self.assertEqual(result["unknown_rejection_rate"], 0.5)


FULL_ML = all(find_spec(name) for name in ("torch", "torchvision", "transformers", "onnx",
                                          "onnxruntime", "onnxscript", "sklearn", "matplotlib"))


@unittest.skipUnless(all(find_spec(name) for name in ("torch", "torchvision", "transformers")),
                     "Install the ml extra for the Pl@ntNet loader test")
class PlantNetBackboneTest(unittest.TestCase):
    def test_build_uses_checkpoint_encoder_and_matches_api_preprocessing(self):
        import numpy as np
        import torch
        from PIL import Image
        from transformers import DINOv3ViTConfig, DINOv3ViTModel

        from app.preprocessing import preprocess_image
        from src.config import load_config
        from src.training.model import build_model, preprocessing, transform

        config = load_config(Path(__file__).resolve().parents[1] / "configs/pipeline.plantnet.yaml")
        encoder_config = DINOv3ViTConfig(hidden_size=16, intermediate_size=32, num_hidden_layers=1,
                                         num_attention_heads=2, num_register_tokens=4)
        encoder_weights = DINOv3ViTModel(encoder_config).state_dict()
        published_weights = {f"model.{name}" if name.startswith("layer.") else name: value
                             for name, value in encoder_weights.items()}
        with tempfile.TemporaryDirectory() as folder:
            checkpoint_path = Path(folder) / "model.pth"
            torch.save({"encoder": published_weights, "classifier": {"weight": torch.zeros(1000, 16)}},
                       checkpoint_path)
            with patch("huggingface_hub.hf_hub_download", return_value=checkpoint_path) as download:
                with patch("transformers.DINOv3ViTConfig", return_value=encoder_config):
                    model = build_model(config).eval()
            download.assert_called_once_with(config.model.pretrained_id, filename="model.pth",
                                             revision=config.model.revision)
        for name, value in model.encoder.state_dict().items():
            torch.testing.assert_close(value, encoder_weights[name])
        self.assertTrue(all(not param.requires_grad for param in model.encoder.parameters()))
        image = Image.fromarray(np.random.default_rng(42).integers(0, 256, (91, 137, 3), dtype=np.uint8))
        recipe = preprocessing(config)
        pixels = transform(recipe)(image).unsqueeze(0)
        np.testing.assert_allclose(pixels.numpy(), preprocess_image(image, recipe), atol=1e-6, rtol=0)
        with torch.inference_mode():
            self.assertEqual(model(pixels).shape, (1, 23))


@unittest.skipUnless(FULL_ML, "Install the ml extra for the real CPU smoke test")
class CpuPipelineSmokeTest(unittest.TestCase):
    def test_tiny_siglip_cpu_pipeline(self):
        self._run_tiny_cpu_pipeline("siglip2")

    def test_tiny_dinov3_cpu_pipeline(self):
        self._run_tiny_cpu_pipeline("dinov3")

    @unittest.skipUnless(find_spec("timm"), "Install timm for the TinyNeXt smoke test")
    def test_tinynext_cpu_pipeline(self):
        self._run_tiny_cpu_pipeline("tinynext")

    def _run_tiny_cpu_pipeline(self, architecture):
        import torch
        from PIL import Image
        from transformers import (DINOv3ViTConfig, DINOv3ViTImageProcessorFast, DINOv3ViTModel,
                                  SiglipConfig, SiglipImageProcessor, SiglipModel)

        from app.settings import model_dir
        from src.artifacts import read_json, write_json
        from src.backends.base import ExecutionResult
        from src.config import Config
        from src.release import verify_bundle
        from src.training.train import train
        from src.workflow import Workflow, select_stages

        with tempfile.TemporaryDirectory() as folder, ExitStack() as patches:
            base = Path(folder)
            snapshot = base / "snapshot"
            snapshot.mkdir()
            dataset = [("0000_rose", "rose"), ("0001_tulip", "tulip")]
            (snapshot / "labels.csv").write_text("folder_name,export_label,label_index\n"
                                                  "0000_rose,rose,0\n0001_tulip,tulip,1\n")
            write_json(snapshot / "class_to_idx.json", {"rose": 0, "tulip": 1})
            for index, split in enumerate(("train", "val", "test")):
                for offset, (key, _) in enumerate(dataset):
                    path = snapshot / split / key / "sample.jpg"
                    path.parent.mkdir(parents=True)
                    Image.new("RGB", (240 + offset, 231), (15 + index * 30 + offset * 9, 70, 120)).save(path)
            for index, species in enumerate(("fiddle_leaf_fig", "begonia")):
                path = base / f"ood{index}" / species / "sample.jpg"
                path.parent.mkdir(parents=True)
                Image.new("RGB", (243, 241), (140, 27 + index * 80, 46)).save(path)
            torch.manual_seed(42)
            model = base / "pretrained"
            options = {"hidden_size": 16, "intermediate_size": 32, "num_hidden_layers": 1, "num_attention_heads": 2}
            if architecture == "dinov3":
                DINOv3ViTModel(DINOv3ViTConfig(**options, patch_size=16, num_register_tokens=4)).save_pretrained(model)
                DINOv3ViTImageProcessorFast().save_pretrained(model)
            elif architecture == "tinynext":
                import timm

                encoder = timm.create_model("tinynext_m.in1k", num_classes=0, exportable=True)
                create_model = patches.enter_context(patch("timm.create_model", side_effect=lambda *a, **k: deepcopy(encoder)))
            else:
                SiglipModel(SiglipConfig(text_config={**options, "vocab_size": 32},
                                         vision_config={**options, "patch_size": 32, "image_size": 224})).save_pretrained(model)
                SiglipImageProcessor().save_pretrained(model)

            config = Config()
            config.model.architecture = architecture
            config.model.pretrained_id = "timm/tinynext_m.in1k" if architecture == "tinynext" else str(model)
            config.model.num_classes = 2
            config.dataset.expected_counts = [2, 2, 2]
            config.training.epochs = 1
            config.training.num_workers = 0
            config.training.batch_size = 2
            config.tracking.enabled = False
            config.energy.calibration_dir = str(base / "ood0")
            config.energy.test_dir = str(base / "ood1")
            config.storage.release_root = str(base / "registry")
            config.quality_gates.min_accuracy = 0
            config.quality_gates.min_macro_f1 = 0
            config.quality_gates.min_ood_auroc = 0
            config.quality_gates.max_ood_fpr = 1
            config.deployment.enabled = True
            config.validate()

            for name in ("src.workflow.acquire", "src.evaluation.acquire", "src.training.train.acquire"):
                patches.enter_context(patch(name, return_value=snapshot))
            root = base / "smoke"
            # Run the production worker body in-process to share the offline Hub fixture.
            def execute_worker(_backend, job):
                train(config, job.root, "cpu")
                return ExecutionResult("local", 0)
            patches.enter_context(patch("src.backends.local.LocalBackend.execute", new=execute_worker))
            Workflow(config, root).run(select_stages(config))
            self.assertTrue(read_json(root / "export/parity.json")["passed"])
            self.assertTrue(read_json(root / "evaluation/quality_gates.json")["passed"])
            if architecture == "tinynext":
                create_model.assert_called_with(f"hf-hub:{config.model.pretrained_id}@{config.model.revision}",
                                               pretrained=True, num_classes=0, exportable=True)
                preprocess = read_json(root / "export/preprocessing.json")
                self.assertEqual(preprocess["evaluation_resize"], {"size": 256, "interpolation": "bicubic"})
                self.assertEqual(preprocess["std"], [1 / 255] * 3)
            manifest = verify_bundle(root / "release")
            self.assertEqual(manifest["run_id"], "smoke")
            self.assertEqual(manifest["provenance"]["model_architecture"], architecture)
            with patch.dict("os.environ", {"MODEL_DIR": config.storage.release_root}):
                self.assertEqual(model_dir().name, "smoke")
