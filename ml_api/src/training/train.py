"""Shared training entry point for local, Modal, Colab, and Vast.ai."""
import argparse
from dataclasses import asdict
from hashlib import sha256
import json
from importlib.metadata import version
import os
import platform
from pathlib import Path
import time

from src.artifacts import ObjectStore, PresignedObjectStore, atomic_path, digest, read_json, write_json
from src.config import load_config
from src.data import acquire, checked_known


TRAIN_INPUTS = ("data/validated.json", "training/initial.pt", "export/preprocessing.json")
TRAIN_OUTPUTS = ("training/model.pt", "training/metrics.json")
CHECKPOINT = "training/checkpoint.pt"


def log(event, **details):
    print(json.dumps({"event": event, **details}, allow_nan=False), flush=True)


def save_torch(path, value):
    import torch

    with atomic_path(path) as temporary, temporary.open("wb") as handle:
        torch.save(value, handle)


def device_for(request):
    import torch

    available = {"cuda": torch.cuda.is_available(), "mps": torch.backends.mps.is_available(), "cpu": True}
    if request == "auto":
        request = next(device for device, supported in available.items() if supported)
    if not available[request]:
        raise RuntimeError(f"Requested {request} device is unavailable on this runtime")
    return torch.device(request)


def train(config, root, device_request, *, store=None):
    import torch
    from torch import nn
    from torch.utils.data import DataLoader

    from .model import Images, build_model, seed_everything, transform

    device = device_for(device_request)
    hardware = torch.cuda.get_device_name(device) if device.type == "cuda" else platform.machine()
    log("training_started", backend=config.execution.backend, device=str(device), hardware=hardware)
    snapshot = acquire(config)
    train_rows, labels = checked_known(config, root, snapshot, "train")
    val_rows, _ = checked_known(config, root, snapshot, "validation")
    preprocess = read_json(root / "export/preprocessing.json")
    settings = config.training
    seed = config.project.seed
    seed_everything(seed)
    model = build_model(config, device)
    initial = torch.load(root / "training/initial.pt", map_location="cpu", weights_only=True)
    if initial["labels"] != labels:
        raise ValueError("Initial model labels disagree with the validated dataset")
    model.saved_module.load_state_dict(initial["weights"])
    optimizer = torch.optim.AdamW((p for p in model.parameters() if p.requires_grad),
                                  lr=settings.learning_rate, weight_decay=settings.weight_decay)
    amp = settings.mixed_precision and device.type == "cuda"
    scaler = torch.amp.GradScaler("cuda", enabled=amp)
    training_loss = nn.CrossEntropyLoss(label_smoothing=0.1)
    validation_loss = nn.CrossEntropyLoss()
    train_images = Images(train_rows, transform(preprocess, train=True))
    val_loader = DataLoader(Images(val_rows, transform(preprocess)), batch_size=settings.batch_size,
                            num_workers=settings.num_workers, pin_memory=device.type == "cuda")
    checkpoint = root / CHECKPOINT
    identity = sha256(json.dumps([config.project.seed, asdict(config.model), asdict(settings),
                                  digest(root / "data/validated.json"), preprocess],
                                 sort_keys=True).encode()).hexdigest()
    history, best_accuracy, best_weights, elapsed, executions = [], -1.0, None, 0.0, []
    if checkpoint.exists():
        saved = torch.load(checkpoint, map_location="cpu", weights_only=True)
        if saved["labels"] != labels or saved["identity"] != identity:
            raise ValueError("Checkpoint inputs or training settings changed")
        model.saved_module.load_state_dict(saved["weights"])
        optimizer.load_state_dict(saved["optimizer"])
        if amp and saved["scaler"]:
            scaler.load_state_dict(saved["scaler"])
        history, best_accuracy, best_weights = saved["history"], saved["best_accuracy"], saved["best_weights"]
        elapsed, executions = saved["duration_seconds"], saved["executions"]

    packages = ["torch", "torchvision", "transformers", "numpy"]
    if config.model.architecture == "tinynext":
        packages.append("timm")
    environment = {"backend": config.execution.backend, "device": str(device), "hardware": hardware,
                   "python": platform.python_version(),
                   "versions": {package: version(package) for package in packages}}
    start = time.monotonic()
    if len(history) < settings.epochs:
        executions = [*executions, environment]
    elif executions:
        environment = executions[-1]
    for epoch in range(len(history) + 1, settings.epochs + 1):
        # Epoch-local seeding reproduces shuffle, worker augmentation, and dropout after a restart.
        epoch_seed = (seed + epoch - 1) % 2**32
        seed_everything(epoch_seed)
        loader = DataLoader(train_images, batch_size=settings.batch_size, shuffle=True,
                            num_workers=settings.num_workers, pin_memory=device.type == "cuda",
                            generator=torch.Generator().manual_seed(epoch_seed))
        model.train()
        train_loss, train_correct = 0.0, 0
        for pixels, targets in loader:
            pixels, targets = pixels.to(device), targets.to(device)
            optimizer.zero_grad(set_to_none=True)
            with torch.autocast(device_type="cuda", enabled=amp):
                logits = model(pixels)
                loss = training_loss(logits, targets)
            scaler.scale(loss).backward()
            scaler.step(optimizer)
            scaler.update()
            train_loss += loss.item() * len(targets)
            train_correct += int((logits.argmax(1) == targets).sum())

        model.eval()
        val_loss, val_correct = 0.0, 0
        with torch.inference_mode():
            for pixels, targets in val_loader:
                targets = targets.to(device)
                logits = model(pixels.to(device))
                val_loss += validation_loss(logits, targets).item() * len(targets)
                val_correct += int((logits.argmax(1) == targets).sum())

        row = dict(epoch=epoch, train_loss=train_loss / len(train_rows), train_accuracy=train_correct / len(train_rows),
                   val_loss=val_loss / len(val_rows), val_accuracy=val_correct / len(val_rows))
        log("epoch_finished", **row)
        history.append(row)
        weights = {key: value.detach().cpu().clone() for key, value in model.saved_module.state_dict().items()}
        if row["val_accuracy"] > best_accuracy:
            best_weights, best_accuracy = weights, row["val_accuracy"]
        if settings.checkpoint_every_epoch:
            save_torch(checkpoint, dict(weights=weights, labels=labels, identity=identity, optimizer=optimizer.state_dict(),
                                       scaler=scaler.state_dict(), best_accuracy=best_accuracy,
                                       best_weights=best_weights, history=history, executions=executions,
                                       duration_seconds=elapsed + time.monotonic() - start))
            if store:
                store.put(checkpoint, CHECKPOINT)

    save_torch(root / TRAIN_OUTPUTS[0], {"weights": best_weights, "labels": labels})
    write_json(root / TRAIN_OUTPUTS[1], {**environment, "history": history, "executions": executions,
                                        "best_val_accuracy": best_accuracy,
                                        "duration_seconds": elapsed + time.monotonic() - start})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--device", default="auto", choices=("auto", "cpu", "cuda", "mps"))
    parser.add_argument("--remote", action="store_true")
    parser.add_argument("--attempt", default="local")
    auth = parser.add_mutually_exclusive_group()
    auth.add_argument("--secrets-file", type=Path)
    auth.add_argument("--presigned-store-file", type=Path)
    args = parser.parse_args()
    config = load_config(args.config)
    config.validate()
    signed_backends = {"vastai": "Vast.ai", "modal": "Modal"}
    backend = config.execution.backend
    if args.remote and backend in signed_backends and not args.presigned_store_file:
        parser.error(f"{signed_backends[backend]} workers require --presigned-store-file")
    if args.secrets_file:
        try:
            os.environ.update(read_json(args.secrets_file))
        finally:
            args.secrets_file.unlink(missing_ok=True)
    root = args.root or Path(config.storage.artifact_root) / args.run_id
    if args.presigned_store_file:
        try:
            access = read_json(args.presigned_store_file)
        finally:
            args.presigned_store_file.unlink(missing_ok=True)
        if backend != "modal" and access.get("hf_token"):
            os.environ["HF_TOKEN"] = access["hf_token"]
        store = PresignedObjectStore(access["downloads"], access["uploads"])
    else:
        store = ObjectStore(config.storage.uri, args.run_id) if config.storage.uri else None
    if args.remote:
        if store is None:
            raise ValueError("Remote training requires external run storage")
        prefix = f"attempts/{args.attempt}/inputs"
        manifest = root / "training/remote_inputs.json"
        store.get(manifest, f"{prefix}/manifest.json")
        hashes = read_json(manifest)
        if set(hashes) != set(TRAIN_INPUTS):
            raise ValueError("Invalid remote training input manifest")
        for path in TRAIN_INPUTS:
            store.get(root / path, f"{prefix}/{path}")
            if digest(root / path) != hashes[path]:
                raise ValueError(f"Remote training input checksum failed for {path}")
        store.get(root / CHECKPOINT, CHECKPOINT, optional=True)
    elif store and config.training.checkpoint_every_epoch:
        store.get(root / CHECKPOINT, CHECKPOINT, optional=True)
    train(config, root, args.device, store=store)
    if args.remote:
        hashes = {}
        for path in TRAIN_OUTPUTS:
            store.put(root / path, f"attempts/{args.attempt}/outputs/{path}")
            hashes[path] = digest(root / path)
        complete = root / "training/remote_complete.json"
        write_json(complete, hashes)
        store.put(complete, f"attempts/{args.attempt}/complete.json")


if __name__ == "__main__":
    main()
