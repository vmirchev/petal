"""Local execution through the shared worker CLI."""
import sys
import time

from .base import SOURCE, Deadline, ExecutionResult, command


class LocalBackend:
    def __init__(self, config, allow_paid=False):
        self.device = config.backends.local.device

    def validate(self):
        from src.training.train import device_for

        device_for(self.device)

    def prepare(self, job):
        self.deadline = Deadline(job.timeout_seconds)

    def execute(self, job):
        start = time.monotonic()
        command([sys.executable, *job.worker_args(False), "--device", self.device],
                timeout=self.deadline.remaining(), cwd=SOURCE)
        return ExecutionResult("local", time.monotonic() - start)

    def cancel(self, record):
        # command() terminates the worker process group on interruption or timeout.
        pass

    cleanup = cancel
