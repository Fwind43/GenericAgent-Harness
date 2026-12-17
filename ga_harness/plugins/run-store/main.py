"""Frontend-neutral isolated execution service."""
from pathlib import Path

from ga_harness import paths
from ga_harness.jobs import JobManager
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
                   plugin_handler=lambda body: _plugin_control(ctx, body))
    jobs_root = Path(store.path).with_name("jobs") if getattr(store, "path", None) else paths.home() / "jobs"
    jobs = JobManager(jobs_root)
    disposers = [
        service.register_rpc("jobs", jobs.rpc),
        service.register_worker_plugin("ga-jobs"),
        service.register_worker_plugin("ga-artifacts"),
    ]
    store.parallel = True
    ctx.provide("runs", service)

    def dispose():
        for fn in reversed(disposers):
            fn()
        jobs.close()
        service.close()
        store.parallel = False

    return dispose
