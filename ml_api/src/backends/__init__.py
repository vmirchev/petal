"""Backend selection without importing unused provider SDKs."""
from importlib import import_module

from .base import ExecutionBackend


def backend_for(config, allow_paid=False, *, name=None) -> ExecutionBackend:
    name = name or config.execution.backend
    module, cls = {"local": ("local", "LocalBackend"), "colab": ("colab", "ColabBackend"),
                   "modal": ("modal", "ModalBackend"), "vastai": ("vastai", "VastBackend")}[name]
    return getattr(import_module(f".{module}", __name__), cls)(config, allow_paid)
