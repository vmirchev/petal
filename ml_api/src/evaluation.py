"""PyTorch and ONNX evaluation, parity, and split-safe OOD calibration."""
from pathlib import Path

import numpy as np

from app.energy import energy
from .artifacts import atomic_path, digest, read_json, write_json
from .data import acquire, checked_known, checked_unknown


def classification(logits, targets, classes):
    from sklearn.metrics import classification_report, confusion_matrix

    prediction = logits.argmax(axis=1)
    labels = range(len(classes))
    report = classification_report(targets, prediction, labels=list(labels), target_names=classes,
                                   output_dict=True, zero_division=0)
    top = np.argsort(-logits, axis=1, kind="stable")[:, :min(3, len(classes))]
    return {"accuracy": float(np.mean(prediction == targets)), "macro_f1": report["macro avg"]["f1-score"],
            "top_3_accuracy": float(np.mean((top == targets[:, None]).any(axis=1))),
            "report": report, "confusion_matrix": confusion_matrix(targets, prediction, labels=list(labels)).tolist()}


def model_for(config, root):
    import torch

    from .training.model import build_model

    model = build_model(config)
    trained = torch.load(root / "training/model.pt", map_location="cpu", weights_only=True)
    if trained["labels"] != read_json(root / "data/validated.json")["classes"]:
        raise ValueError("Trained output order disagrees with validated class labels")
    model.saved_module.load_state_dict(trained["weights"])
    return model.eval()


def evaluate_pytorch(config, root):
    import torch
    from torch.utils.data import DataLoader

    from .training.model import Images, transform

    rows, classes = checked_known(config, root, acquire(config), "test")
    preprocessing = read_json(root / "export/preprocessing.json")
    loader = DataLoader(Images(rows, transform(preprocessing)), batch_size=config.training.batch_size)
    model = model_for(config, root)
    logits, targets = [], []
    with torch.inference_mode():
        for pixels, labels in loader:
            logits.append(model(pixels).cpu().numpy())
            targets.extend(labels.tolist())
    logits, targets = np.concatenate(logits), np.array(targets)
    if not np.isfinite(logits).all():
        raise ValueError("PyTorch produced non-finite logits")
    result = classification(logits, targets, classes)
    result["loss"] = torch.nn.functional.cross_entropy(torch.from_numpy(logits), torch.from_numpy(targets)).item()
    write_json(root / "evaluation/pytorch_metrics.json", result)
    save_arrays(root / "evaluation/pytorch_test.npz", logits=logits, targets=targets)


def save_arrays(path, **arrays):
    with atomic_path(path) as temporary, temporary.open("wb") as handle:
        np.savez_compressed(handle, **arrays)


def export_onnx(config, root):
    import tempfile

    import onnx
    import torch

    model = model_for(config, root)
    preprocess = read_json(root / "export/preprocessing.json")
    sample = torch.zeros(1, *preprocess["input_size"], dtype=torch.float32)
    destination = root / "export"
    with tempfile.TemporaryDirectory(dir=destination) as folder:
        temporary = Path(folder)
        torch.onnx.export(model, (sample,), temporary / "model.onnx", dynamo=True, external_data=True,
                          input_names=["pixel_values"], output_names=["logits"], opset_version=config.onnx.opset)
        onnx.checker.check_model(str(temporary / "model.onnx"))
        files = sorted(path.name for path in temporary.iterdir() if path.is_file())
        for name in files:
            (temporary / name).replace(destination / name)
    write_json(destination / "model_files.json", files)


def session_for(config, root):
    import onnxruntime as ort

    provider = config.onnx.provider
    if provider not in ort.get_available_providers():
        raise RuntimeError(f"ONNX Runtime provider {provider} is unavailable")
    session = ort.InferenceSession(str(root / "export/model.onnx"), providers=[provider])
    preprocess = read_json(root / "export/preprocessing.json")
    inputs, outputs = session.get_inputs(), session.get_outputs()
    if (len(inputs) != 1 or len(outputs) != 1 or inputs[0].name != "pixel_values"
            or outputs[0].name != "logits" or inputs[0].type != "tensor(float)"
            or outputs[0].type != "tensor(float)" or inputs[0].shape != [1, *preprocess["input_size"]]
            or outputs[0].shape != [1, config.model.num_classes] or session.get_providers() != [provider]):
        raise ValueError("ONNX input, output or execution provider disagrees with the production contract")
    return session


