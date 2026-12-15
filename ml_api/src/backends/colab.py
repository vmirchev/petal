"""Official Colab CLI adapter using named runtimes and external checkpoints."""
import re
import shutil
import subprocess
import time
from uuid import uuid4

from src.artifacts import write_json
from .base import CommandError, Deadline, ExecutionResult, command, released, require_tools, resource, worker_secrets, worker_source


class ColabBackend:
    def __init__(self, config, allow_paid=False):
        self.config = config.backends.colab

    def cli(self, *args, **kwargs):
        return command(["colab", "--auth", self.config.auth, *args], **kwargs)

    def validate(self):
        require_tools("colab")
        worker_secrets()
        try:
            usage = self.cli("usage", timeout=45, capture=True)
        except (CommandError, subprocess.TimeoutExpired) as error:
            raise RuntimeError("Colab authentication/account validation failed. Run colab usage in a terminal and sign in.") from error
        balance = re.search(r"balance:\s*([\d.,]+)\s+compute units", usage, re.IGNORECASE)
        if balance and float(balance[1].replace(",", "")) <= 0:
            raise RuntimeError("Colab reports no available compute units for CLI runtime allocation")

    def prepare(self, job):
        self.deadline = Deadline(job.timeout_seconds)
        self.name = f"petal-{uuid4().hex[:16]}"
        write_json(job.resource_file, {"backend": "colab", "id": self.name, "status": "allocating",
                                       "auth": self.config.auth})
        try:
            self.cli("new", "-s", self.name, "--gpu", self.config.gpu,
                     timeout=self.deadline.remaining(180))
        except (CommandError, subprocess.TimeoutExpired) as error:
            raise RuntimeError(f"Colab could not allocate {self.config.gpu}. Check account eligibility, quota and GPU availability.") from error
        write_json(job.resource_file, {"backend": "colab", "id": self.name, "status": "active",
                                       "auth": self.config.auth})

    def execute(self, job):
        start = time.monotonic()
        with worker_source(job) as folder:
            archive = shutil.make_archive(str(folder.parent / "petal"), "gztar", root_dir=folder)
            secrets = folder.parent / "secrets.json"
            write_json(secrets, worker_secrets())
            bootstrap = folder.parent / "bootstrap.py"
            bootstrap.write_text(f"""
from pathlib import Path
import subprocess, sys, tarfile
root = Path('/content/petal-job')
root.mkdir(exist_ok=True)
archive = Path('/content/petal-source.tar.gz')
with tarfile.open(archive) as source:
    source.extractall(root, filter='data')
archive.unlink()
def stream(args):
    with subprocess.Popen(args, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True) as child:
        for line in child.stdout:
            print(line, end='', flush=True)
        if child.wait():
            raise RuntimeError(f'Worker command exited with status {{child.returncode}}')
secret = Path('/content/petal-secrets.json')
try:
    secret.chmod(0o600)
    stream([sys.executable, '-m', 'pip', 'install', '.[ml,storage]'])
    stream([sys.executable, *{job.worker_args(True)!r}, '--secrets-file', str(secret)])
finally:
    secret.unlink(missing_ok=True)
""".lstrip(), encoding="utf-8")
            try:
                self.cli("upload", "-s", self.name, archive, "/content/petal-source.tar.gz",
                         timeout=self.deadline.remaining(90))
                self.cli("upload", "-s", self.name, str(secrets), "/content/petal-secrets.json",
                         timeout=self.deadline.remaining(60))
                self.cli("exec", "-s", self.name, "-f", str(bootstrap), timeout=self.deadline.remaining())
            except (CommandError, subprocess.TimeoutExpired) as error:
                raise RuntimeError("Colab execution failed or expired. Check the streamed logs. Resume uses externally persisted checkpoints.") from error
        return ExecutionResult("colab", time.monotonic() - start, self.name)

    def cleanup(self, record):
        data = resource(record, "colab")
        if data:
            try:
                command(["colab", "--auth", data["auth"], "stop", "-s", data["id"]], capture=True)
            except CommandError as error:
                if "not found" not in (error.output or "").lower():
                    raise
            released(record, data)

    cancel = cleanup
