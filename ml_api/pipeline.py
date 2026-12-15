#!/usr/bin/env python3
"""Train, evaluate, publish and optionally activate a versioned plant classifier."""
import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import signal
import sys
from uuid import uuid4

from app.settings import valid_release_id
from src.artifacts import exclusive, read_json
from src.config import load_config
from src.training.train import log
from src.workflow import STAGE_NAMES, STAGES, Workflow, clean_resources, select_stages, valid_result

DEFAULT_CONFIG = Path(__file__).resolve().parent / "configs/pipeline.siglip2.yaml"


def parse(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--backend", choices=("local", "colab", "modal", "vastai"))
    parser.add_argument("--gpu")
    parser.add_argument("--device", choices=("auto", "cpu", "cuda", "mps"))
    runs = parser.add_mutually_exclusive_group()
    runs.add_argument("--run-id", help="Name a new run")
    runs.add_argument("--resume", metavar="RUN_ID")
    stages = parser.add_mutually_exclusive_group()
    stages.add_argument("--stage", choices=STAGE_NAMES)
    stages.add_argument("--from-stage", choices=STAGE_NAMES)
    stages.add_argument("--rollback", action="store_true")
    stages.add_argument("--cleanup-run", metavar="RUN_ID", help="Release recorded provider resources owned by this run")
    parser.add_argument("--dry-run", action="store_true")
    release = parser.add_mutually_exclusive_group()
    release.add_argument("--deploy", action="store_true")
    release.add_argument("--no-publish", action="store_true", help="Finish with a local model package")
    parser.add_argument("--allow-paid", action="store_true", help="Authorize Vast.ai on-demand provisioning within YAML limits")
    parser.add_argument("--artifact-root", type=Path)
    parser.add_argument("--storage-uri", help="Override the run's external S3 artifact store")
    parser.add_argument("--no-tracking", action="store_true")
    return parser.parse_args(argv)


def settings(args):
    config = load_config(args.config or DEFAULT_CONFIG)
    artifact_root = (args.artifact_root or Path(config.storage.artifact_root)).expanduser().resolve()
    run_id = args.resume or args.cleanup_run or args.run_id
    is_resume = bool(args.resume or args.cleanup_run)
    stage_start = args.stage or args.from_stage
    if not run_id and stage_start and stage_start != "download":
        states = list(artifact_root.glob("*/pipeline_state.json"))
        if states:
            run_id = max(states, key=lambda path: (path.stat().st_mtime_ns, path.parent.name)).parent.name
            is_resume = True
        elif not args.dry_run:
            raise ValueError("Select an existing run with --resume before starting a downstream stage")
    run_id = run_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
    if not valid_release_id(run_id):
        raise ValueError("Invalid run ID")
    root = artifact_root / run_id
    if is_resume:
        path = root / "config.resolved.yaml"
        if not path.is_file() or not (root / "pipeline_state.json").is_file():
            raise ValueError(f"Run {run_id} has no saved configuration and state in {artifact_root}")
        config = load_config(path)
    elif root.exists() and not args.rollback:
        raise ValueError(f"Run {run_id} already exists. Use --resume.")
    if args.backend:
        config.execution.backend = args.backend
    if args.device:
        if config.execution.backend != "local":
            raise ValueError("--device applies only to the local backend")
        config.backends.local.device = args.device
    if args.gpu:
        backend = config.execution.backend
        if backend == "local":
            raise ValueError("--gpu applies only to remote backends")
        setattr(getattr(config.backends, backend), "gpu_name" if backend == "vastai" else "gpu", args.gpu)
    if args.storage_uri:
        if is_resume and config.storage.uri and args.storage_uri != config.storage.uri:
            raise ValueError("A resumed run must keep its original external artifact store")
        config.storage.uri = args.storage_uri
    elif not is_resume:
        config.storage.uri = os.getenv("PETAL_ARTIFACT_URI", config.storage.uri)
    config.storage.artifact_root = str(artifact_root)
    config.storage.release_root = str(Path(config.storage.release_root).expanduser().resolve())
    if not config.energy.ood_repository:
        for name in ("calibration_dir", "test_dir"):
            setattr(config.energy, name, str(Path(getattr(config.energy, name)).expanduser().resolve()))
    if config.deployment.compose_file:
        config.deployment.compose_file = str(Path(config.deployment.compose_file).expanduser().resolve())
    config.deployment.enabled = not args.no_publish and (
        args.deploy or (config.deployment.enabled and not is_resume)
    )
    if args.no_tracking:
        config.tracking.enabled = False
    config.validate()
    return config, root


def main(argv=None):
    args = parse(argv)
    config, root = settings(args)
    if args.cleanup_run or args.rollback:
        if args.dry_run:
            log("plan", action="cleanup" if args.cleanup_run else "rollback",
                target=str(root if args.cleanup_run else config.storage.release_root))
        elif args.cleanup_run:
            with exclusive(root / ".pipeline.lock"):
                clean_resources(config, root)
            log("resource_cleanup_completed", run_id=root.name)
        else:
            from src.release import rollback
            log("rollback_completed", active_release=rollback(config))
        return 0
    stages = select_stages(config, args.stage, args.from_stage)
    if args.no_publish:
        stages = [stage for stage in stages if stage.name not in {"publish", "deploy"}]
        if not stages:
            raise ValueError("--no-publish requires a stage at or before package")
    state_path = root / "pipeline_state.json"
    state = read_json(state_path) if state_path.is_file() else {"stages": {}}
    first = STAGE_NAMES.index(stages[0].name)
    if args.dry_run:
        log("plan", run_id=root.name, artifact_dir=str(root), deploy=config.deployment.enabled,
            prerequisites=[stage.name for stage in STAGES[:first]],
            stages=[{"stage": stage.name, "backend": config.execution.backend if stage.name == "train" else "local",
                     "status": state["stages"].get(stage.name, {}).get("status", "pending")} for stage in stages],
            training_resources=vars(getattr(config.backends, config.execution.backend)),
            timeout_minutes=config.execution.timeout_minutes, max_retries=config.execution.max_retries,
            external_storage=config.storage.uri,
            deployment_settings=vars(config.deployment) if config.deployment.enabled else None)
        return 0
    workflow = Workflow(config, root, allow_paid=args.allow_paid)
    if any(stage.name == "train" for stage in stages) and config.execution.backend != "local" and not config.storage.uri:
        train = STAGES[STAGE_NAMES.index("train")]
        if args.stage or args.from_stage or not valid_result(train, root, state):
            raise ValueError("Remote training requires storage.uri, PETAL_ARTIFACT_URI or --storage-uri")
    workflow.run(stages, replay=bool(args.stage or args.from_stage))
    return 0


def terminate(_signal, _frame):
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, terminate)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("pipeline_cancelled")
        sys.exit(130)
    except Exception as error:
        log("pipeline_failed", error=str(error) or type(error).__name__)
        sys.exit(1)
