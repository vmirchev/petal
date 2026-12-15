"""Vast.ai on-demand rentals. Only instances tagged by this job are eligible for cleanup."""
import json
from math import ceil
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import time
from urllib.parse import urlsplit
from uuid import uuid4

from src.artifacts import write_json
from .base import (AuthorizationRequired, CommandError, Deadline, ExecutionResult, command,
                   presigned_training_access, released, require_tools, resource, worker_source)


def select_offer(offers, config):
    candidates = [offer for offer in offers if
                  str(offer["gpu_name"]).replace(" ", "_").casefold() == config.gpu_name.casefold()
                  and int(offer["num_gpus"]) == config.gpu_count
                  and float(offer["gpu_ram"]) >= config.min_vram_gb * 1000
                  and float(offer["disk_space"]) >= config.disk_gb
                  and float(offer["reliability"]) >= config.min_reliability
                  and 0 <= float(offer["dph_total"]) <= config.max_hourly_price_usd]
    if not candidates:
        raise RuntimeError("No Vast.ai offer meets the configured GPU, reliability, disk and price limits")
    return min(candidates, key=lambda offer: (float(offer["dph_total"]), -float(offer["reliability"]), int(offer["id"])))


class VastBackend:
    def __init__(self, config, allow_paid=False):
        self.config = config.backends.vastai
        self.storage_uri = config.storage.uri
        self.checkpoint_every_epoch = config.training.checkpoint_every_epoch
        self.timeout_minutes = config.execution.timeout_minutes
        self.allow_paid = allow_paid

    def validate(self):
        require_tools("vastai", "ssh")
        if self.timeout_minutes > 7 * 24 * 60:
            raise ValueError("The Vast.ai job timeout exceeds the seven-day limit for presigned URLs")
        if self.config.ssh_identity and not Path(self.config.ssh_identity).expanduser().is_file():
            raise ValueError("The configured Vast.ai SSH identity does not exist")
        if not isinstance(json.loads(self.cli("show", "instances")), list):
            raise RuntimeError("Vast.ai could not validate the current account")

    @staticmethod
    def cli(*args, timeout=60, raw=True):
        return command(["vastai", *args, *(["--raw"] if raw else [])], timeout=timeout, capture=True)

    def prepare(self, job):
        self.deadline = Deadline(job.timeout_seconds)
        self.start = time.monotonic()
        config = self.config
        query = (f"gpu_name={config.gpu_name} num_gpus={config.gpu_count} gpu_ram>={config.min_vram_gb} "
                 f"disk_space>={config.disk_gb} reliability>={config.min_reliability} "
                 f"dph_total<={config.max_hourly_price_usd} rented=False cuda_vers>={config.min_cuda_version}")
        offers = json.loads(self.cli("search", "offers", query, "--storage", str(config.disk_gb),
                                     timeout=self.deadline.remaining(60)))
        self.offer = select_offer(offers, config)
        rate = float(self.offer["dph_total"])
        estimate = rate * job.timeout_seconds / 3600
        print(f"Vast.ai offer {self.offer['id']} • {self.offer['gpu_name']} • ${rate:.3f}/hour • "
              f"${estimate:.2f} at the configured timeout, before transfer fees", flush=True)
        if not self.allow_paid:
            raise AuthorizationRequired("Authorize this bounded rental with --allow-paid")
        label = f"petal-{uuid4().hex}"
        record = {"backend": "vastai", "label": label, "offer_id": int(self.offer["id"]),
                  "hourly_usd": rate, "status": "allocating", "id": None}
        write_json(job.resource_file, record)
        result = json.loads(self.cli("create", "instance", str(self.offer["id"]), "--label", label,
                                     "--image", config.image, "--disk", str(config.disk_gb), "--ssh", "--direct",
                                     timeout=self.deadline.remaining(90)))
        if not result.get("success") or not result.get("new_contract"):
            raise RuntimeError("Vast.ai did not confirm the allocation")
        self.instance = str(int(result["new_contract"]))
        write_json(job.resource_file, {**record, "status": "active", "id": self.instance})
        self.ssh = self.wait_for_ssh(job)

    def wait_for_ssh(self, job):
        ready = Deadline(self.config.ssh_ready_seconds)
        known_hosts = job.resource_file.with_suffix(".known_hosts")
        identity = ["-i", str(Path(self.config.ssh_identity).expanduser())] if self.config.ssh_identity else []
        while True:
            remaining = min(ready.remaining(), self.deadline.remaining(), 12)
            try:
                output = self.cli("ssh-url", self.instance, raw=False, timeout=remaining)
                uri = next((line.strip() for line in output.splitlines() if line.strip().startswith("ssh://")), "")
                address = urlsplit(uri)
                if address.scheme == "ssh" and address.hostname and address.port and address.username == "root":
                    args = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", "-o", "StrictHostKeyChecking=accept-new",
                            "-o", f"UserKnownHostsFile={known_hosts}", "-o", "ServerAliveInterval=15",
                            "-o", "ServerAliveCountMax=3", *identity, "-p", str(address.port), f"root@{address.hostname}"]
                    command([*args, "true"], timeout=min(remaining, 8), capture=True)
                    return args
            except (CommandError, subprocess.TimeoutExpired):
                pass
            time.sleep(min(5, ready.remaining(), self.deadline.remaining()))

    def execute(self, job):
        with worker_source(job) as folder:
            transport = Path(shutil.make_archive(str(folder.parent / "petal"), "gztar", root_dir=folder))
            with transport.open("rb") as handle:
                command([*self.ssh, "umask 077; mkdir -p /root/petal-job && tar -xzf - -C /root/petal-job"],
                        input_file=handle, timeout=self.deadline.remaining(90))
            access = folder.parent / "storage-access.json"
            write_json(access, self.presigned_access(job))
            with access.open("rb") as handle:
                command([*self.ssh, "umask 077; cat > /root/petal-job/storage-access.json"],
                        input_file=handle, timeout=self.deadline.remaining(30))
            worker = shlex.join(["python", *job.worker_args(True), "--presigned-store-file", access.name])
            shell = "cd /root/petal-job && python -m pip install '.[ml,storage]' && " + worker
            command([*self.ssh, "bash -lc " + shlex.quote(shell)], timeout=self.deadline.remaining())
        elapsed = time.monotonic() - self.start
        return ExecutionResult("vastai", elapsed, self.instance, elapsed * float(self.offer["dph_total"]) / 3600)

    def presigned_access(self, job):
        access = presigned_training_access(self.storage_uri, job, ceil(self.deadline.remaining()),
                                           checkpoint_every_epoch=self.checkpoint_every_epoch)
        return {**access, "hf_token": os.environ.get("HF_TOKEN")}

    def cleanup(self, record):
        data = resource(record, "vastai")
        if not data:
            return
        rows = json.loads(self.cli("show", "instances"))
        owned = [str(int(row["id"])) for row in rows if row.get("label") == data["label"]
                 and (data["id"] is None or str(row["id"]) == data["id"])]
        for instance in owned:
            response = self.cli("destroy", "instance", instance, "--yes", raw=False)
            if f"destroying instance {instance}." not in response:
                detail = response.strip() or "empty response"
                raise RuntimeError(f"Vast.ai did not acknowledge destruction of instance {instance}: {detail}")
        confirmation = Deadline(120)
        try:
            while True:
                remaining = json.loads(self.cli("show", "instances", timeout=confirmation.remaining(15)))
                if not any(row.get("label") == data["label"] for row in remaining):
                    break
                time.sleep(confirmation.remaining(5))
        except (TimeoutError, subprocess.TimeoutExpired) as error:
            raise RuntimeError(f"Vast.ai instance destruction is unconfirmed. Keep the ownership record at {record}") from error
        if not owned and data["status"] == "allocating":
            # Allocation may have succeeded despite a lost response. Preserve the label for reconciliation.
            raise RuntimeError(f"Vast.ai allocation was not confirmed. Reconcile ownership using {record}")
        released(record, data)

    cancel = cleanup
