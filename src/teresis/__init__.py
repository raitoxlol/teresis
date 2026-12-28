"""teresis: local, zero-dependency long-term memory for agents."""

__version__ = "0.9.1"

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .store import Memory, MemoryStore, RememberResult, Weights, scope_chain

__all__ = ["Memory", "MemoryStore", "RememberResult", "Weights", "scope_chain", "__version__"]


def __getattr__(name: str):
    # Native-only clients can run on Python builds without sqlite3.
    if name in __all__:
        from . import store

        value = getattr(store, name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__():
    return sorted(set(globals()).union(__all__))


def register(ctx) -> None:
    """Hermes directory-plugin entry point; normal Teresis imports stay standalone."""
    from .hermes import TeresisMemoryProvider

    ctx.register_memory_provider(TeresisMemoryProvider())
