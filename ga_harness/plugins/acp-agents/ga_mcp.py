"""GA's own tools served to ACP agents as a stdio MCP server.

Launched by the ACP agent (listed in session/new ``mcpServers``) as
``python ga_mcp.py --ga-root <GA dir> --cwd <workspace>``. Each tools/call runs the
matching ``GenericAgentHandler.do_<name>`` from GA's ``ga.py``, so behaviour (path
resolution, output limits, browser bridge) is exactly GA's. Transport is MCP stdio:
one JSON-RPC 2.0 message per line; stdout carries protocol only, logs go to stderr.

With ``--bridge <port>`` (token in ``GAH_BRIDGE_TOKEN``) it also serves worker-side
bridged tools (conductor tools or ``ga.tools`` plugin tools such as ``plugin_control``):
each call is one JSON line over a loopback TCP connection to that run (see
``ConductorBridge`` in main.py). ``--disable-tool`` hides and refuses disabled tools.
"""
import argparse
import json
import os
import socket
import sys
import threading

TOOLS = ('code_run', 'file_read', 'file_patch', 'file_write', 'web_scan', 'web_execute_js')
PROTOCOL = '2025-06-18'
# GA schemas let the model put code/content in its reply body; over MCP only arguments exist.
REQUIRED = {'code_run': ['script'], 'file_write': ['path', 'content'], 'file_patch': ['path', 'old_content', 'new_content'],
            'file_read': ['path'], 'web_execute_js': ['script']}
NOTE = {'code_run': ' Pass the code in the `script` argument.',
        'file_write': ' Pass the full text in the `content` argument.',
        'web_execute_js': ' Pass the JavaScript (or a .js file path) in the `script` argument.'}


class Parent:
    """The slice of GA's agent that GenericAgentHandler touches while running tools."""
    verbose = False
    task_dir = None
    intervene = extrakeyinfo = None

    class llmclient:
        class backend:
            history = []

    def get_ctx_multiplier(self):
        return 1


class Response:
    content = ''


def load(ga_root, cwd, disabled=()):
    disabled = set(disabled or ())
    ga_root = os.path.abspath(ga_root)
    if ga_root not in sys.path:
        sys.path.insert(0, ga_root)
    import ga  # noqa: E402  (GA's tool library)
    from agent_loop import StepOutcome, json_default
    schema_path = os.path.join(ga_root, 'assets', 'tools_schema.json')
    with open(schema_path, encoding='utf-8') as f:
        text = f.read()
    schema = json.loads(text if os.name == 'nt' else text.replace('powershell', 'bash'))
    tools = []
    for item in schema:
        fn = item.get('function') or {}
        name = fn.get('name')
        if name not in TOOLS or name in disabled:
            continue
        params = json.loads(json.dumps(fn.get('parameters') or {'type': 'object', 'properties': {}}))
        params.setdefault('type', 'object')
        if name in REQUIRED:
            params['required'] = REQUIRED[name]
        tools.append({'name': name, 'description': (fn.get('description') or '') + NOTE.get(name, ''),
                      'inputSchema': params})
    handler = ga.GenericAgentHandler(Parent(), None, cwd)
    handler.print = lambda *a, **k: print(*a, file=sys.stderr, **{x: y for x, y in k.items() if x != 'file'})
    return handler, tools, StepOutcome, json_default


def run_tool(handler, StepOutcome, json_default, name, args, disabled=()):
    if name in (disabled or ()):
        return f"Tool '{name}' is disabled in this harness profile.", True
    method = getattr(handler, 'do_' + name, None)
    if name not in TOOLS or method is None:
        return f'Unknown tool: {name}', True
    args = dict(args or {})
    outcome, log = None, []
    try:
        gen = method(args, Response())
        if isinstance(gen, StepOutcome):
            outcome = gen
        elif gen is not None:
            try:
                while True:
                    chunk = next(gen)
                    if isinstance(chunk, str):
                        log.append(chunk)
            except StopIteration as stop:
                outcome = stop.value
    except Exception as exc:  # report, never kill the server
        return f'{type(exc).__name__}: {exc}', True
    data = outcome.data if isinstance(outcome, StepOutcome) else outcome
    if data is None:
        data = ''.join(log).strip()
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, default=json_default)
    error = isinstance(data, dict) and data.get('status') == 'error'
    return text, error


def bridge_request(port, token, payload, timeout=None):
    """One request to the run's conductor bridge; returns the decoded reply."""
    with socket.create_connection(('127.0.0.1', port), timeout=30) as conn:
        conn.settimeout(timeout)
        conn.sendall((json.dumps({**payload, 'token': token}, ensure_ascii=False) + '\n').encode('utf-8'))
        data = b''
        while not data.endswith(b'\n'):
            chunk = conn.recv(65536)
            if not chunk:
                break
            data += chunk
    return json.loads(data.decode('utf-8') or '{}')


def bridge_tools(port, token):
    tools = []
    for item in bridge_request(port, token, {'op': 'list'}, timeout=30).get('tools') or []:
        fn = item.get('function') or item
        if fn.get('name'):
            params = fn.get('parameters') or fn.get('inputSchema') or {'type': 'object', 'properties': {}}
            if not isinstance(params, dict):
                params = {'type': 'object', 'properties': {}}
            else:
                params = dict(params)
                params.setdefault('type', 'object')
                params.setdefault('properties', {})
            tools.append({'name': fn['name'], 'description': fn.get('description') or '',
                          'inputSchema': params})
    return tools