def onnx_logits(session, root, rows, *, check_preprocessing=False):
    from PIL import Image
    from app.preprocessing import preprocess_image

    preprocess = read_json(root / "export/preprocessing.json")
    if check_preprocessing:
        from .training.model import transform
        reference = transform(preprocess)
    outputs, error = [], 0.0
    for path, _ in rows:
        with Image.open(path) as image:
            pixels = preprocess_image(image, preprocess)
            if check_preprocessing:
                error = max(error, float(np.max(np.abs(pixels[0] - reference(image.convert("RGB")).numpy()))))
        result = session.run(["logits"], {"pixel_values": pixels})[0]
        if result.shape != tuple(session.get_outputs()[0].shape) or not np.isfinite(result).all():
            raise ValueError("ONNX returned invalid logits")
        outputs.append(result[0])
    return np.stack(outputs), error


def parity_report(reference, candidate, atol, rtol, preprocessing_error):
    if reference.shape != candidate.shape or not np.isfinite(reference).all() or not np.isfinite(candidate).all():
        raise ValueError("Parity requires matching finite logit arrays")
    agreement = float(np.mean(reference.argmax(axis=1) == candidate.argmax(axis=1)))
    close = bool(np.allclose(candidate, reference, atol=atol, rtol=rtol))
    return {"passed": close and agreement == 1 and preprocessing_error <= 1e-6,
            "logits_allclose": close, "classification_agreement": agreement,
            "max_logit_error": float(np.max(np.abs(reference - candidate))),
            "max_preprocessing_error": preprocessing_error, "atol": atol, "rtol": rtol,
            "images": len(reference)}


def validate_parity(config, root):
    import onnxruntime

    rows, _ = checked_known(config, root, acquire(config), "test")
    session = session_for(config, root)
    logits, error = onnx_logits(session, root, rows, check_preprocessing=True)
    targets = np.array([label for _, label in rows])
    with np.load(root / "evaluation/pytorch_test.npz") as reference:
        if not np.array_equal(targets, reference["targets"]):
            raise ValueError("PyTorch and ONNX targets are ordered differently")
        report = parity_report(reference["logits"], logits, config.onnx.atol, config.onnx.rtol, error)
    write_json(root / "export/parity.json", {**report, "provider": config.onnx.provider, "opset": config.onnx.opset,
                                                      "onnxruntime_version": onnxruntime.__version__})
    save_arrays(root / "evaluation/onnx_test.npz", logits=logits, targets=targets)
    if not report["passed"] and config.quality_gates.require_onnx_parity:
        raise ValueError("ONNX parity failed. See export/parity.json for numerical and preprocessing checks.")


def select_threshold(known, unknown, strategy, target):
    if not len(known) or not len(unknown) or not np.isfinite(known).all() or not np.isfinite(unknown).all():
        raise ValueError("Calibration requires two nonempty, finite score sets")
    if strategy == "target_id_tpr":
        return float(np.sort(known)[int(np.ceil(target * len(known))) - 1])
    if strategy != "balanced_accuracy":
        raise ValueError(f"Unknown threshold strategy {strategy}")
    candidates = np.unique(np.concatenate((known, unknown)))
    # Ties prefer greater known-class acceptance. Include the reject-all outcome.
    candidates = np.append(np.nextafter(candidates[0], -np.inf), candidates)
    id_accept = np.searchsorted(np.sort(known), candidates, side="right") / len(known)
    ood_reject = 1 - np.searchsorted(np.sort(unknown), candidates, side="right") / len(unknown)
    chosen = np.flatnonzero(id_accept + ood_reject == (id_accept + ood_reject).max())[-1]
    return float(candidates[chosen])


