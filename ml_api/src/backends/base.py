"""Provider adapter contract. Workers receive only a job spec and an artifact store."""
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
from typing import Protocol

from src.artifacts import ObjectStore, read_json, write_json
from src.training.train import CHECKPOINT, TRAIN_INPUTS, TRAIN_OUTPUTS

SOURCE = Path(__file__).resolve().parents[2]
SECRET_KEYS = {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
               "AWS_DEFAULT_REGION", "AWS_REGION", "AWS_ENDPOINT_URL_S3", "HF_TOKEN"}


@dataclass(frozen=True)
class Job:
    run_id: str
    attempt: str
    root: Path
    timeout_seconds: int

    @property
    def resource_file(self):
        return self.root / "resources" / f"{self.attempt}.json"

    def worker_args(self, remote):
        if remote:
            return ["-u", "-m", "src.training.train", "--config", "worker.yaml", "--run-id", self.run_id,
                    "--root", "work", "--device", "cuda", "--remote", "--attempt", self.attempt]
        return ["-u", "-m", "src.training.train", "--config", str(self.root / "config.resolved.yaml"),
                "--run-id", self.run_id, "--root", str(self.root)]


@dataclass(frozen=True)
class ExecutionResult:
    backend: str
    elapsed_seconds: float
    resource_id: str | None = None
    estimated_cost_usd: float | None = None


class ExecutionBackend(Protocol):
    def validate(self) -> None: ...
    def prepare(self, job: Job) -> None: ...
    def execute(self, job: Job) -> ExecutionResult: ...
    def cancel(self, record: Path) -> None: ...
    def cleanup(self, record: Path) -> None: ...


class AuthorizationRequired(RuntimeError):
    """A provider requires explicit provisioning authorization."""


class CommandError(RuntimeError):
    def __init__(self, tool, returncode, output):
        self.returncode = returncode
        self.output = output
        super().__init__(f"{tool} exited with status {returncode}" + (f": {output.strip()[-1800:]}" if output else ""))


def command(args, *, timeout=60, capture=False, cwd=None, input_file=None):
    if timeout <= 0:
        raise TimeoutError(f"{Path(args[0]).name} exceeded the pipeline timeout")
    with subprocess.Popen(args, cwd=cwd, stdin=input_file or subprocess.DEVNULL,
                          stdout=subprocess.PIPE if capture else None,
                          stderr=subprocess.STDOUT if capture else None, text=True,
                          start_new_session=True) as process:
        try:
            output, _ = process.communicate(timeout=timeout)
        except BaseException:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            raise
        if process.returncode:
            raise CommandError(Path(args[0]).name, process.returncode, output)
        return output


class Deadline:
    def __init__(self, seconds):
        self.end = time.monotonic() + seconds

    def remaining(self, maximum=None):
        value = self.end - time.monotonic()
        if value <= 0:
            raise TimeoutError("Execution deadline exceeded")
        return min(value, maximum) if maximum else value


def require_tools(*tools):
    for tool in tools:
        if not shutil.which(tool):
            raise RuntimeError(f"Install the official {tool} CLI or executable before running this backend")


def source_paths():
    return [SOURCE / "pyproject.toml", *sorted((SOURCE / "src").rglob("*.py")),
            *sorted((SOURCE / "app").rglob("*.py"))]


@contextmanager
def worker_source(job):
    with tempfile.TemporaryDirectory(prefix="petal-worker-") as directory:
        folder = Path(directory) / "source"
        for path in source_paths():
            target = folder / path.relative_to(SOURCE)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
        shutil.copyfile(job.root / "config.resolved.yaml", folder / "worker.yaml")
        yield folder


def worker_secrets(required=True):
    env = {key: os.environ[key] for key in SECRET_KEYS if os.environ.get(key)}
    if required and not {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"} <= env.keys():
        raise ValueError("Set scoped AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY for this remote worker")
    return env


def presigned_training_access(storage_uri, job, expires_in, *, checkpoint_every_epoch):
    store = ObjectStore(storage_uri, job.run_id)
    attempt = f"attempts/{job.attempt}"
    downloads = [f"{attempt}/inputs/{name}" for name in (*TRAIN_INPUTS, "manifest.json")]
    downloads.append(CHECKPOINT)
    uploads = [f"{attempt}/outputs/{name}" for name in TRAIN_OUTPUTS]
    uploads.append(f"{attempt}/complete.json")
    if checkpoint_every_epoch:
        uploads.append(CHECKPOINT)
    return {
        "downloads": {key: store.presign("get_object", key, expires_in) for key in downloads},
        "uploads": {key: store.presign("put_object", key, expires_in) for key in uploads},
    }


def resource(record, backend):
    if not record.is_file():
        return None
    data = read_json(record)
    return data if data["backend"] == backend and data["status"] != "released" else None


def released(record, data):
    write_json(record, {**data, "status": "released"})
