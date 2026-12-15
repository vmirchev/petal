"""Provider calls are mocked. These tests never acquire cloud resources."""
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from src.artifacts import PresignedObjectStore, digest, read_json, write_json
from src.backends.base import AuthorizationRequired, ExecutionResult, Job
from src.backends.colab import ColabBackend
from src.backends.local import LocalBackend
from src.backends.modal import ModalBackend, run_worker as run_modal_worker
from src.backends.vastai import VastBackend, select_offer
from src.config import Config, config_yaml
from src.training.train import CHECKPOINT, TRAIN_INPUTS, TRAIN_OUTPUTS, main as worker_main
from src.workflow import Workflow


class BackendsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.job = Job("pipeline-run", "attempt", self.root, 120)
        self.config = Config()

    def test_local_worker_contract(self):
        backend = LocalBackend(self.config)
        backend.prepare(self.job)
        with patch("src.backends.local.command") as cmd:
            result = backend.execute(self.job)
        self.assertEqual(result.backend, "local")
        self.assertIn("src.training.train", cmd.call_args.args[0])
        self.assertNotIn("--remote", cmd.call_args.args[0])

    def test_colab_provisions_named_runtime_and_releases_only_that_runtime(self):
        backend = ColabBackend(self.config)
        with patch.object(backend, "cli") as cli, patch("src.backends.colab.command") as cmd:
            backend.prepare(self.job)
            cli.assert_called_once()
            args = cli.call_args.args
            self.assertEqual(args, ("new", "-s", backend.name, "--gpu", "T4"))
            backend.cleanup(self.job.resource_file)
            self.assertEqual(cmd.call_args.args[0][-3:], ["stop", "-s", backend.name])
        self.assertEqual(read_json(self.job.resource_file)["status"], "released")

    def test_preflight_colab_rejects_empty_compute_balance(self):
        backend = ColabBackend(self.config)
        with patch.object(backend, "cli", return_value="Current balance: 0.00 compute units"), \
                patch("src.backends.colab.require_tools"), patch("src.backends.colab.worker_secrets"):
            with self.assertRaisesRegex(RuntimeError, "compute units"):
                backend.validate()

    def test_vast_offer_selection_and_paid_authorization(self):
        config = self.config.backends.vastai
        offer = {"id": 13, "gpu_name": "RTX 4090", "gpu_ram": 24564, "num_gpus": 1,
                 "dph_total": 0.34, "disk_space": 70, "reliability": 0.99}
        offers = [offer, {**offer, "id": 4}, {**offer, "id": 9, "disk_space": 39},
                  {**offer, "id": 10, "dph_total": 0.99}]
        self.assertEqual(select_offer(offers, config)["id"], 4)
        with patch.object(VastBackend, "cli", return_value=json.dumps(offers)) as cli:
            with self.assertRaises(AuthorizationRequired):
                VastBackend(self.config).prepare(self.job)
            cli.assert_called_once()
            self.assertEqual(cli.call_args.args[:2], ("search", "offers"))
        self.assertFalse(self.job.resource_file.exists())

    def test_vast_cleanup_reconciles_interrupted_create_by_label(self):
        write_json(self.job.resource_file, {"backend": "vastai", "label": "petal-owned",
                                            "status": "allocating", "id": None})
        with patch.object(VastBackend, "cli", side_effect=[
            '[{"id":21,"label":"external"},{"id":22,"label":"petal-owned"}]', 'destroying instance 22.',
            '[{"id":22,"label":"petal-owned"}]',
            '[{"id":21,"label":"external"}]',
        ]) as cli, patch("src.backends.vastai.time.sleep") as sleep:
            VastBackend(self.config).cleanup(self.job.resource_file)
        self.assertEqual(cli.call_args_list[1].args, ("destroy", "instance", "22", "--yes"))
        self.assertFalse(cli.call_args_list[1].kwargs["raw"])
        sleep.assert_called_once()
        self.assertEqual(read_json(self.job.resource_file)["status"], "released")

    def test_vast_cleanup_preserves_record_when_destruction_is_rejected(self):
        record = {"backend": "vastai", "label": "petal-owned", "status": "active", "id": "22"}
        write_json(self.job.resource_file, record)
        with patch.object(VastBackend, "cli", side_effect=['[{"id":22,"label":"petal-owned"}]', 'Aborted.']):
            with self.assertRaisesRegex(RuntimeError, "instance 22: Aborted"):
                VastBackend(self.config).cleanup(self.job.resource_file)
        self.assertEqual(read_json(self.job.resource_file), record)

    def test_vast_provisions_transfers_and_runs_shared_worker(self):
        (self.root / "config.resolved.yaml").write_text("{}")
        self.config.storage.uri = "s3://bucket/prefix"
        offer = {"id": 13, "gpu_name": "RTX 4090", "gpu_ram": 24564, "num_gpus": 1,
                 "dph_total": 0.34, "disk_space": 70, "reliability": 0.99}
        backend = VastBackend(self.config, allow_paid=True)
        sent = {}

        def capture(args, *, input_file=None, **_kwargs):
            if args[-1].endswith("/storage-access.json"):
                sent.update(json.load(input_file))

        credentials = {"AWS_ACCESS_KEY_ID": "test-key", "AWS_SECRET_ACCESS_KEY": "test-secret",
                       "AWS_DEFAULT_REGION": "auto", "AWS_ENDPOINT_URL_S3": "https://example.r2.cloudflarestorage.com",
                       "HF_TOKEN": "test-hf-token", "VAST_API_KEY": "test-vast-token"}
        with patch.object(backend, "cli", side_effect=[json.dumps([offer]),
                          '{"success": true, "new_contract": 21}', 'ssh://root@127.0.0.1:2222']), \
                patch("src.backends.vastai.command", side_effect=capture) as cmd, patch.dict(os.environ, credentials, clear=True):
            backend.prepare(self.job)
            result = backend.execute(self.job)
        self.assertEqual(result.resource_id, "21")
        self.assertIn("src.training.train", cmd.call_args.args[0][-1])
        self.assertIn("--presigned-store-file storage-access.json", cmd.call_args.args[0][-1])
        self.assertEqual(set(sent), {"downloads", "uploads", "hf_token"})
        self.assertEqual(sent["hf_token"], "test-hf-token")
        self.assertNotIn("test-secret", json.dumps(sent))
        self.assertNotIn("test-vast-token", json.dumps(sent))
        self.assertEqual(set(sent["downloads"]), {CHECKPOINT,
                         *(f"attempts/attempt/inputs/{p}" for p in (*TRAIN_INPUTS, "manifest.json"))})
        self.assertEqual(set(sent["uploads"]), {CHECKPOINT, "attempts/attempt/complete.json",
                                                *(f"attempts/attempt/outputs/{p}" for p in TRAIN_OUTPUTS)})
        for urls in (sent["downloads"], sent["uploads"]):
            for key, url in urls.items():
                address = urlsplit(url)
                self.assertTrue(address.path.endswith(f"/prefix/runs/pipeline-run/{key}"))
                query = parse_qs(address.query)
                self.assertEqual(query["X-Amz-Algorithm"], ["AWS4-HMAC-SHA256"])
                self.assertLessEqual(int(query["X-Amz-Expires"][0]), self.job.timeout_seconds)
        self.assertEqual(read_json(self.job.resource_file)["status"], "active")

    def test_vast_worker_recovers_checkpoint_and_commits_outputs_with_signed_requests(self):
        self.check_signed_worker("vastai", "test-hf-token")

    def test_modal_worker_keeps_dashboard_token_and_uses_signed_requests(self):
        self.check_signed_worker("modal", "dashboard-token")

    def check_signed_worker(self, backend, expected_token):
        self.config.execution.backend = backend
        self.config.storage.uri = "s3://bucket/prefix"
        config_path = self.root / "worker.yaml"
        config_path.write_text(config_yaml(self.config))
        worker_root = self.root / "worker"
        inputs = {path: path.encode() for path in TRAIN_INPUTS}
        for path, content in inputs.items():
            full_path = self.root / path
            full_path.parent.mkdir(parents=True, exist_ok=True)
            full_path.write_bytes(content)
        prefix = "attempts/attempt"
        manifest = json.dumps({path: digest(self.root / path) for path in TRAIN_INPUTS}).encode()
        downloads = {f"{prefix}/inputs/{path}": data for path, data in (*inputs.items(), ("manifest.json", manifest))}
        downloads[CHECKPOINT] = b"previous epoch"
        uploads = [CHECKPOINT, *(f"{prefix}/outputs/{path}" for path in TRAIN_OUTPUTS), f"{prefix}/complete.json"]
        access = self.root / "storage-access.json"
        url = "https://example.r2.cloudflarestorage.com"
        write_json(access, {"downloads": {key: f"{url}/{key}?signed=get" for key in downloads},
                            "uploads": {key: f"{url}/{key}?signed=put" for key in uploads},
                            "hf_token": "test-hf-token"})
        uploaded = {}

        def request(method, target, *, body, headers):
            path, query = target[1:].split("?", 1)
            if method == "PUT":
                self.assertEqual(query, "signed=put")
                uploaded[path] = body.read()
                self.assertEqual(int(headers["Content-Length"]), len(uploaded[path]))
                data = b""
            else:
                self.assertEqual(query, "signed=get")
                data = downloads[path]
            response = MagicMock(status=200)
            response.__enter__.return_value = response
            response.read = BytesIO(data).read
            response.getheader.return_value = str(len(data))
            connection.getresponse.return_value = response

        def train(_config, root, _device, *, store):
            self.assertFalse(access.exists())
            self.assertEqual(os.environ.get("HF_TOKEN"), expected_token)
            self.assertEqual((root / CHECKPOINT).read_bytes(), b"previous epoch")
            (root / CHECKPOINT).write_bytes(b"new epoch")
            store.put(root / CHECKPOINT, CHECKPOINT)
            for path in TRAIN_OUTPUTS:
                (root / path).write_bytes(path.encode())

        args = ["worker", "--config", str(config_path), "--run-id", "pipeline-run", "--root", str(worker_root),
                "--remote", "--attempt", "attempt", "--presigned-store-file", str(access)]
        with patch.dict(os.environ, {"HF_TOKEN": "dashboard-token"}, clear=True), \
                patch.object(sys, "argv", args), patch("src.training.train.train", side_effect=train), \
                patch("src.artifacts.HTTPSConnection") as connect, patch("src.training.train.ObjectStore") as client:
            connection = connect.return_value
            connection.request.side_effect = request
            worker_main()
            client.assert_not_called()
        self.assertEqual(list(uploaded), uploads)
        self.assertEqual(uploaded[CHECKPOINT], b"new epoch")
        self.assertEqual(json.loads(uploaded[uploads[-1]]), {path: digest(worker_root / path) for path in TRAIN_OUTPUTS})

    def test_vast_and_modal_workers_require_signed_storage(self):
        self.config.storage.uri = "s3://bucket/prefix"
        config_path = self.root / "worker.yaml"
        args = ["worker", "--config", str(config_path), "--run-id", "pipeline-run", "--remote"]
        for backend, name in (("vastai", "Vast.ai"), ("modal", "Modal")):
            with self.subTest(backend=backend):
                self.config.execution.backend = backend
                config_path.write_text(config_yaml(self.config))
                with patch.object(sys, "argv", args), patch("sys.stderr", new_callable=StringIO) as stderr, \
                        patch("src.training.train.ObjectStore") as client:
                    with self.assertRaises(SystemExit) as error:
                        worker_main()
                    self.assertEqual(error.exception.code, 2)
                    self.assertIn(f"{name} workers require --presigned-store-file", stderr.getvalue())
                    client.assert_not_called()

    def test_signed_store_allows_missing_checkpoint_and_redacts_failed_url(self):
        key = CHECKPOINT
        store = PresignedObjectStore({key: "https://r2.example/checkpoint.pt?private-signature"}, {})
        destination = self.root / key
        with patch("src.artifacts.HTTPSConnection") as connect:
            response = connect.return_value.getresponse.return_value.__enter__.return_value
            response.status = 404
            self.assertFalse(store.get(destination, key, optional=True))
            self.assertFalse(destination.exists())
            connect.return_value.request.side_effect = OSError("private-signature")
            with self.assertRaises(RuntimeError) as error:
                store.get(destination, key)
            self.assertNotIn("private-signature", str(error.exception))
            self.assertTrue(error.exception.__suppress_context__)

    def test_colab_transfers_source_and_streams_shared_worker(self):
        (self.root / "config.resolved.yaml").write_text("{}")
        backend = ColabBackend(self.config)
        bootstrap = []

        def capture(*args, **_kwargs):
            if args[0] == "exec":
                bootstrap.append(Path(args[-1]).read_text())

        with patch.object(backend, "cli", side_effect=capture) as cli, \
                patch("src.backends.colab.worker_secrets", return_value={}):
            backend.prepare(self.job)
            result = backend.execute(self.job)
        self.assertEqual(result.resource_id, backend.name)
        self.assertEqual([call.args[0] for call in cli.call_args_list], ["new", "upload", "upload", "exec"])
        self.assertIn("src.training.train", bootstrap[0])

    def test_modal_worker_completes_through_sdk(self):
        (self.root / "config.resolved.yaml").write_text("{}")
        self.config.storage.uri = "s3://bucket/prefix"
        modal = MagicMock()
        call = modal.App.return_value.function.return_value.return_value.spawn.return_value
        call.object_id = "fc-test"
        backend = ModalBackend(self.config)
        self.config.backends.modal.secret_name = "huggingface-secret"
        credentials = {"AWS_ACCESS_KEY_ID": "local-key", "AWS_SECRET_ACCESS_KEY": "local-secret",
                       "AWS_DEFAULT_REGION": "auto", "AWS_ENDPOINT_URL_S3": "https://example.r2.cloudflarestorage.com",
                       "HF_TOKEN": "local-hf-token"}
        with patch.dict(sys.modules, {"modal": modal}), patch.dict(os.environ, credentials, clear=True):
            backend.validate()
            backend.prepare(self.job)
            result = backend.execute(self.job)
        modal.Secret.from_name.assert_called_once_with("huggingface-secret", required_keys=["HF_TOKEN"])
        modal.Secret.from_dict.assert_called_once()
        secret = modal.Secret.from_dict.call_args.args[0]
        self.assertEqual(set(secret), {"PETAL_PRESIGNED_R2_ACCESS"})
        payload = secret["PETAL_PRESIGNED_R2_ACCESS"]
        self.assertNotIn("local-secret", payload)
        self.assertNotIn("local-hf-token", payload)
        access = json.loads(payload)
        self.assertEqual(set(access), {"downloads", "uploads"})
        self.assertEqual(set(access["downloads"]), {CHECKPOINT,
                         *(f"attempts/attempt/inputs/{p}" for p in (*TRAIN_INPUTS, "manifest.json"))})
        self.assertEqual(set(access["uploads"]), {CHECKPOINT, "attempts/attempt/complete.json",
                                                 *(f"attempts/attempt/outputs/{p}" for p in TRAIN_OUTPUTS)})
        signed = urlsplit(access["downloads"][CHECKPOINT])
        self.assertTrue(signed.path.endswith("/prefix/runs/pipeline-run/training/checkpoint.pt"))
        self.assertLessEqual(int(parse_qs(signed.query)["X-Amz-Expires"][0]), self.job.timeout_seconds)
        self.assertEqual(result.resource_id, "fc-test")
        args, cache = modal.App.return_value.function.return_value.return_value.spawn.call_args.args
        self.assertIn("src.training.train", args)
        self.assertFalse(cache)
        self.assertEqual(read_json(self.job.resource_file)["status"], "released")

    def test_modal_wrapper_passes_signed_file_and_dashboard_token_to_training(self):
        access = {"downloads": {}, "uploads": {}}
        env = {"PETAL_PRESIGNED_R2_ACCESS": json.dumps(access), "HF_TOKEN": "dashboard-token"}

        def capture(args, *, cwd, env, check):
            self.assertEqual(args[-2], "--presigned-store-file")
            self.assertEqual(read_json(Path(args[-1])), access)
            self.assertNotIn("PETAL_PRESIGNED_R2_ACCESS", env)
            self.assertEqual(env["HF_TOKEN"], "dashboard-token")
            self.assertEqual(env["HF_HOME"], "/cache/huggingface")
            self.assertEqual(cwd, "/opt/petal")
            self.assertTrue(check)

        with patch.dict(os.environ, env, clear=True), patch("src.backends.modal.subprocess.run", side_effect=capture) as run:
            run_modal_worker(self.job.worker_args(True), cached=True)
        self.assertFalse(Path(run.call_args.args[0][-1]).exists())

    def test_modal_saved_call_can_be_cancelled(self):
        write_json(self.job.resource_file, {"backend": "modal", "id": "fc-owned", "status": "active"})
        modal = SimpleNamespace(FunctionCall=MagicMock())
        with patch.dict(sys.modules, {"modal": modal}):
            ModalBackend(self.config).cancel(self.job.resource_file)
        modal.FunctionCall.from_id.assert_called_once_with("fc-owned")
        modal.FunctionCall.from_id.return_value.cancel.assert_called_once_with(terminate_containers=True)

    def test_job_failure_and_cancellation_always_cleanup(self):
        self.config.execution.backend = "colab"
        self.config.storage.uri = "s3://bucket/prefix"
        for path in TRAIN_INPUTS:
            write_json(self.root / path, {})
        for error in (RuntimeError("provider failed"), KeyboardInterrupt()):
            with self.subTest(error=type(error).__name__):
                workflow = Workflow(self.config, self.root)
                workflow.state = {"stages": {"train": {}}}
                adapter = MagicMock()
                adapter.execute.side_effect = error
                store = MagicMock()
                store.get.return_value = False
                with patch("src.workflow.backend_for", return_value=adapter), \
                        patch("src.workflow.ObjectStore", return_value=store):
                    with self.assertRaises(type(error)):
                        workflow.training_job()
                adapter.cleanup.assert_called_once()
                self.assertEqual(len(store.put.call_args_list), len(TRAIN_INPUTS) + 1)

    def test_remote_outputs_recovered_before_provisioning(self):
        self.config.execution.backend = "modal"
        self.config.storage.uri = "s3://bucket/prefix"
        workflow = Workflow(self.config, self.root)
        workflow.state = {"stages": {"train": {}}}
        write_json(self.root / "training/remote_attempts.json", [{"id": "earlier", "execution": {"backend": "modal"}}])
        with patch("src.workflow.ObjectStore"), patch.object(workflow, "recover_training", return_value=True), \
                patch("src.workflow.backend_for") as backend:
            workflow.training_job()
            backend.assert_not_called()
        self.assertEqual(workflow.state["stages"]["train"]["execution"]["backend"], "modal")