def calibrate(config, root):
    session = session_for(config, root)
    rows, classes = checked_known(config, root, acquire(config), "validation")
    unknown = checked_unknown(config, root, "calibration")
    settings = config.energy
    known_scores = energy(onnx_logits(session, root, rows)[0], settings.temperature)
    unknown_scores = energy(onnx_logits(session, root, unknown)[0], settings.temperature)
    threshold = select_threshold(known_scores, unknown_scores, settings.threshold_strategy, settings.target_id_tpr)
    write_json(root / "calibration/energy_config.json", {
        "source_run_name": root.name, "dataset_version": config.dataset.version, "dataset_revision": config.dataset.revision,
        "ood_repository": settings.ood_repository, "ood_revision": settings.ood_revision,
        "class_order": classes, "preprocessing_sha256": digest(root / "export/preprocessing.json"),
        "score": "negative_temperature_logsumexp", "temperature": settings.temperature, "threshold": threshold,
        "strategy": settings.threshold_strategy, "target_id_tpr": settings.target_id_tpr,
        "calibration_known_count": len(known_scores), "calibration_ood_count": len(unknown_scores),
        "calibration_known_acceptance": float(np.mean(known_scores <= threshold)),
        "calibration_unknown_rejection": float(np.mean(unknown_scores > threshold)),
    })


def ood_metrics(known, unknown, threshold):
    from sklearn.metrics import average_precision_score, roc_auc_score, roc_curve

    expected = np.r_[np.zeros(len(known)), np.ones(len(unknown))]
    scores = np.r_[known, unknown]
    fpr, tpr, _ = roc_curve(expected, scores, drop_intermediate=False)
    return {"ood_auroc": roc_auc_score(expected, scores), "ood_aupr": average_precision_score(expected, scores),
            "ood_fpr95": float(fpr[tpr >= 0.95].min()), "ood_positive_class": "OOD",
            "known_acceptance_rate": float(np.mean(known <= threshold)),
            "unknown_rejection_rate": float(np.mean(unknown > threshold)),
            "ood_fpr_at_calibrated_threshold": float(np.mean(known > threshold))}


def evaluate_onnx(config, root):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from sklearn.metrics import ConfusionMatrixDisplay

    classes = read_json(root / "data/validated.json")["classes"]
    with np.load(root / "evaluation/onnx_test.npz") as arrays:
        logits, targets = arrays["logits"], arrays["targets"]
    unknown = onnx_logits(session_for(config, root), root, checked_unknown(config, root, "test"))[0]
    calibration = read_json(root / "calibration/energy_config.json")
    known_scores = energy(logits, calibration["temperature"])
    unknown_scores = energy(unknown, calibration["temperature"])
    threshold = calibration["threshold"]
    result = {**classification(logits, targets, classes), **ood_metrics(known_scores, unknown_scores, threshold),
              "energy_temperature": calibration["temperature"], "energy_threshold": threshold}
    write_json(root / "evaluation/metrics.json", result)
    save_arrays(root / "evaluation/energy_distributions.npz", known=known_scores, unknown=unknown_scores)
    fig, axis = plt.subplots(figsize=(12, 12))
    ConfusionMatrixDisplay(np.array(result["confusion_matrix"]), display_labels=classes).plot(
        ax=axis, xticks_rotation="vertical", colorbar=False)
    fig.tight_layout()
    fig.savefig(root / "evaluation/confusion_matrix.png")
    plt.close(fig)
    fig, axis = plt.subplots()
    axis.hist(known_scores, bins="auto", alpha=0.6, label="Known test")
    axis.hist(unknown_scores, bins="auto", alpha=0.6, label="OOD test")
    axis.axvline(threshold, color="black", linestyle="--", label="Calibration threshold")
    axis.set(xlabel="Energy", ylabel="Images")
    axis.legend()
    fig.tight_layout()
    fig.savefig(root / "evaluation/energy_distribution.png")
    plt.close(fig)
