"""
Inference module for phonetic embeddings.

Provides:
- ToponymEncoder: High-level encoding interface
- search_similar: Vector similarity search in ES

The ES update pipeline (extract -> compute -> push) is handled
by the update_es.py CLI module.

The public names are resolved lazily (PEP 562 module ``__getattr__``):
``phonetics.inference.encoder`` imports torch at module scope, and an eager
import here made every submodule -- including the torch-free
``backfill_embeddings index`` path, which only reads vectors and issues ES bulk
updates -- require a ~200 MB torch wheel it never uses (place#293).
``from phonetics.inference import ToponymEncoder`` still works exactly as
before; it simply loads torch at that point rather than at package import.
"""

from importlib import import_module

_LAZY = {
    'ToponymEncoder': 'phonetics.inference.encoder',
    'search_similar': 'phonetics.inference.encoder',
}

__all__ = [
    'ToponymEncoder',
    'search_similar',
]


def __getattr__(name):
    module_name = _LAZY.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module_name), name)
    globals()[name] = value  # cache: later lookups bypass __getattr__
    return value


def __dir__():
    return sorted(set(globals()) | set(__all__))
