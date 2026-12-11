"""Backwards-compatible shim for NJUPT SmartClass browser replay bridge."""
from __future__ import annotations

from .providers.njupt_smartclass.replay_bridge import replay_bridge_router

__all__ = ["replay_bridge_router"]
