"""One-shot child process: restore a session's context and ask GA for the next message.

Reads one JSON object from stdin and prints one ``MARK``-prefixed JSON line. It never
runs the agent loop or writes to the session, so a prediction cannot change the chat.
"""
import json
import os
import sys

MARK = "GAH_SUGGEST "


def predict(payload):
    root = payload["ga_root"]
    # Drop this plugin's own directory: its main.py must not shadow anything GA imports.
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if os.path.abspath(p or os.getcwd()) != here]
    sys.path[:0] = [root, payload["harness_root"]]
    os.chdir(root)
    if not os.path.isfile(os.path.join(root, "frontends", "suggest.py")):
        return {"error": "unsupported"}

    import agentmain
    from ga_harness import llmconfig, model_keys
    from ga_harness.sessions import apply_effort, restore
    from ga_harness.worker import _pin_session_cache_keys
    llmconfig.ensure_mykey(root)
    model_keys.install(agentmain)
    agent = agentmain.GenericAgent()
    agent.log_path = agent.verbose = False
    agent.no_print = True

    state = payload["state"]
    hit = model_keys.find(getattr(agent, "llmclients", None), state.get("model_key"), state.get("model"))
    if hit is None:
        return {"error": "model"}
    agent.llmclient = hit[1]
    restore(agent, state)
    _pin_session_cache_keys(agent, payload["session_id"])
    apply_effort(agent)
    # restore() leaves these out; without them the request misses the prompt cache.
    backend = agent.llmclient.backend
    for name in ("system", "tools"):
        if payload.get(name) is not None:
            setattr(backend, name, payload[name])

    from frontends.suggest import suggest
    result = suggest(agent)
    text = result[0] if isinstance(result, (list, tuple)) and result else result
    return {"text": text.strip() if isinstance(text, str) else ""}


if __name__ == "__main__":
    try:
        out = predict(json.loads(sys.stdin.buffer.read().decode("utf-8")))
    except Exception as error:
        # The type only: provider errors can contain URLs or keys.
        out = {"error": type(error).__name__}
    print("\n" + MARK + json.dumps(out), flush=True)
    os._exit(0)
