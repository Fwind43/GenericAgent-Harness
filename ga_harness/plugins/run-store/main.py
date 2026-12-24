"""Frontend-neutral isolated execution service."""
from ga_harness.runs import Runs
from ga_harness.worker import recipe_for


def _plugin_control(ctx, body):
    # Resolved lazily: plugin.manager is optional and may mount after run-store.
    if not ctx.has("plugin.manager"):
        raise RuntimeError("plugin-manager is not enabled")
    return ctx.get("plugin.manager").agent_control(body)


def apply(ctx, config):
    store = ctx.get("sessions")
    service = Runs(store, ctx.get("workspaces"),
                   lambda mode=(): recipe_for(ctx, set(config.get("worker_plugins", ())) | service.extra_worker_plugins(),
                                              mode),
                   emit=ctx.emit,
                   cancel_grace=config.get("cancel_grace", 5),
                   plugin_handler=lambda body: _plugin_control(ctx, body),
                   spare=config.get("spare_worker", True))
    disposers = [
        service.register_worker_plugin("ga-artifacts"),
    ]
    store.parallel = True
    ctx.provide("runs", service)
    if service.spare:
        # Not sooner: a start that is slow already would have to share the CPU with it.
        ctx.on("frontend.ready", lambda data=None: service.spare.prepare())

    def dispose():
        for fn in reversed(disposers):
            fn()
        service.close()
        store.parallel = False

    return dispose
