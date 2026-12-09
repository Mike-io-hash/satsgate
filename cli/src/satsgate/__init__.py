"""Umbrella command for a self-hosted satsgate paywall, and `protect` / `paid` for Python apps."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

__version__ = "0.10.0"

__all__ = ["__version__", "gate_receipts", "paid", "paid_tool", "protect"]

if TYPE_CHECKING:
    from satsgate_proxy.protect import paid, paid_tool, protect


def __getattr__(name: str) -> Any:
    # Loaded on first use, so `satsgate --version` does not import the web stack.
    if name in {"paid", "paid_tool", "protect"}:
        import importlib

        return getattr(importlib.import_module("satsgate_proxy.protect"), name)
    if name == "gate_receipts":
        from satsgate.gate import gate_receipts

        return gate_receipts
    raise AttributeError(f"module 'satsgate' has no attribute {name!r}")
