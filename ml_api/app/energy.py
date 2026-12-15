"""Energy on raw classifier logits. Higher scores indicate OOD inputs."""
import math

import numpy as np


def energy(logits, temperature=1.0):
    if not math.isfinite(temperature) or temperature <= 0:
        raise ValueError("Temperature must be finite and positive")
    logits = np.asarray(logits, dtype=np.float64)
    maximum = logits.max(axis=-1, keepdims=True)
    with np.errstate(over="ignore"):
        centered = (logits - maximum) / temperature
    scores = -maximum[..., 0] - temperature * np.log(np.exp(centered).sum(axis=-1))
    if not np.isfinite(scores).all():
        raise ValueError("Energy requires finite scores")
    return scores
