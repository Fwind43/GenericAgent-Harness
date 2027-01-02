"""Conductor event reflections, split out of the conductor plugin.

Provides ``conductor.reflect``: the :class:`Reflections` class, which the conductor
and swarm plugins each instantiate with their own store, directory and lock. The
limits come from this plugin's settings; the global one applies to each instance.
"""

from .reflections import GLOBAL_LIMIT, PER_SESSION, Reflections, SOURCE, configured

__all__ = ["Reflections", "SOURCE", "apply"]


def apply(ctx, config=None):
    config = config or {}
    ctx.provide("conductor.reflect", configured(
        config.get("per_session", PER_SESSION), config.get("global_limit", GLOBAL_LIMIT)))