def build_instructions(local_tools, extra_tools):
    parts = []
    local_names = [t['name'] for t in local_tools]
    if local_names:
        if set(local_names) == set(TOOLS):
            parts.append('GenericAgent (GA) tools: run code, read/patch/write files, and drive the '
                         "user's real browser (web_scan / web_execute_js). Relative paths resolve "
                         'against the workspace.')
        else:
            parts.append(f'GenericAgent (GA) tools ({", ".join(local_names)}): '
                         'relative paths resolve against the workspace.')
    conductor_names = [t['name'] for t in extra_tools if t['name'].startswith(('conductor_', 'autopilot_'))]
    plugin_names = [t['name'] for t in extra_tools if not t['name'].startswith(('conductor_', 'autopilot_'))]
    if conductor_names:
        parts.append('Conductor tools (conductor_*): delegate work to worker sessions; '
                     'see the conductor instructions in the prompt.')
    if plugin_names:
        parts.append(f'GAH worker plugin tools ({", ".join(plugin_names)}): execute inside the GAH worker; '
                     'see mode/plugin instructions in the prompt.')
    return ' '.join(parts)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--ga-root')
    ap.add_argument('--cwd', default=os.getcwd())
    ap.add_argument('--bridge', type=int)
    ap.add_argument('--disable-tool', action='append', default=[])
    opts = ap.parse_args()
    out = sys.stdout
    sys.stdout = sys.stderr  # GA prints freely; keep stdout for protocol only
    try:
        out.reconfigure(encoding='utf-8', newline='\n')
        sys.stdin.reconfigure(encoding='utf-8')
    except (AttributeError, ValueError):
        pass
    cwd = os.path.abspath(opts.cwd)
    os.makedirs(cwd, exist_ok=True)
    os.chdir(cwd)
    disabled = {name.strip() for raw in (opts.disable_tool or ()) for name in raw.split(',') if name.strip()}
    handler, local_tools, StepOutcome, json_default = (
        load(opts.ga_root, cwd, disabled) if opts.ga_root else (None, [], None, None)
    )
    token = os.environ.pop('GAH_BRIDGE_TOKEN', '')
    extra = []
    remote = set()
    if opts.bridge:
        try:
            extra = [t for t in bridge_tools(opts.bridge, token) if t['name'] not in disabled]
        except (OSError, ValueError) as exc:
            print(f'tool bridge unavailable: {exc}', file=sys.stderr)
            extra = []
        remote = {t['name'] for t in extra}
    active_local = [t for t in local_tools if t['name'] not in remote]
    tools = active_local + extra
    instructions = build_instructions(active_local, extra)
    lock = threading.Lock()
    running = []

    def send(msg):
        with lock:
            out.write(json.dumps(msg, ensure_ascii=False) + '\n')
            out.flush()

    def call(mid, params):
        name = params.get('name')
        if name in disabled:
            text, error = f"Tool '{name}' is disabled in this harness profile.", True
        elif name in remote:
            try:
                reply = bridge_request(opts.bridge, token, {'op': 'call', 'name': name,
                                                             'args': params.get('arguments') or {}})
                text, error = str(reply.get('text') or ''), not reply.get('ok')
            except (OSError, ValueError) as exc:
                text, error = f'tool bridge error: {exc}', True
        elif handler is None:
            text, error = f'Unknown tool: {name}', True
        else:
            text, error = run_tool(handler, StepOutcome, json_default, name, params.get('arguments'), disabled)
        send({'jsonrpc': '2.0', 'id': mid, 'result': {'content': [{'type': 'text', 'text': text}], 'isError': error}})

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        method, mid = msg.get('method'), msg.get('id')
        params = msg.get('params') or {}
        if method == 'notifications/cancelled':
            if handler is not None:
                handler.code_stop_signal.append(1)  # stops a running code_run
            continue
        if mid is None:
            continue  # other notifications (initialized, ...)
        if method == 'initialize':
            send({'jsonrpc': '2.0', 'id': mid, 'result': {
                'protocolVersion': params.get('protocolVersion') or PROTOCOL,
                'capabilities': {'tools': {'listChanged': False}},
                'serverInfo': {'name': 'ga-tools', 'version': '1'},
                'instructions': instructions}})
        elif method == 'tools/list':
            send({'jsonrpc': '2.0', 'id': mid, 'result': {'tools': tools}})
        elif method == 'tools/call':
            if handler is not None and params.get('name') not in remote:
                handler.code_stop_signal.clear()
            worker = threading.Thread(target=call, args=(mid, params), daemon=True)
            worker.start()
            running.append(worker)
        elif method == 'ping':
            send({'jsonrpc': '2.0', 'id': mid, 'result': {}})
        else:
            send({'jsonrpc': '2.0', 'id': mid, 'error': {'code': -32601, 'message': f'Method not found: {method}'}})
    for worker in running:  # stdin closed: finish in-flight calls before exiting
        worker.join(timeout=5)


if __name__ == '__main__':
    main()
