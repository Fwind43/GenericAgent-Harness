"""Conductor event reflections, split out of the conductor plugin.

Provides ``conductor.reflect``: the :class:`Reflections` class, which the conductor
plugin instantiates with its own store, directory and lock. Behaviour is unchanged;
only the code lives here now.
"""

from .reflections import Reflections, SOURCE

__all__ = ["Reflections", "SOURCE", "apply"]


def apply(ctx, config=None):
    ctx.provide("conductor.reflect", Reflections)
