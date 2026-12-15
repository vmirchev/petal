"""Modal SDK adapter with an ephemeral app and optional Hugging Face cache."""
import json
from math import ceil
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from src.artifacts import write_json
from .base import Deadline, ExecutionResult, presigned_training_access, released, resource, worker_source


def run_worker(arguments, cached):
    env = os.environ.copy()
    access = env.pop("PETAL_PRESIGNED_R2_ACCESS")
    if cached:
        env["HF_HOME"] = "/cache/huggingface"
    with TemporaryDirectory(prefix="petal-r2-") as directory:
        path = Path(directory) / "storage-access.json"
        path.write_text(access, encoding="utf-8")
        subprocess.run([sys.executable, *arguments, "--presigned-store-file", str(path)],
                       cwd="/opt/petal", env=env, check=True)


class ModalBackend:
    def __init__(self, config, allow_paid=False):
        self.config = config.backends.modal
        self.storage_uri = config.storage.uri
        self.checkpoint_every_epoch = config.training.checkpoint_every_epoch
        self.call = None

    def validate(self):
        import modal

        self.modal = modal

    def prepare(self, job):
        if job.timeout_seconds > 7 * 24 * 3600:
            raise ValueError("The Modal job timeout exceeds the seven-day limit for presigned URLs")
        self.deadline = Deadline(job.timeout_seconds)

    def execute(self, job):
        modal = self.modal
        config = self.config
        start = time.monotonic()
        app = modal.App("petal-training")
        access = presigned_training_access(self.storage_uri, job, ceil(self.deadline.remaining()),
                                           checkpoint_every_epoch=self.checkpoint_every_epoch)
        secrets = [modal.Secret.from_dict({"PETAL_PRESIGNED_R2_ACCESS": json.dumps(access)})]
        if config.secret_name:
            secrets.insert(0, modal.Secret.from_name(config.secret_name, required_keys=["HF_TOKEN"]))
        volumes = {"/cache": modal.Volume.from_name(config.cache_volume)} if config.cache_volume else {}
        with worker_source(job) as source:
            image = (modal.Image.debian_slim(python_version="3.12")
                     .add_local_dir(source, "/opt/petal", copy=True)
                     .run_commands("python -m pip install '/opt/petal[ml,storage]'"))
            function = app.function(image=image, gpu=config.gpu, cpu=config.cpu, memory=config.memory_mb,
                                    timeout=min(config.timeout_seconds, job.timeout_seconds),
                                    volumes=volumes, secrets=secrets)(run_worker)
            with modal.enable_output(), app.run():
                self.call = function.spawn(job.worker_args(True), bool(volumes))
                data = {"backend": "modal", "id": self.call.object_id, "status": "active"}
                write_json(job.resource_file, data)
                try:
                    self.call.get(timeout=self.deadline.remaining())
                except BaseException:
                    self.cancel(job.resource_file)
                    raise
                else:
                    released(job.resource_file, data)
        return ExecutionResult("modal", time.monotonic() - start, self.call.object_id)

    def cancel(self, record):
        data = resource(record, "modal")
        if data:
            import modal

            call = self.call or modal.FunctionCall.from_id(data["id"])
            call.cancel(terminate_containers=True)
            released(record, data)

    cleanup = cancel
