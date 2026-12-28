"""Chat with any Agent Client Protocol (ACP) agent inside GAH sessions.

A session bound to an agent sends each user message to that agent over ACP stdio
(JSON-RPC 2.0, one message per line). The agent's ACP session id is stored per GAH
session and resumed on the next message, so the conversation lives in the agent.
"""
import hashlib
import inspect
import json
import logging
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

from ga_harness.worker import RpcError, WorkerUserError

DIRECT_RPC = 'acp-agents.direct'
POOL_RPC = 'acp-agents.pool'
# The host answers the binding lookup on a busy shared lock (big transcripts, many
# concurrent runs); a slow answer must degrade to a plain GA turn, never fail the run.
DIRECT_RPC_TIMEOUT = 30
SLUG = r'[A-Za-z0-9][A-Za-z0-9._:/\[\]@+-]{0,255}'
# "@claude fix the tests" / "@codex:gpt-5.5 review this" at the start of a user message.
MENTION = re.compile(r'\s*@([a-z0-9][a-z0-9_-]{0,31})(?::(\S+))?(?:\s+|$)', re.I)
AGENTS = {
    'claude': {'name': 'Claude Code', 'command': ['npx', '-y', '@agentclientprotocol/claude-agent-acp']},
    'codex': {'name': 'Codex', 'command': ['npx', '-y', '@agentclientprotocol/codex-acp']},
    'agy': {'name': 'Antigravity', 'command': ['agy', 'acp']},
    'opencode': {'name': 'OpenCode', 'command': ['opencode', 'acp']},
    'gemini': {'name': 'Gemini CLI', 'command': ['gemini', '--acp']},
    'kiro': {'name': 'Kiro', 'command': ['kiro-cli', 'acp']},
}
CATEGORIES = {'model': 'model', 'effort': 'thought_level'}
CATALOG_TTL = 3600

# Context handoff limits when switching between ACP agents and GAH native models (#21).
HANDOFF_MAX_TURNS = 10
HANDOFF_MAX_CHARS = 8000
HANDOFF_USER_CHARS = 1200
HANDOFF_REPLY_CHARS = 2000
HANDOFF_TOOL_OUTPUT_CHARS = 180
HANDOFF_MAX_TOOLS = 6

GA_BASE_TOOLS = ('code_run', 'file_read', 'file_patch', 'file_write', 'web_scan', 'web_execute_js')
CONDUCTOR_READONLY_GA_TOOLS = frozenset(('file_read', 'web_scan'))


# ---------------------------------------------------------------- context handoff

def is_acp_model(model):
    return isinstance(model, str) and model.startswith('acp:')


def model_matches_agent(model, agent):
    return isinstance(model, str) and (model == f'acp:{agent}' or model.startswith(f'acp:{agent}:'))


def _is_completed_assistant(msg):
    return msg.get('role') == 'assistant' and msg.get('status', 'done') == 'done'


def _clip_text(text, limit):
    text = (text or '').strip()
    if not limit or len(text) <= limit:
        return text
    return text[:limit].rstrip() + ' ... [truncated]'


def _message_digest(msg):
    raw = json.dumps(msg, ensure_ascii=False, sort_keys=True, default=str).encode('utf-8', 'surrogatepass')
    return hashlib.blake2b(raw, digest_size=8).hexdigest()


def _tool_output_summary(tool):
    name = str(tool.get('name') or 'tool').strip()[:120]
    if tool.get('ok') is False:
        status = 'failed'
    elif tool.get('status') == 'done':
        status = 'ok'
    else:
        status = str(tool.get('status') or '')
    data = tool.get('data')
    out = ''
    if isinstance(data, dict):
        for key in ('output', 'text', 'result', 'error'):
            val = data.get(key)
            if val is not None and val != '':
                out = val if isinstance(val, str) else json.dumps(val, ensure_ascii=False, default=str)
                break
        if not out:
            extra = {k: v for k, v in data.items() if k not in ('kind', 'status', 'input', 'locations') and v not in (None, '')}
            if extra:
                out = json.dumps(extra, ensure_ascii=False, default=str)
    elif isinstance(data, str):
        out = data
    elif data is not None:
        out = json.dumps(data, ensure_ascii=False, default=str)
    preview = ' '.join(out.split())
    if len(preview) > HANDOFF_TOOL_OUTPUT_CHARS:
        preview = preview[:HANDOFF_TOOL_OUTPUT_CHARS].rstrip() + '...'
    tag = f'{name} ({status})' if status else name
    return f'  - [tool] {tag}: {preview}' if preview else f'  - [tool] {tag}'


def _assistant_parts(msg):
    turns = msg.get('turns')
    if isinstance(turns, list) and turns:
        replies, tools = [], []
        for turn in turns:
            if not isinstance(turn, dict):
                continue
            reply = (turn.get('reply') or '').strip()
            if reply:
                replies.append(reply)
            for tool in turn.get('tools') or ():
                if isinstance(tool, dict):
                    tools.append(_tool_output_summary(tool))
        joined = '\n\n'.join(replies)
        if not joined and not tools:
            joined = (msg.get('text') or '').strip()
        return joined, tools
    return (msg.get('text') or '').strip(), []


def _user_text(msg):
    src = msg.get('source')
    label = f'User ({src})' if isinstance(src, str) and src and src != 'user' else 'User'
    text = (msg.get('text') or '').strip()
    atts = [str(a.get('name') or 'file') for a in (msg.get('attachments') or ()) if isinstance(a, dict)]
    if atts:
        note = '[attachments: ' + ', '.join(atts[:8]) + (f', +{len(atts) - 8}' if len(atts) > 8 else '') + ']'
        text = f'{text}\n{note}' if text else note
    return label, _clip_text(text, HANDOFF_USER_CHARS)


def format_handoff(messages, *, acp_only=False, header='Prior conversation',
                   max_turns=HANDOFF_MAX_TURNS, max_chars=HANDOFF_MAX_CHARS):
    """Render prior session messages into a compact handoff block bounded by turns and chars."""
    pairs = []
    pending_user = None
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = msg.get('role')
        if role == 'user':
            pending_user = msg
        elif role == 'assistant':
            pairs.append((pending_user, msg))
            pending_user = None

    entries = []
    for user_msg, asst_msg in pairs:
        if acp_only and not is_acp_model(asst_msg.get('model')):
            continue
        reply, tools = _assistant_parts(asst_msg)
        if not reply and not tools:
            continue
        lines = []
        if user_msg is not None:
            ulabel, utext = _user_text(user_msg)
            if utext:
                lines.append(f'{ulabel}: {utext}')
        model = (asst_msg.get('model') or '').strip()
        alabel = f'Assistant ({model})' if model else 'Assistant'
        status = asst_msg.get('status')
        suffix = f' [{status}]' if status in ('error', 'aborted', 'interrupted') else ''
        clipped_reply = _clip_text(reply, HANDOFF_REPLY_CHARS)
        lines.append(f'{alabel}{suffix}: {clipped_reply}' if clipped_reply else f'{alabel}{suffix}:')
        if tools:
            shown = tools[:HANDOFF_MAX_TOOLS]
            if len(tools) > HANDOFF_MAX_TOOLS:
                shown = [*shown, f'  - ... (+{len(tools) - HANDOFF_MAX_TOOLS} more tool calls)']
            lines.extend(shown)
        entries.append('\n'.join(lines))

    if not entries:
        return ''

    total = len(entries)
    recent = entries[-max_turns:] if max_turns and total > max_turns else entries
    kept = []
    used = 0
    for entry in reversed(recent):
        cost = len(entry) + (2 if kept else 0)
        if kept and max_chars and used + cost > max_chars:
            break
        if not kept and max_chars and len(entry) > max_chars:
            entry = entry[:max_chars].rstrip() + ' ... [truncated]'
            cost = len(entry)
        kept.append(entry)
        used += cost
    kept.reverse()

    omitted = total - len(kept)
    body = '\n\n'.join(kept)
    if omitted > 0:
        body = f'(... {omitted} earlier turn(s) omitted)\n\n' + body
    return f'[{header}]\n{body}\n[/Prior conversation]\n\n'


def _transcript_messages(sessions, sid):
    try:
        if hasattr(sessions, 'transcript'):
            record = sessions.transcript(sid)
        elif hasattr(sessions, 'get'):
            record = sessions.get(sid)
        else:
            return []
    except (ValueError, KeyError, LookupError):
        return []
    msgs = (record or {}).get('messages') or []
    return [m for m in msgs if isinstance(m, dict)]


def _split_prior(all_messages, current_run_id):
    if current_run_id:
        for i, msg in enumerate(all_messages):
            if msg.get('run_id') == current_run_id:
                return all_messages[:i], True
    if all_messages and all_messages[-1].get('role') == 'assistant' and all_messages[-1].get('status') == 'running':
        cut = len(all_messages) - 1
        if cut > 0 and all_messages[cut - 1].get('role') == 'user':
            # Same in-progress pair if run_id matches or neither has run_id.
            if all_messages[cut - 1].get('run_id') == all_messages[cut].get('run_id'):
                cut -= 1
        return all_messages[:cut], False
    return list(all_messages), False


def _watermark_start(prior, mark):
    if not mark:
        return 0
    last_count, last_run_id, last_digest = mark
    if last_run_id:
        for i in range(len(prior) - 1, -1, -1):
            if prior[i].get('run_id') == last_run_id:
                return i + 1
        return 0
    if last_count and 0 < last_count <= len(prior):
        if not last_digest or _message_digest(prior[last_count - 1]) == last_digest:
            return last_count
    return 0


def _cursor_for(prior, current_run_id, has_current):
    if has_current and current_run_id:
        return {'run_id': str(current_run_id), 'count': 0, 'digest': ''}
    if prior:
        last = prior[-1]
        rid = last.get('run_id') if isinstance(last.get('run_id'), str) else ''
        return {'run_id': rid, 'count': len(prior), 'digest': '' if rid else _message_digest(last)}
    return {'run_id': '', 'count': 0, 'digest': ''}


# ---------------------------------------------------------------- agents

def agents(config):
    table = {key: dict(value) for key, value in AGENTS.items()}
    raw = (config.get('custom_agents') or '').strip()
    if raw:
        try:
            custom = json.loads(raw)
        except ValueError as exc:
            raise ValueError('custom_agents must be a JSON object: ' + str(exc))
        if not isinstance(custom, dict):
            raise ValueError('custom_agents must be a JSON object')
        for key, value in custom.items():
            if not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}', key):
                raise ValueError(f'custom agent id {key!r}: use lowercase letters, digits, - or _')
            if value is None:
                table.pop(key, None)
                continue
            if isinstance(value, list):
                value = {'command': value}
            command = value.get('command') if isinstance(value, dict) else None
            if not (isinstance(command, list) and command and all(isinstance(p, str) and p for p in command)):
                raise ValueError(f'custom agent {key!r}: "command" must be a non-empty list of strings')
            env = value.get('env') or {}
            if not isinstance(env, dict):
                raise ValueError(f'custom agent {key!r}: "env" must be an object')
            table[key] = {'name': str(value.get('name') or key), 'command': command,
                          'env': {str(k): str(v) for k, v in env.items()}}
    return table


def resolve(spec):
    """Return argv with the executable resolved, or None when it is not installed."""
    head = os.path.expanduser(spec['command'][0])
    path = head if os.path.isabs(head) and os.path.isfile(head) else shutil.which(head)
    if not path and head == 'agy' and os.name == 'nt' and os.getenv('LOCALAPPDATA'):
        candidate = Path(os.environ['LOCALAPPDATA']) / 'agy/bin/agy.exe'
        path = str(candidate) if candidate.is_file() else None
    return [path, *spec['command'][1:]] if path else None


PROMPT_MODELS = 24  # per-agent cap in the conductor prompt; conductor_models lists them all


def options_file():
    """The model/effort options cache shared by the picker and the conductor."""
    return Path(tempfile.gettempdir()) / 'gah-acp-options.json'


def cached_models(key):
    """Model ids an agent offered when last probed (picker options cache), or [].
    Never probes: a stale list is still the best hint for naming acp:<agent>:<model>."""
    try:
        hit = json.loads(options_file().read_text('utf-8')).get(key) or {}
        options = ((hit.get('data') or {}).get('model') or {}).get('options') or []
        return [str(opt['value']) for opt in options if isinstance(opt, dict) and opt.get('value')]
    except (OSError, ValueError, AttributeError, TypeError):
        return []


def agent_list(config):
    return [{'id': key, 'name': spec['name'], 'available': resolve(spec) is not None,
             'command': ' '.join(spec['command']), 'models': cached_models(key)}
            for key, spec in agents(config).items()]


# ---------------------------------------------------------------- ACP client

def stop_tree(proc):
    if proc.poll() is not None:
        return
    if os.name == 'nt':
        try:
            taskkill = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/taskkill.exe'
            subprocess.run([str(taskkill), '/PID', str(proc.pid), '/T', '/F'], capture_output=True,
                           timeout=4, creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    if proc.poll() is None:
        proc.kill()


_SECRET_PATTERNS = (
    (re.compile(r'\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{6,}', re.I), r'\1 [redacted]'),
    (re.compile(r'\b(?:sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{10,}|AIza[A-Za-z0-9_-]{16,})'), '[redacted]'),
    (re.compile(r'\b(api[_-]?key|token|secret|password|authorization)\s*([:=])\s*[^\s,;}\]]+', re.I), r'\1\2[redacted]'),
    (re.compile(r'(https?://)([^/\s:@]+):([^/\s@]+)@', re.I), r'\1[redacted]@'),
    (re.compile(r'([?&](?:api[_-]?key|key|token|secret|password)=)[^&\s]+', re.I), r'\1[redacted]'),
)


def _sanitize_user_detail(text, limit=240):
    """Sanitize third-party ACP error text before surfacing it to the UI/run record."""
    cleaned = ' '.join(''.join(ch if ch.isprintable() else ' ' for ch in str(text or '')).split())
    for pat, repl in _SECRET_PATTERNS:
        cleaned = pat.sub(repl, cleaned)
    if len(cleaned) > limit:
        cleaned = cleaned[:limit].rstrip() + '...'
    return cleaned


# Longest silence tolerated while a tool call is unfinished, so a lost final status
# cannot hold a turn forever.
TOOL_SILENCE_LIMIT = 6 * 3600
# Antigravity's subagent launcher completes at once while the subagent keeps working, and
# the subagent's own tool calls arrive as "<conversation uuid>:<call id>" (#41).
SUBAGENT_LAUNCH = re.compile(r'(?:Run\s+)?invoke_subagent', re.I)
SUBAGENT_CALL = re.compile(r'([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}):.+', re.I | re.S)


class AcpError(RuntimeError):
    def __init__(self, message, *, user_message=None):
        super().__init__(message)
        self.user_message = user_message


class Acp:
    """Minimal ACP client: one agent process, synchronous requests, callbacks for updates."""

    def __init__(self, spec, cwd, timeout=1800, stopped=lambda: False, on_update=None,
                 permission='allow', is_busy=None, leased=None):
        argv = resolve(spec) if leased is None else None
        if leased is None and not argv:
            missing = (f'找不到 {spec["command"][0]}：请安装 {spec["name"]} 并登录，'
                       '或在 ACP 插件设置 custom_agents 中指定命令绝对路径。')
            raise AcpError(missing, user_message=missing)
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GAH_')}
        env.update(spec.get('env') or {})
        self.timeout = timeout
        self.stopped = stopped
        self.on_update = on_update
        self.permission = permission
        self.is_busy = is_busy
        self.session = None
        self.mute = False
        self.serial = 0
        self.stderr = []
        self.caps = {}
        self.leased = leased  # a pool.PooledProcess: the host owns the process (see pool.py)
        if leased is not None:
            self.proc, self.stderr = leased, leased.log
        else:
            self.proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, start_new_session=os.name != 'nt',
                                         creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        from queue import Queue
        self.inbox = Queue()
        threading.Thread(target=self._read, daemon=True, name='acp-read').start()
        threading.Thread(target=self._drain, daemon=True, name='acp-stderr').start()

    def _control_timeout(self, cap=180):
        return min(self.timeout, cap) if self.timeout and self.timeout > 0 else cap

    def _read(self):
        try:
            for line in self.proc.stdout:
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue  # some agents log to stdout
                if isinstance(msg, dict):
                    self.inbox.put(msg)
        except (OSError, ValueError):
            pass
        finally:
            self.inbox.put(None)

    def _drain(self):
        try:
            for line in self.proc.stderr:
                self.stderr.append(line.decode('utf-8', 'replace').rstrip())
                del self.stderr[:-20]
        except (OSError, ValueError):
            pass

    def send(self, **fields):
        try:
            self.proc.stdin.write((json.dumps({'jsonrpc': '2.0', **fields}) + '\n').encode())
            self.proc.stdin.flush()
        except (OSError, ValueError) as exc:
            raise AcpError('agent stdin closed: ' + str(exc) + self.tail(),
                           user_message='agent process closed stdin unexpectedly')

    def tail(self):
        lines = [line for line in self.stderr if line.strip()][-3:]
        return ('\n' + '\n'.join(lines)) if lines else ''

    def request(self, method, params, timeout=None):
        from queue import Empty
        self.serial += 1
        serial = self.serial
        self.send(id=serial, method=method, params=params)
        limit = self.timeout if timeout is None else timeout
        deadline = (time.monotonic() + limit) if limit and limit > 0 else None
        cancelled = False
        # Tool calls without a terminal status: an agent waiting on its own background
        # command sends nothing until that command ends (#39).
        running, heard = set(), time.monotonic()
        # Subagents started during this prompt. Their thinking is not forwarded and nothing
        # reports their end, so they count as pending until the prompt returns (#41).
        subagents = set()
        while True:
            if self.stopped() and not cancelled:
                cancelled = True
                if self.session and method == 'session/prompt':
                    self.send(method='session/cancel', params={'sessionId': self.session})
                    deadline = time.monotonic() + 10
                else:
                    raise AcpError('canceled', user_message='canceled')
            if not cancelled and deadline is not None and (
                    (self.is_busy and self.is_busy())
                    or ((running or subagents) and time.monotonic() - heard < TOOL_SILENCE_LIMIT)):
                deadline = time.monotonic() + limit
            if deadline is not None and time.monotonic() >= deadline:
                if cancelled:
                    raise AcpError('canceled', user_message='canceled')
                if self.session and method == 'session/prompt':
                    try:
                        self.send(method='session/cancel', params={'sessionId': self.session})
                    except AcpError:
                        pass
                base = f'{method} timed out after {limit}s without progress'
                user_msg = (f'{base}; send a message to continue, or raise timeout in ACP plugin settings'
                            if method == 'session/prompt' else base)
                raise AcpError(base + self.tail(), user_message=user_msg)
            try:
                msg = self.inbox.get(timeout=.15)
            except Empty:
                continue
            if msg is None:
                self.inbox.put(None)
                base = f'agent exited during {method} (code {self.proc.poll()})'
                raise AcpError(base + self.tail(), user_message=base)
            op = msg.get('method')
            if not op:
                if msg.get('id') == serial:
                    if 'error' in msg:
                        err = msg['error'] or {}
                        detail = str(err.get('message') or err)
                        data = err.get('data')
                        if data:
                            detail += ' ' + (data if isinstance(data, str) else json.dumps(data, ensure_ascii=False))
                        safe_detail = _sanitize_user_detail(detail)
                        raise AcpError(f'{method}: {detail}',
                                       user_message=f'{method}: {safe_detail}' if safe_detail else f'{method} failed')
                    return msg.get('result') or {}
                continue
            body = msg.get('params') or {}
            if not cancelled and deadline is not None:
                deadline = time.monotonic() + limit
            heard = time.monotonic()
            if op == 'session/update':
                update = body.get('update') or {}
                if (body.get('sessionId') == self.session
                        and update.get('sessionUpdate') in ('tool_call', 'tool_call_update')):
                    status, tid = update.get('status'), update.get('toolCallId')
                    if status in Turn.DONE:
                        running.discard(tid)
                    elif status or update['sessionUpdate'] == 'tool_call':
                        running.add(tid)
                    child = SUBAGENT_CALL.fullmatch(str(tid or ''))
                    if child:
                        subagents.add(child.group(1))
                    elif status == 'failed':
                        subagents.discard(tid)
                    elif SUBAGENT_LAUNCH.fullmatch(str(update.get('title') or '').strip()):
                        subagents.add(tid)
                if not self.mute and self.on_update and body.get('sessionId') == self.session:
                    self.on_update(body.get('update') or {})
            elif op == 'session/request_permission' and 'id' in msg:
                self.send(id=msg['id'], result={'outcome': self.decide(body)})
            elif 'id' in msg:
                self.send(id=msg['id'], error={'code': -32601, 'message': 'Method not supported: ' + op})

    def decide(self, body):
        options = body.get('options') or []
        if self.stopped():
            return {'outcome': 'cancelled'}
        kinds = ('allow_once', 'allow_always') if self.permission == 'allow' else ('reject_once', 'reject_always')
        for kind in kinds:
            choice = next((o for o in options if o.get('kind') == kind), None)
            if choice:
                return {'outcome': 'selected', 'optionId': choice['optionId']}
        return {'outcome': 'cancelled'}

    def initialize(self):
        result = self.request('initialize', {
            'protocolVersion': 1,
            'clientCapabilities': {'fs': {'readTextFile': False, 'writeTextFile': False}, 'terminal': False},
            'clientInfo': {'name': 'ga-harness', 'title': 'GA Harness', 'version': '0'},
        }, timeout=self._control_timeout(180))
        self.caps = result.get('agentCapabilities') or {}
        return result

    def open(self, cwd, session_id=None, mcp_servers=None):
        """Resume/load session_id when supported, else create a new session. Returns (result, resumed)."""
        params = {'cwd': cwd, 'mcpServers': list(mcp_servers or [])}
        ctrl = self._control_timeout(180)
        if session_id:
            try:
                if 'resume' in (self.caps.get('sessionCapabilities') or {}):
                    self.session = session_id
                    return self.request('session/resume', {'sessionId': session_id, **params}, timeout=ctrl), True
                if self.caps.get('loadSession'):
                    self.session, self.mute = session_id, True  # load replays history; don't echo it
                    try:
                        return self.request('session/load', {'sessionId': session_id, **params}, timeout=ctrl), True
                    finally:
                        self.mute = False
            except AcpError as exc:
                if str(exc) == 'canceled' or self.proc.poll() is not None:
                    raise
            self.session = None
        result = self.request('session/new', params, timeout=ctrl)
        self.session = result.get('sessionId')
        if not self.session:
            raise AcpError('session/new returned no sessionId',
                           user_message='session/new returned no sessionId')
        return result, False

    def close(self):
        if self.leased is not None:
            self.leased.close()  # without a release before it, the host stops the process
            return
        try:
            self.proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            stop_tree(self.proc)


def options_of(result):
    """Normalize session config to {'model': {...}, 'effort': {...}}."""
    found = {}
    for item in result.get('configOptions') or []:
        if not isinstance(item, dict) or item.get('type', 'select') != 'select':
            continue
        for name, category in CATEGORIES.items():
            if item.get('category') == category and name not in found:
                values = []
                for opt in item.get('options') or []:
                    for entry in (opt.get('options') or [opt]):  # grouped selects
                        if isinstance(entry, dict) and 'value' in entry:
                            values.append({'value': str(entry['value']),
                                           'name': str(entry.get('name') or entry['value'])})
                found[name] = {'id': item.get('id'), 'current': str(item.get('currentValue') or ''),
                               'options': values, 'label': item.get('name') or name}
    models = result.get('models')
    if 'model' not in found and isinstance(models, dict) and models.get('availableModels'):
        found['model'] = {'id': None, 'current': str(models.get('currentModelId') or ''), 'label': 'Model',
                          'options': [{'value': str(m.get('modelId')), 'name': str(m.get('name') or m.get('modelId'))}
                                      for m in models['availableModels'] if m.get('modelId')]}
    return found


def apply_choice(client, found, name, value):
    if not value:
        return
    entry = found.get(name)
    if not entry or entry['current'] == value:
        return  # the agent doesn't expose this option, or it is already set
    try:
        if entry['id'] is None:
            client.request('session/set_model', {'sessionId': client.session, 'modelId': value}, timeout=60)
        else:
            client.request('session/set_config_option',
                           {'sessionId': client.session, 'configId': entry['id'], 'value': value}, timeout=60)
    except AcpError as exc:
        if str(exc) == 'canceled':
            raise
        kind = '模型' if name == 'model' else '思考强度'
        safe = exc.user_message or _sanitize_user_detail(str(exc))
        raise AcpError(f'无法设置{kind} {value}: {exc}',
                       user_message=f'无法设置{kind} {value}: {safe}')


def effort_label(found, value):
    """The agent's display name for effort ``value`` (e.g. 'High'), else ``value`` itself."""
    for opt in (found.get('effort') or {}).get('options') or []:
        if value and opt['value'] == value:
            return opt['name']
    return value or None


# ---------------------------------------------------------------- catalog (web host)

def catalog(config):
    cache = {}
    lock = threading.Lock()
    disk = options_file()
    try:
        cache.update(json.loads(disk.read_text('utf-8')))
    except (OSError, ValueError):
        pass

    def fetch(key):
        spec = agents(config).get(key)
        if not spec:
            raise ValueError('Unknown agent ' + key)
        cwd = tempfile.mkdtemp(prefix='gah-acp-probe-')
        client = None
        try:
            client = Acp(spec, cwd, timeout=120)
            client.initialize()
            result, _ = client.open(cwd)
            return options_of(result)
        finally:
            if client:
                stop_tree(client.proc)
            shutil.rmtree(cwd, ignore_errors=True)

    def route(request):
        key = request['query'].get('agent') or ''
        refresh = request['query'].get('refresh') in ('1', 'true')
        with lock:
            hit = cache.get(key)
        if hit and not refresh and time.time() - hit['at'] < CATALOG_TTL:
            return hit['data']
        try:
            data = fetch(key)
        except (OSError, ValueError, AcpError) as exc:
            if hit:
                return {**hit['data'], 'stale': str(exc)}
            return 502, {'error': str(exc)}
        with lock:
            cache[key] = {'at': time.time(), 'data': data}
            try:
                disk.write_text(json.dumps(cache), 'utf-8')
            except OSError:
                pass
        return data

    return route


# ---------------------------------------------------------------- binding store (web host)

def _session_preset(sessions, sid):
    """Resolve the active preset for ``sid`` with ``{data_dir}`` expanded."""
    from ga_harness import presets as preset_mod
    preset_id = None
    try:
        if hasattr(sessions, 'state_of'):
            state = sessions.state_of(sid) or {}
        elif hasattr(sessions, 'get'):
            state = (sessions.get(sid, light=True) or {}).get('state') or {}
        else:
            state = {}
        preset_id = state.get('preset')
    except (ValueError, KeyError, LookupError):
        preset_id = None
    preset = preset_mod.get(preset_id)
    pid = preset['id'] if preset else (str(preset_id) if preset_id else preset_mod.STANDARD)
    name = (preset or {}).get('name') or pid
    prompt = preset_mod.expand_prompt(preset) if preset else ''
    disable_tools = list((preset or {}).get('disable_tools') or ())
    digest = hashlib.blake2b(prompt.encode('utf-8', 'surrogatepass'), digest_size=8).hexdigest() if prompt else ''
    return {
        'id': pid,
        'name': name,
        'prompt': prompt,
        'disable_tools': disable_tools,
        'digest': digest,
    }


def _preset_brief(sessions, sid):
    info = _session_preset(sessions, sid)
    return {'id': info['id'], 'name': info['name'], 'disable_tools': info['disable_tools']}


def idle_ttl(config):
    """Seconds an idle agent process is kept for the next message; 0 = one process per message."""
    raw = config.get('idle_ttl')
    return 600 if raw in (None, '') else max(0, min(int(raw), 86400))


def pool_module():
    """The sibling pool.py (plugins are loaded by path, not as packages)."""
    import importlib.util
    name = 'gah_acp_agents_pool'
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent / 'pool.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        sys.modules[name] = module
    return sys.modules[name]


def direct_store(runs, sessions, config, on_agent=None):
    import sqlite3
    from contextlib import closing

    path = sessions.path.with_name(sessions.path.name + '.acp.sqlite3')

    def connect():
        return sqlite3.connect(path, timeout=5)

    with runs.lock, closing(connect()) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS direct (sid TEXT PRIMARY KEY, agent TEXT, '
                   'acp_agent TEXT, acp_session TEXT, model TEXT, effort TEXT)')
        # One-off "@agent" messages keep their own agent conversation per (session, agent).
        db.execute('CREATE TABLE IF NOT EXISTS mention (sid TEXT, agent TEXT, acp_session TEXT, '
                   'PRIMARY KEY (sid, agent))')
        # Per-target context handoff watermark so each missed slice is injected at most once
        # across restarts (#21). Targets: "ga" or "acp:<agent>:<acp_session>".
        db.execute('CREATE TABLE IF NOT EXISTS handoff (sid TEXT NOT NULL, target TEXT NOT NULL, '
                   'last_count INTEGER NOT NULL DEFAULT 0, last_run_id TEXT NOT NULL DEFAULT "", '
                   'last_digest TEXT NOT NULL DEFAULT "", PRIMARY KEY (sid, target))')
        # Per-target preset state so mode prompts are injected once per ACP session and
        # re-synced when switching presets mid-session (#24).
        db.execute('CREATE TABLE IF NOT EXISTS preset_state (sid TEXT NOT NULL, target TEXT NOT NULL, '
                   'preset_id TEXT NOT NULL DEFAULT "", prompt_digest TEXT NOT NULL DEFAULT "", '
                   'PRIMARY KEY (sid, target))')

    def read_mark(sid, target):
        with closing(connect()) as db:
            return db.execute(
                'SELECT last_count, last_run_id, last_digest FROM handoff WHERE sid=? AND target=?',
                (sid, target),
            ).fetchone()

    def write_mark(sid, target, cursor):
        if not isinstance(target, str) or not target or len(target) > 600 or not isinstance(cursor, dict):
            raise ValueError('Invalid handoff ack')
        count = int(cursor.get('count') or 0)
        run_id = str(cursor.get('run_id') or '')[:128]
        digest = str(cursor.get('digest') or '')[:64]
        with closing(connect()) as db, db:
            db.execute(
                'INSERT OR REPLACE INTO handoff(sid,target,last_count,last_run_id,last_digest) '
                'VALUES(?,?,?,?,?)',
                (sid, target, count, run_id, digest),
            )

    def read_preset_mark(sid, target):
        with closing(connect()) as db:
            return db.execute(
                'SELECT preset_id, prompt_digest FROM preset_state WHERE sid=? AND target=?',
                (sid, target),
            ).fetchone()

    def write_preset_mark(sid, target, pack):
        if not isinstance(target, str) or not target or len(target) > 600 or not isinstance(pack, dict):
            raise ValueError('Invalid preset ack')
        pid = str(pack.get('id') or '')[:128]
        digest = str(pack.get('digest') or '')[:64]
        with closing(connect()) as db, db:
            db.execute(
                'INSERT OR REPLACE INTO preset_state(sid,target,preset_id,prompt_digest) '
                'VALUES(?,?,?,?)',
                (sid, target, pid, digest),
            )

    def acp_preset(sid, agent, acp_session, *, resumed):
        info = _session_preset(sessions, sid)
        target = f'acp:{agent}:{acp_session}'
        prev = read_preset_mark(sid, target) if resumed else None
        prev_id, prev_digest = prev if prev else ('', '')
        cur_id, cur_digest = info['id'], info['digest']
        has_prompt = bool(info['prompt'].strip())
        if not resumed or prev is None:
            action = 'apply' if has_prompt else 'none'
        elif prev_id == cur_id and prev_digest == cur_digest:
            action = 'none'
        elif has_prompt:
            action = 'switch'
        else:
            action = 'reset'
        need_ack = (prev is None) or (prev_id != cur_id) or (prev_digest != cur_digest)
        return {
            'id': cur_id,
            'name': info['name'],
            'prompt': info['prompt'] if action in ('apply', 'switch') else '',
            'disable_tools': info['disable_tools'],
            'action': action,
            'previous_id': prev_id,
            'target': target,
            'ack': {'target': target, 'id': cur_id, 'digest': cur_digest} if need_ack else None,
        }

    def ga_handoff(sid, current_run_id):
        all_msgs = _transcript_messages(sessions, sid)
        prior, has_current = _split_prior(all_msgs, current_run_id)
        if not prior:
            return None
        last_ga = 0
        for i in range(len(prior) - 1, -1, -1):
            if _is_completed_assistant(prior[i]) and not is_acp_model(prior[i].get('model')):
                last_ga = i + 1
                break
        mark_start = _watermark_start(prior, read_mark(sid, 'ga'))
        tail = prior[max(last_ga, mark_start):]
        text = format_handoff(
            tail, acp_only=True,
            header='Prior conversation from ACP agent(s) in this session — continue seamlessly from here',
        )
        if not text:
            return None
        return {'target': 'ga', 'text': text, 'cursor': _cursor_for(prior, current_run_id, has_current)}

    def acp_handoff(sid, current_run_id, agent, acp_session, *, resumed, resume_failed):
        target = f'acp:{agent}:{acp_session}'
        all_msgs = _transcript_messages(sessions, sid)
        prior, has_current = _split_prior(all_msgs, current_run_id)
        cursor = _cursor_for(prior, current_run_id, has_current)
        if not prior:
            return {'target': target, 'text': '', 'cursor': cursor}
        if not resumed:
            start = 0
            if resume_failed:
                header = ('Note: the previous agent session could not be resumed; this is a fresh session. '
                          'Below is a summary of recent conversation in this GAH session')
            else:
                header = 'Prior conversation in this GAH session before switching to this agent — continue seamlessly from here'
        else:
            last_agent = 0
            for i in range(len(prior) - 1, -1, -1):
                if _is_completed_assistant(prior[i]) and model_matches_agent(prior[i].get('model'), agent):
                    last_agent = i + 1
                    break
            mark_start = _watermark_start(prior, read_mark(sid, target))
            start = max(last_agent, mark_start)
            header = 'Conversation in this GAH session since your last reply — continue seamlessly from here'
        text = format_handoff(prior[start:], acp_only=False, header=header)
        return {'target': target, 'text': text, 'cursor': cursor}

    def read(sid):
        with closing(connect()) as db:
            row = db.execute('SELECT agent, acp_agent, acp_session, model, effort FROM direct WHERE sid=?',
                             (sid,)).fetchone()
        agent, acp_agent, acp_session, model, effort = row or (None,) * 5
        return {'agent': agent or '', 'enabled': bool(agent),
                'acp_session': acp_session if acp_agent and acp_agent == agent else None,
                'model': model or '', 'effort': effort or '',
                'default_agent': config.get('default_agent') or 'claude'}

    def rpc(body, call):
        body = body if isinstance(body, dict) else {}
        sid = call.session_id
        run_id = getattr(call, 'run_id', '') or ''
        if 'handoff_ack' in body or 'preset_ack' in body:
            if 'handoff_ack' in body:
                ack = body['handoff_ack'] or {}
                write_mark(sid, ack.get('target'), ack.get('cursor'))
            if 'preset_ack' in body:
                pack = body['preset_ack'] or {}
                write_preset_mark(sid, pack.get('target'), pack)
            return {'ok': True}
        mention = body.get('mention')
        bound = read(sid)
        if mention and mention != bound['agent']:
            if mention not in agents(config):
                raise ValueError('Unknown agent ' + str(mention))
            with closing(connect()) as db, db:
                if 'acp_session' in body:
                    value = body['acp_session']
                    if not isinstance(value, str) or not value or len(value) > 512:
                        raise ValueError('Invalid ACP session ID')
                    db.execute('INSERT OR REPLACE INTO mention(sid,agent,acp_session) VALUES(?,?,?)',
                               (sid, mention, value))
                row = db.execute('SELECT acp_session FROM mention WHERE sid=? AND agent=?',
                                 (sid, mention)).fetchone()
            out = {'agent': mention, 'enabled': True, 'mention': True,
                   'acp_session': row[0] if row else None, 'model': '', 'effort': ''}
            req_handoff = body.get('handoff')
            if isinstance(req_handoff, dict) and req_handoff.get('acp_session'):
                acp_sid = str(req_handoff['acp_session'])
                resumed = bool(req_handoff.get('resumed'))
                out['handoff'] = acp_handoff(
                    sid, run_id, mention, acp_sid,
                    resumed=resumed,
                    resume_failed=bool(req_handoff.get('resume_failed')),
                )
                out['preset'] = acp_preset(sid, mention, acp_sid, resumed=resumed)
            else:
                out['preset'] = _preset_brief(sessions, sid)
            return out
        if 'acp_session' in body:
            value = body['acp_session']
            if not isinstance(value, str) or not value or len(value) > 512:
                raise ValueError('Invalid ACP session ID')
            with closing(connect()) as db, db:
                db.execute('UPDATE direct SET acp_session=?, acp_agent=agent WHERE sid=? AND agent IS NOT NULL',
                           (value, sid))
            bound = read(sid)
        req_handoff = body.get('handoff')
        if isinstance(req_handoff, dict) and req_handoff.get('acp_session'):
            agent_id = str(req_handoff.get('agent') or bound.get('agent') or '')
            if agent_id:
                acp_sid = str(req_handoff['acp_session'])
                resumed = bool(req_handoff.get('resumed'))
                bound['handoff'] = acp_handoff(
                    sid, run_id, agent_id, acp_sid,
                    resumed=resumed,
                    resume_failed=bool(req_handoff.get('resume_failed')),
                )
                bound['preset'] = acp_preset(sid, agent_id, acp_sid, resumed=resumed)
        elif not bound['enabled']:
            bound['handoff'] = ga_handoff(sid, run_id)
        else:
            bound['preset'] = _preset_brief(sessions, sid)
        return bound

    def route(request):
        body = request['body'] if request['method'] == 'POST' else request['query']
        sid = body.get('session_id')
        if not isinstance(sid, str) or not sid:
            return 400, {'error': 'session_id required'}
        try:
            sessions.get(sid, light=True)
        except ValueError:
            return 404, {'error': 'Unknown session'}
        if request['method'] == 'POST':
            changes = {k: body[k] for k in ('agent', 'model', 'effort') if k in body}
            if not changes:
                return 400, {'error': 'agent, model or effort required'}
            try:
                return bind(sid, **changes)
            except LookupError as exc:
                return 409, {'error': str(exc)}
            except ValueError as exc:
                return 400, {'error': str(exc)}
        return read(sid)

    def bind(sid, **changes):
        """Bind/unbind a GAH session to an agent (agent='' unbinds) and set its model/effort.
        Shared by the picker route and the 'acp.agents' service used by the conductor."""
        for key, value in changes.items():
            if key not in ('agent', 'model', 'effort'):
                raise ValueError('unknown field ' + key)
            if value is None:
                changes[key] = value = ''
            if not isinstance(value, str) or (value and not re.fullmatch(SLUG, value)):
                raise ValueError(f'{key} must be an identifier, or empty')
        if changes.get('agent') and changes['agent'] not in agents(config):
            raise ValueError('Unknown agent ' + changes['agent'])
        with runs.lock:
            if runs.active_for(sid):
                raise LookupError('Wait for the current run to finish.')
            with closing(connect()) as db, db:
                db.execute('INSERT OR IGNORE INTO direct(sid) VALUES(?)', (sid,))
                if 'agent' in changes:
                    old = db.execute('SELECT agent FROM direct WHERE sid=?', (sid,)).fetchone()[0]
                    if changes['agent'] and old != changes['agent']:
                        # Model/effort values are agent-specific. The ACP session is keyed to
                        # acp_agent, so switching agents starts a fresh agent session.
                        db.execute('UPDATE direct SET model=NULL, effort=NULL WHERE sid=?', (sid,))
                    db.execute('UPDATE direct SET agent=? WHERE sid=?', (changes['agent'] or None, sid))
                for key in ('model', 'effort'):
                    if key in changes:
                        db.execute(f'UPDATE direct SET {key}=? WHERE sid=?', (changes[key] or None, sid))
        if on_agent is not None and 'agent' in changes:
            on_agent(sid, changes['agent'])
        return read(sid)

    return rpc, route, bind, read


def mount_web(ctx, config):
    runs, sessions = ctx.get('runs'), ctx.get('sessions')
    ttl, pool = idle_ttl(config), None
    if ttl:
        pool = pool_module().AgentPool(stop_tree, ttl=ttl, exists=sessions.exists)
        ctx.scope.add(pool.close)
        ctx.scope.add(runs.register_rpc(POOL_RPC, lambda body, call: pool.lease(
            call.session_id, body['agent'], fingerprint=body['fingerprint'], argv=body['argv'], cwd=body['cwd'],
            env=body.get('env'), session=body.get('session'), choice=body.get('choice'),
            bridge=body.get('bridge'))))
    direct_rpc, route, bind, read = direct_store(runs, sessions, config, on_agent=pool.retain if pool else None)
    ctx.scope.add(runs.register_rpc(DIRECT_RPC, direct_rpc))
    # Other plugins (the conductor) bind sessions to agents through this service:
    # list() -> [{key, name, ...}], bind(sid, agent=, model=, effort=), binding(sid).
    ctx.provide('acp.agents', {'list': lambda: agent_list(config), 'bind': bind, 'binding': read})
    here = Path(__file__).resolve().parent

    def listing(request):
        try:
            return {'items': agent_list(config), 'default': config.get('default_agent') or 'claude'}
        except ValueError as exc:
            return 400, {'error': str(exc)}

    ctx.scope.add(ctx.get('web.host').register(
        'acp-agents', script=here / 'client.js', style=here / 'client.css',
        routes={('GET', 'direct'): route, ('POST', 'direct'): route,
                ('GET', 'agents'): listing, ('GET', 'options'): catalog(config)}))


# ---------------------------------------------------------------- run (worker)

def content_text(content):
    """Flatten ACP content (block, list of tool content, diff...) to display text."""
    if content is None:
        return ''
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return '\n'.join(filter(None, (content_text(c) for c in content)))
    if not isinstance(content, dict):
        return str(content)
    kind = content.get('type')
    if kind == 'content':
        return content_text(content.get('content'))
    if kind == 'text':
        return content.get('text') or ''
    if kind == 'diff':
        return (f"diff {content.get('path', '')}\n--- old\n{content.get('oldText') or ''}\n"
                f"+++ new\n{content.get('newText') or ''}")
    if kind in ('resource_link', 'resource'):
        res = content.get('resource') or content
        return res.get('text') or res.get('uri') or ''
    if kind == 'terminal':
        return '[terminal ' + str(content.get('terminalId', '')) + ']'
    return json.dumps(content, ensure_ascii=False)[:4000]


_EXCLUSIVE_CACHE_AGENTS = frozenset({'agy', 'claude'})


def _nonneg_int(value):
    try:
        n = int(value)
    except (TypeError, ValueError):
        return 0
    return n if n > 0 else 0


def normalize_usage(usage, agent=''):
    """Convert ACP PromptResponse.usage into GAH's canonical {input, output, cache_read, cache_write}.

    GAH follows GA's convention (see ga-usage): ``input`` is total input tokens *including*
    cached tokens so ``cache_read / input`` stays a 0-100% hit rate. ACP agents mirror their
    provider: Antigravity (agy) and Claude Code (claude) report ``inputTokens`` excluding cache
    counters, while Codex (OpenAI) reports ``inputTokens`` already inclusive.
    """
    if not isinstance(usage, dict) or not usage:
        return None
    raw_in = _nonneg_int(usage.get('inputTokens'))
    out = _nonneg_int(usage.get('outputTokens'))
    cr = _nonneg_int(usage.get('cachedReadTokens'))
    cw = _nonneg_int(usage.get('cachedWriteTokens'))
    thought = _nonneg_int(usage.get('thoughtTokens'))
    total = _nonneg_int(usage.get('totalTokens'))
    cache = cr + cw
    excludes_cache = False
    if cache > 0:
        if agent in _EXCLUSIVE_CACHE_AGENTS or raw_in < cache:
            excludes_cache = True
        elif total > 0:
            inc_gap = min(abs(total - (raw_in + out)), abs(total - (raw_in + out + thought)))
            exc_gap = min(abs(total - (raw_in + cache + out)), abs(total - (raw_in + cache + out + thought)))
            excludes_cache = exc_gap < inc_gap
    total_in = raw_in + cache if excludes_cache else raw_in
    if not (total_in or out or cr or cw):
        return None
    return {'input': total_in, 'output': out, 'cache_read': cr, 'cache_write': cw}


def _merge_acp_usage(base, extra):
    if not isinstance(extra, dict) or not extra:
        return base
    if not isinstance(base, dict) or not base:
        return dict(extra)
    merged = dict(base)
    for k in ('inputTokens', 'outputTokens', 'cachedReadTokens', 'cachedWriteTokens', 'thoughtTokens', 'totalTokens'):
        if k in base or k in extra:
            merged[k] = _nonneg_int(base.get(k)) + _nonneg_int(extra.get(k))
    return merged


class Turn:
    """Translate ACP session updates into GAH turn/tool/delta events."""

    DONE = ('completed', 'failed')

    def __init__(self, ctx, label, agent=''):
        self.ctx = ctx
        self.label = label
        self.agent = agent
        self.turn = 1
        self.text = []
        self.thinking = []
        self.tools = {}
        self.order = []
        self.open_tools = set()
        self.turn_has_tools = False
        self.started = time.monotonic()
        self.first = None
        # Track non-tool wall intervals per turn so llm.seconds never double-counts tool.seconds.
        self.llm_phase_start = self.started
        self.turn_llm_seconds = 0.0
        self.turn_ttft = None
        self.turn_ttft_known = True

    def emit(self, event, /, **data):
        self.ctx.emit(event, {'turn': self.turn, **data})

    def start(self):
        self.emit('turn.start')
        self.llm_started()
        self.emit('assistant.text', summary='', reply='')

    def llm_started(self):
        """Let the UI count this step's time live, including an agent cold start (#42)."""
        waited = 0.0 if self.llm_phase_start is None else max(0.0, time.monotonic() - self.llm_phase_start)
        self.emit('llm.start', started=round(time.time() - waited, 3))

    @staticmethod
    def summary(thinking):
        # ACP agents write no <summary>; synthesise it like GA core (first thinking line, clipped
        # to 60 chars + '...') so the host uses it as the step title only. Without thinking the
        # host falls back to the reply's first line or the tool names. The model is in the header.
        line = thinking.strip().split('\n', 1)[0].strip()
        return line[:60] + '...' if len(line) > 60 else line

    def close_turn(self, *, flush_llm=True):
        if flush_llm and self.llm_phase_start is not None:
            now = time.monotonic()
            self.turn_llm_seconds += max(0.0, now - self.llm_phase_start)
            self.llm_phase_start = now
        reply, thinking = ''.join(self.text), ''.join(self.thinking)
        self.emit('assistant.text', summary=self.summary(thinking), reply=reply, text=reply, thinking=thinking)
        if self.turn_llm_seconds > 0 or self.turn_ttft is not None:
            self.emit('llm.timed', seconds=round(self.turn_llm_seconds, 3),
                      ttft=None if self.turn_ttft is None else round(self.turn_ttft, 3))
        self.emit('turn.end')

    def next_turn(self, *, ttft_known=True):
        # Time elapsed after the previous turn's tools finished belongs to the upcoming LLM step.
        self.close_turn(flush_llm=False)
        self.turn += 1
        self.text, self.thinking, self.turn_has_tools = [], [], False
        self.turn_llm_seconds = 0.0
        self.turn_ttft = None
        self.turn_ttft_known = ttft_known
        self.emit('turn.start')
        self.llm_started()

    def mark(self):
        now = time.monotonic()
        if self.first is None:
            self.first = now - self.started
        if self.turn_ttft is None and self.turn_ttft_known and self.llm_phase_start is not None:
            self.turn_ttft = max(0.0, now - self.llm_phase_start)

    def update(self, update):
        kind = update.get('sessionUpdate')
        if kind in ('agent_message_chunk', 'agent_thought_chunk'):
            text = content_text(update.get('content'))
            if not text:
                return
            if self.turn_has_tools:
                # GA turns are "model output, then tool calls"; output after tools starts a new turn.
                had_open = bool(self.open_tools)
                self.finish_open()
                self.next_turn(ttft_known=not had_open)
            self.mark()
            part = 'reply' if kind == 'agent_message_chunk' else 'thinking'
            (self.text if part == 'reply' else self.thinking).append(text)
            self.emit('assistant.delta', part=part, text=text)
        elif kind in ('tool_call', 'tool_call_update'):
            self.mark()
            self.tool(update)

    def _emit_tool_call(self, tid):
        tool = self.tools[tid]
        if 'emitted' not in tool:
            tool['emitted'] = True
            self.emit('tool.call', id='acp:' + tid, name=self.tool_name(tool), args=self.tool_args(tool))

    def tool(self, update):
        tid = str(update.get('toolCallId') or len(self.order))
        tool = self.tools.get(tid)
        if tool is None:
            now = time.monotonic()
            if not self.open_tools and self.llm_phase_start is not None:
                self.turn_llm_seconds += max(0.0, now - self.llm_phase_start)
                self.llm_phase_start = None
            tool = self.tools[tid] = {'started': now}
            self.order.append(tid)
            self.turn_has_tools = True
            self.open_tools.add(tid)
        for key in ('kind', 'status', 'rawOutput', 'locations'):
            if update.get(key) is not None:
                tool[key] = update[key]
        if update.get('title') is not None and (str(update['title']).strip() or 'title' not in tool):
            tool['title'] = update['title']
        if update.get('rawInput') is not None and (update['rawInput'] or 'rawInput' not in tool):
            tool['rawInput'] = update['rawInput']
        if update.get('content') is not None:
            tool['content'] = content_text(update['content'])
        if 'emitted' not in tool and self._tool_ready(tool):
            self._emit_tool_call(tid)
        if tid in self.open_tools and tool.get('status') in self.DONE:
            self.finish_tool(tid, tool['status'] == 'completed')

    # Conductor/autopilot tools reach the agent through the ga-tools MCP server, so clients
    # title them e.g. ``mcp__ga-tools__conductor_say``, ``ga-tools.conductor_say``,
    # ``Run mcp_ga-tools_conductor_say``, or ``MCP Tool conductor_say``. GAH's UI, channels
    # and conductor meta-tool checks key on the bare name.
    CONDUCTOR_TITLE = re.compile(r'(?:[A-Za-z]+:?\s+)*(?:mcp_{1,2}[\w-]+?_{1,2}|[\w-]+[./:]\s*)?'
                                 r'((?:conductor|autopilot|swarm|board|task)_[a-z]+(?:_[a-z]+)*)'
                                 r'(?:\s*\(.*\))?')
    GA_TOOLS_TITLE = re.compile(
        r'(?:[A-Za-z]+:?\s+)*'
        r'(?:(?:mcp_{1,2}ga-tools_{1,2}|ga-tools[./:]\s*)([A-Za-z_][A-Za-z0-9_-]*)(?:\s*\(.*\))?'
        r'|([A-Za-z_][A-Za-z0-9_-]*)\s*\(ga-tools(?:\s+MCP\s+Server)?\))'
    )
    _GENERIC_TITLES = frozenset({'tool', 'mcp tool', 'call mcp tool'})

    @staticmethod
    def _mcp_wrapper(raw):
        """Extract ``(server, tool_name, arguments)`` from a lazy-MCP wrapper rawInput
        such as ``{"ServerName": "ga-tools", "ToolName": "conductor_say", "Arguments": {...}}``."""
        if isinstance(raw, str):
            text = raw.strip()
            if not text.startswith('{'):
                return None
            try:
                raw = json.loads(text)
            except ValueError:
                return None
        if not isinstance(raw, dict):
            return None
        if 'ToolName' in raw and ('ServerName' in raw or 'Arguments' in raw):
            s_key, t_key, a_key = 'ServerName', 'ToolName', 'Arguments'
        elif 'toolName' in raw and ('serverName' in raw or 'arguments' in raw):
            s_key, t_key, a_key = 'serverName', 'toolName', 'arguments'
        else:
            return None
        if set(raw) - {s_key, t_key, a_key}:
            return None
        name = raw.get(t_key)
        server = raw.get(s_key)
        if not isinstance(name, str) or not name.strip():
            return None
        if server is not None and not isinstance(server, str):
            return None
        has_args = a_key in raw
        args = raw.get(a_key)
        if isinstance(args, str):
            try:
                parsed = json.loads(args)
                if isinstance(parsed, dict):
                    args = parsed
            except ValueError:
                pass
        if has_args and args is not None and not isinstance(args, dict):
            return None
        return (server or '').strip(), name.strip(), (args if isinstance(args, dict) else {})

    @classmethod
    def tool_name(cls, tool):
        wrapper = cls._mcp_wrapper(tool.get('rawInput'))
        if wrapper is not None:
            server, wrapped_name, _ = wrapper
            match = cls.CONDUCTOR_TITLE.fullmatch(wrapped_name)
            if match:
                return match.group(1)
            if server == 'ga-tools':
                return wrapped_name[:200]
        title = str(tool.get('title') or tool.get('kind') or 'tool').strip()
        match = cls.CONDUCTOR_TITLE.fullmatch(title)
        if match:
            return match.group(1)
        ga_match = cls.GA_TOOLS_TITLE.fullmatch(title)
        if ga_match:
            return (ga_match.group(1) or ga_match.group(2))[:200]
        return title[:200]

    @classmethod
    def tool_args(cls, tool):
        raw = tool.get('rawInput')
        wrapper = cls._mcp_wrapper(raw)
        if wrapper is not None:
            return wrapper[2]
        return raw or {}

    @classmethod
    def _tool_ready(cls, tool):
        """Whether enough of a tool call has arrived to emit ``tool.call`` once.

        Downstream consumers append on every ``tool.call`` rather than upserting, so
        hold back skeleton/pending updates until title/rawInput (and ``conductor_say``
        text) arrive. ``finish_tool`` always flushes before finishing.
        """
        if tool.get('status') in cls.DONE:
            return True
        if cls.tool_name(tool) in ('conductor_say', 'swarm_report'):
            args = cls.tool_args(tool)
            return isinstance(args, dict) and bool(str(args.get('text') or '').strip())
        raw = tool.get('rawInput')
        has_input = bool(raw) if isinstance(raw, (dict, list, str)) else raw is not None
        if has_input:
            return True
        title = str(tool.get('title') or '').strip()
        if not title or tool.get('status') == 'pending':
            return False
        if re.sub(r'[\s_:-]+', ' ', title.lower()).strip() in cls._GENERIC_TITLES:
            return False
        return True

    def finish_tool(self, tid, ok):
        self._emit_tool_call(tid)
        tool = self.tools[tid]
        now = time.monotonic()
        self.open_tools.discard(tid)
        if not self.open_tools and self.llm_phase_start is None:
            self.llm_phase_start = now
        output = tool.get('content') or ''
        if not output and tool.get('rawOutput') is not None:
            raw = tool['rawOutput']
            output = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False, indent=1)
        data = {'kind': tool.get('kind'), 'status': tool.get('status'), 'input': tool.get('rawInput'),
                'output': output[:200000]}
        if tool.get('locations'):
            data['locations'] = tool['locations']
        self.emit('tool.result', id='acp:' + tid, name=self.tool_name(tool), ok=ok,
                  seconds=round(now - tool['started'], 3), data=data)

    def finish_open(self):
        for tid in list(self.open_tools):
            self.finish_tool(tid, True)  # still running when the model moved on: report what we have

    def finish(self, stop_reason, usage, error=None):
        for tid in list(self.open_tools):
            self.finish_tool(tid, False)
        note = None
        if not error and stop_reason and stop_reason != 'end_turn':
            note = {'max_tokens': '已达到输出上限', 'max_turn_requests': '已达到单轮请求上限',
                    'refusal': '模型拒绝继续', 'cancelled': '已取消'}.get(stop_reason, stop_reason)
        if self.turn_has_tools and not error:
            # Conductor treats a turn with tool calls as unfinished; end with a tool-free turn.
            self.next_turn(ttft_known=False)
        if note:
            note = ('\n\n' if self.text else '') + f'[{self.label}] {note}'
            self.text.append(note)
            self.emit('assistant.delta', part='reply', text=note)
        self.close_turn(flush_llm=True)
        # ACP reports run-level aggregate usage rather than per-turn counts, so emit usage.total
        # (avoids falsely attaching all tokens to the final step or computing a bogus tok/s).
        host_usage = normalize_usage(usage, self.agent)
        if host_usage:
            self.ctx.emit('usage.total', {'calls': self.turn, **host_usage})
        return ''.join(self.text)


MEMORY_L1_LIMIT = 12000


def ga_root():
    """GA's install directory, taken from the GA modules loaded into this run worker."""
    for name in ('agentmain', 'ga'):
        module = sys.modules.get(name)
        if module is not None and getattr(module, '__file__', None):
            return Path(module.__file__).resolve().parent
    return None


def read_limited(path, limit):
    try:
        text = Path(path).read_text(encoding='utf-8', errors='replace').strip()
    except OSError:
        return ''
    return text if len(text) <= limit else text[:limit] + '\n...[truncated; read the file for the rest]'


def memory_context(ctx, root=None, tools=False, disabled_tools=(), plugin_tools=()):
    """GA memory for a fresh agent session: L1 indexes inline, L0/L2/L3/L4 as readable paths."""
    root = root or ga_root()
    if root is None or not (root / 'memory').is_dir():
        return ''
    mem = root / 'memory'
    parts = ['[GA MEMORY] You share GenericAgent (GA) long-term memory. Consult it before decisions; '
             'read files on demand. Use absolute paths below.',
             f'- L0 meta-SOP (read before writing any memory): {mem / "memory_management_sop.md"}',
             f'- L1 insight index (below): {mem / "global_mem_insight.txt"}',
             f'- L2 global facts: {mem / "global_mem.txt"}',
             f'- L3 SOPs/utils: {mem}/*.md and *.py',
             f'- L4 raw past sessions: {mem / "L4_raw_sessions"}',
             'Memory files may only be patched, never overwritten. Never read or move key/secret files.']
    disabled_set = set(disabled_tools or ())
    if tools:
        enabled_base = [t for t in GA_BASE_TOOLS if t not in disabled_set]
        if enabled_base:
            browser_tools = [t for t in ('web_scan', 'web_execute_js') if t in enabled_base]
            browser_note = (f", e.g. {' / '.join(browser_tools)} for the user's real browser"
                            if browser_tools else '')
            parts.append(f'- GA tools are available through the MCP server "ga-tools" ({", ".join(enabled_base)}). '
                         f'GA SOPs name these tools; use them when an SOP relies on them{browser_note}.')
    extra_names = [str(t) for t in (plugin_tools or ()) if str(t)]
    if extra_names:
        parts.append(f'- Additional GAH worker plugin tools are available through the MCP server "ga-tools" '
                     f'({", ".join(extra_names)}).')
    insight = read_limited(mem / 'global_mem_insight.txt', MEMORY_L1_LIMIT)
    if insight:
        parts.append('\n[Global L1 Insight]\n' + insight)
    try:
        agent = ctx.get('ga.agent') if (hasattr(ctx, 'has') and ctx.has('ga.agent')) or ctx.get('ga.agent') is not None else None
        project = getattr(agent, '_ga_project_mode_name', None)
    except Exception:
        project = None
    if project:
        pmem = root / 'temp' / 'projects' / project / 'memory'
        if pmem.is_dir():
            parts.append(f'\n[Project memory: {project}] Project rules supplement global ones; follow the shared global L0 above (no L4).'
                         f'\n- L2: {pmem / "project_mem.txt"}'
                         f'\n- L3: {pmem}/*.md and *.py')
            pinsight = read_limited(pmem / 'project_mem_insight.txt', MEMORY_L1_LIMIT // 2)
            if pinsight:
                parts.append('[Project L1]\n' + pinsight)
    return '\n'.join(parts) + '\n[/GA MEMORY]\n\n'


def python_executable():
    exe = sys.executable or ''
    if exe and not getattr(sys, 'frozen', False) and 'python' in Path(exe).name.lower():
        return exe
    return shutil.which('python3') or shutil.which('python') or exe


def _disabled_tools_of(ga_tools, extra=()):
    disabled = {str(t).strip() for t in (extra or ()) if str(t).strip()}
    if ga_tools is not None:
        if hasattr(ga_tools, 'disabled_names'):
            disabled.update(str(t).strip() for t in (ga_tools.disabled_names() or ()) if str(t).strip())
        else:
            raw = getattr(ga_tools, 'disabled', None)
            if isinstance(raw, dict):
                disabled.update(str(k).strip() for k, v in raw.items() if v and str(k).strip())
            elif isinstance(raw, (set, frozenset, list, tuple)):
                disabled.update(str(k).strip() for k in raw if str(k).strip())
    return disabled


def _schema_tool_names(schemas):
    out = []
    for item in schemas or ():
        fn = (item.get('function') or item) if isinstance(item, dict) else {}
        name = fn.get('name')
        if isinstance(name, str) and name.strip():
            out.append(name.strip())
    return out


class WorkerToolsAdapter:
    """Adapt worker-side ``ga.tools`` plugin tools to the bridge ``{tools(), call(name, args)}`` contract."""

    def __init__(self, ctx, ga_tools, disabled=()):
        self.ctx = ctx
        self.ga_tools = ga_tools
        self.disabled = frozenset(str(t).strip() for t in (disabled or ()) if str(t).strip())

    def _disabled_set(self):
        return _disabled_tools_of(self.ga_tools, self.disabled)

    def _registered_map(self):
        disabled = self._disabled_set()
        if hasattr(self.ga_tools, 'registered'):
            items = self.ga_tools.registered() or {}
        else:
            items = getattr(self.ga_tools, 'added', None) or {}
        return {name: pair for name, pair in items.items() if name and name not in disabled}

    def tools(self):
        return [schema for schema, _fn in self._registered_map().values()]

    def call(self, name, args):
        disabled = self._disabled_set()
        if name in disabled:
            return False, f"[Error] Tool '{name}' is disabled in this harness profile."
        entry = self._registered_map().get(name)
        if entry is None:
            return False, f"Error: unknown worker tool {name!r}."
        _schema, fn = entry
        agent = self.ctx.get('ga.agent') if self.ctx is not None else None
        handler = getattr(agent, 'handler', None)
        response = SimpleNamespace(content='', tool_calls=[])
        call_args = dict(args) if isinstance(args, dict) else {}
        outcome, log = None, []
        try:
            res = fn(handler, call_args, response)
            if inspect.isgenerator(res):
                try:
                    while True:
                        chunk = next(res)
                        if isinstance(chunk, str):
                            log.append(chunk)
                except StopIteration as stop:
                    outcome = stop.value
            else:
                outcome = res
        except Exception as exc:  # noqa: BLE001 - report error to agent, keep bridge alive
            return False, f"[Error] {name}: {type(exc).__name__}: {exc}"
        if outcome is not None and hasattr(outcome, 'data') and hasattr(outcome, 'next_prompt'):
            data = outcome.data if outcome.data is not None else outcome.next_prompt
        else:
            data = outcome
        if data is None:
            data = ''.join(log).strip()
        text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, default=str)
        ok = True
        if isinstance(data, dict) and data.get('status') == 'error':
            ok = False
        elif isinstance(text, str) and text.lstrip().startswith('[Error]'):
            ok = False
        return ok, text


class SwarmToolsAdapter(WorkerToolsAdapter):
    """Reserve swarm names for the role bridge, including the native-only end tool."""

    def __init__(self, ctx, ga_tools, swarm, disabled):
        self.swarm = swarm
        self.schemas = swarm.tools()
        self.names = set(_schema_tool_names(self.schemas))
        super().__init__(ctx, ga_tools, disabled | self.names | {'swarm_end_turn'})

    def tools(self):
        return self.schemas + super().tools()

    def call(self, name, args):
        if name in self.names:
            text = self.swarm.call(name, args)
            return not text.startswith('[Error]'), text
        return super().call(name, args)


class ConductorBridge:
    """Loopback endpoint through which ga_mcp.py reaches this run's worker-side bridged tools
    (either ``conductor.bridge`` in conductor parent mode, or ``WorkerToolsAdapter`` for
    ``ga.tools`` plugin tools such as ``plugin_control``).

    Each call arrives as one JSON line ``{op: list|call, name, args, token}`` and is
    answered on the same connection. Bound to 127.0.0.1 and guarded by a per-run token."""

    def __init__(self, impl, on_tool_result=None):
        import secrets
        import socket
        self.impl = impl
        self.on_tool_result = on_tool_result
        self.token = secrets.token_urlsafe(24)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(('127.0.0.1', 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.closed = False
        self._active_lock = threading.Lock()
        self.active = 0
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while not self.closed:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        import hmac
        with conn:
            try:
                conn.settimeout(30)
                data = b''
                while not data.endswith(b'\n') and len(data) < 4_000_000:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                conn.settimeout(None)
                msg = json.loads(data.decode('utf-8') or '{}')
                if not hmac.compare_digest(str(msg.get('token') or ''), self.token):
                    reply = {'ok': False, 'text': 'Error: bad bridge token.'}
                elif msg.get('op') == 'list':
                    reply = {'tools': self.impl.tools()}
                elif msg.get('op') == 'call':
                    args = msg.get('args') if isinstance(msg.get('args'), dict) else {}
                    with self._active_lock:
                        self.active += 1
                    try:
                        ok, text = self.impl.call(str(msg.get('name') or ''), args)
                    finally:
                        with self._active_lock:
                            self.active -= 1
                    extra = ''
                    if callable(self.on_tool_result):
                        try:
                            extra = self.on_tool_result() or ''
                        except Exception:
                            extra = ''
                    out = str(text)
                    if extra:
                        out = (out + extra) if out else extra.lstrip()
                    reply = {'ok': bool(ok), 'text': out}
                else:
                    reply = {'ok': False, 'text': 'Error: unknown bridge op.'}
            except Exception as exc:  # noqa: BLE001 - report to the agent, keep serving
                reply = {'ok': False, 'text': f'Error: {type(exc).__name__}: {exc}'}
            try:
                conn.sendall((json.dumps(reply, ensure_ascii=False) + '\n').encode('utf-8'))
            except OSError:
                pass

    def close(self):
        self.closed = True
        try:
            self.sock.close()
        except OSError:
            pass


def ga_tools_server(root, cwd, bridge=None, disable_tools=None):
    """ACP stdio MCP server entry exposing GA's own tools (see ga_mcp.py) and, with a
    ConductorBridge, this run's bridged conductor or worker plugin tools. ``root=None`` serves only the bridge."""
    if root is not None and not (root / 'ga.py').is_file():
        root = None
    disabled = sorted({str(t).strip() for t in (disable_tools or ()) if str(t).strip()})
    if root is not None and not (set(GA_BASE_TOOLS) - set(disabled)):
        root = None
    if root is None and bridge is None:
        return None
    args = [str(Path(__file__).resolve().parent / 'ga_mcp.py'), '--cwd', cwd]
    if root is not None:
        args += ['--ga-root', str(root)]
    for name in disabled:
        args += ['--disable-tool', name]
    env = [{'name': 'PYTHONUTF8', 'value': '1'}, {'name': 'PYTHONIOENCODING', 'value': 'utf-8'}]
    if bridge is not None:
        args += ['--bridge', str(bridge.port)]
        env.append({'name': 'GAH_BRIDGE_TOKEN', 'value': bridge.token})
    return {'name': 'ga-tools', 'command': python_executable(), 'args': args, 'env': env}


ToolBridge = ConductorBridge


def format_preset_context(preset_info, *, plugin_tools=()):
    """Format active preset prompt or mode-switch notice for an ACP session."""
    if not isinstance(preset_info, dict):
        return ''
    action = preset_info.get('action') or 'none'
    if action == 'none':
        return ''
    pid = str(preset_info.get('id') or 'standard')
    name = str(preset_info.get('name') or pid)
    prev_id = str(preset_info.get('previous_id') or '')
    prompt = (preset_info.get('prompt') or '').strip()
    tools_list = [str(t) for t in (plugin_tools or ()) if str(t)]
    if action == 'reset':
        header = f'[GAH MODE SWITCH: {prev_id} -> {name} ({pid})]' if prev_id else f'[GAH MODE: {name} ({pid})]'
        body = (f'The session has switched from mode "{prev_id}" to "{name}" ({pid}). '
                'Earlier mode-specific instructions no longer apply; follow normal session behavior.')
        if tools_list:
            names = ', '.join(f'`{t}`' for t in tools_list)
            verb = 'is' if len(tools_list) == 1 else 'are'
            body += f'\nActive GAH worker plugin tool(s) {names} {verb} available via the `ga-tools` MCP server.'
        return f'{header}\n{body}\n[/GAH MODE]\n\n'
    if not prompt:
        return ''
    if action == 'switch' and prev_id and prev_id != pid:
        header = f'[GAH MODE SWITCH: {prev_id} -> {name} ({pid})]'
        lead = (f'The session has switched to mode "{name}" ({pid}), replacing earlier mode '
                f'"{prev_id}" instructions. Follow the mode instructions below from now on:\n\n')
    elif action == 'switch' and prev_id == pid:
        header = f'[GAH MODE UPDATED: {name} ({pid})]'
        lead = (f'The instructions for mode "{name}" ({pid}) have been updated. '
                'Follow the updated instructions below from now on:\n\n')
    else:
        header = f'[GAH MODE: {name} ({pid})]'
        lead = ''
    tool_note = ''
    if tools_list:
        names = ', '.join(f'`{t}`' for t in tools_list)
        verb = 'is' if len(tools_list) == 1 else 'are'
        tool_note = (f'\n\n[Mode tools: {names} {verb} provided by the `ga-tools` MCP server '
                     '(your client may show them with a prefix such as `mcp__ga-tools__<name>`). '
                     'Call them directly through `ga-tools` when the instructions above require them.]')
    return f'{header}\n{lead}{prompt}{tool_note}\n[/GAH MODE]\n\n'


CONDUCTOR_NOTE = ('\n[Conductor tools for this session come from the `ga-tools` MCP server; your '
                  'client may show them with a prefix, e.g. `mcp__ga-tools__conductor_dispatch`. '
                  'Use them exactly as the conductor instructions above describe.]\n')


SWARM_NOTE = ('\n[Swarm tools come from the `ga-tools` MCP server. Use swarm_send to hand off work '
              'directly to teammates (or report to boss), or swarm_report to update the user. '
              'Finishing your reply ends your turn.]\n')


def swarm_of(ctx):
    """Optional worker service, resolved at run time just like conductor.bridge."""
    impl = ctx.get('swarm.bridge')
    try:
        return impl if impl is not None and impl.role() in ('member', 'coordinator', 'boss') else None
    except Exception:  # swarm unavailable: plain chat
        return None


def conductor_of(ctx):
    """The run's conductor bridge when this session is a conductor parent, else None."""
    impl = ctx.get('conductor.bridge')
    try:
        return impl if impl is not None and impl.role() == 'parent' else None
    except Exception:  # noqa: BLE001 - conductor unavailable: plain chat
        return None


def _direct_call(bridge, body):
    """Ask the host's direct-chat service; None when the host did not answer in time."""
    try:
        return bridge.call(DIRECT_RPC, body, timeout=DIRECT_RPC_TIMEOUT)
    except RpcError as exc:
        if 'did not answer' not in str(exc):
            raise  # cancelled runs and handler errors keep their meaning
        logging.getLogger('gah.acp').warning('%s; continuing without the ACP binding', exc)
        return None


def lease_agent(bridge, config, key, spec, cwd, *, session, choice, server, tools_key):
    """Borrow this session's agent process from the host. None: start one for this run only."""
    if not idle_ttl(config):
        return None
    try:
        argv = resolve(spec)
        if not argv:
            return None  # Acp reports the missing command
        env = dict(spec.get('env') or {})
        # Anything fixed when the process or its MCP server starts; a change needs a new process.
        fixed = json.dumps([argv, env, cwd, tools_key], sort_keys=True, ensure_ascii=False, default=str)
        lease = bridge.call(POOL_RPC, {
            'agent': key, 'fingerprint': hashlib.sha256(fixed.encode('utf-8')).hexdigest(),
            'argv': argv, 'cwd': cwd, 'env': env, 'session': session, 'choice': choice,
            'bridge': {'port': server.port, 'token': server.token} if server else None}, timeout=60)
    except Exception as exc:
        logging.getLogger('gah.acp').info('no pooled %s process: %s', key, exc)
        return None
    return lease if isinstance(lease, dict) and lease.get('port') and lease.get('mcp_token') else None


def direct_request(ctx, config, request, nxt):
    bridge = ctx.get('run.host')
    query = request.get('query') if isinstance(request.get('query'), str) else ''
    # All run sources (conductor, conductor-reflect, scheduler, channel:*, swarm, worldline,
    # global-manager, ...) honor the session's ACP binding (#25); one-off "@agent" mentions
    # stay restricted to interactive user messages so wake-up/event payloads cannot trigger them.
    source = request.get('source', 'user')
    mention = MENTION.match(query) if source == 'user' else None
    if mention:
        try:
            known = agents(config)
        except ValueError:
            known = {}
        if mention.group(1).lower() not in known or (mention.group(2) and not re.fullmatch(SLUG, mention.group(2))):
            mention = None  # "@someone" that is not an agent stays ordinary text
    ask = {'mention': mention.group(1).lower()} if mention else {}
    binding = _direct_call(bridge, ask)
    if binding is None:
        if mention:
            raise WorkerUserError('The host is busy and did not route this @agent message. Please retry.')
        return nxt(request)
    if not binding.get('enabled'):
        handoff = binding.get('handoff')
        if isinstance(handoff, dict) and handoff.get('text'):
            reply = nxt({**request, 'query': handoff['text'] + query})
            try:
                bridge.call(DIRECT_RPC, {'handoff_ack': {
                    'target': handoff['target'], 'cursor': handoff['cursor']}}, timeout=10)
            except Exception:
                pass
            return reply
        return nxt(request)
    key = binding['agent']
    spec = agents(config).get(key)
    if spec is None:
        raise WorkerUserError(f"ACP agent '{key}' is not configured.", preserve_state=True)
    cwd = ctx.get('run.context').get('workspace') or os.getcwd()
    model, effort = binding.get('model') or '', binding.get('effort') or ''
    if mention:
        query = query[mention.end():].strip() or query.strip()
        if mention.group(2):
            model = mention.group(2)
    label = spec['name'] + (' · ' + model if model else '')
    turn = Turn(ctx, label)
    turn.agent = key
    # The worker already sent the host model's metadata, including the native picker's
    # effort. Replace both: the bound effort, or None (agent default) to clear it (#19).
    display = {'model': f'acp:{key}' + (f':{model}' if model else ''), 'reasoning_effort': effort or None}
    ctx.emit('assistant.metadata', display)
    turn.start()
    raw_timeout = config.get('timeout')
    timeout = 1800 if raw_timeout in (None, '') else max(0, min(int(raw_timeout), 14400))
    error, user_error, stop_reason, usage = None, None, None, None
    client = server = None
    steer_lock = threading.Lock()
    pending_steers = []

    def on_steer(data):
        data = data or {}
        stext = data.get('text') if isinstance(data.get('text'), str) else ''
        sprompt = data.get('prompt') if isinstance(data.get('prompt'), str) and data.get('prompt').strip() else stext
        atts = [dict(a) for a in (data.get('attachments') or ()) if isinstance(a, dict)]
        if not sprompt.strip() and not atts:
            return
        with steer_lock:
            pending_steers.append({'id': data.get('id'), 'text': stext.strip(), 'prompt': sprompt.strip(), 'attachments': atts})

    def consume_steers(*, mid_tool=False):
        with steer_lock:
            if not pending_steers:
                return ''
            items = list(pending_steers)
            pending_steers.clear()
        ids = [item['id'] for item in items if item.get('id') is not None]
        turn_no = turn.turn
        notes = [
            {'kind': 'steer', 'text': item['text'],
             'data': {'steer_id': item['id'],
                      **({'attachments': item['attachments']} if item.get('attachments') else {})},
             **({'turn': turn_no} if isinstance(turn_no, int) else {})}
            for item in items
        ]
        try:
            bridge.emit('steer.applied', {'ids': ids, 'notes': notes})
        except Exception:
            pass
        joined = '\n\n'.join(item.get('prompt') or item['text'] for item in items if (item.get('prompt') or item['text']))
        if mid_tool:
            return (
                '\n\n[User message arrived mid-turn — prioritize responding to the user promptly]\n'
                + joined
                + '\n[/User message]'
            )
        return joined

    off_steer = bridge.on_push('steer', on_steer) if hasattr(bridge, 'on_push') else (lambda: None)
    try:
        conductor = conductor_of(ctx)
        swarm = swarm_of(ctx) if conductor is None else None
        ga_tools = ctx.get('ga.tools')
        preset_brief = binding.get('preset') if isinstance(binding.get('preset'), dict) else {}
        disabled_tools = _disabled_tools_of(ga_tools, preset_brief.get('disable_tools') or ())
        if conductor is not None:
            # Conductor parent mode enforces strict tool isolation: expose only conductor
            # tools on the bridge and restrict base GA tools to read-only spot checks.
            disabled_tools |= set(GA_BASE_TOOLS) - CONDUCTOR_READONLY_GA_TOOLS
            server = ConductorBridge(conductor, on_tool_result=lambda: consume_steers(mid_tool=True))
            bridged_plugin_names = []
        else:
            bridged_plugin_names, bridged_schemas = [], []
            if ga_tools is not None or swarm is not None:
                adapter = (SwarmToolsAdapter(ctx, ga_tools, swarm, disabled_tools) if swarm is not None
                           else WorkerToolsAdapter(ctx, ga_tools, disabled=disabled_tools))
                bridged_schemas = adapter.tools()
                if bridged_schemas:
                    server = ConductorBridge(adapter, on_tool_result=lambda: consume_steers(mid_tool=True))
                    bridged_plugin_names = _schema_tool_names(bridged_schemas)
        root = ga_root()
        ga_on = bool(config.get('ga_tools', True) and root is not None and (root / 'ga.py').is_file())
        choice = {'model': model, 'effort': effort}
        tools_key = [str(root) if ga_on else None, sorted(disabled_tools),
                     conductor.tools() if conductor is not None else bridged_schemas]
        while True:
            lease = lease_agent(bridge, config, key, spec, cwd, session=binding.get('acp_session'),
                                choice=choice, server=server, tools_key=tools_key)
            hot, found, leased = bool(lease and lease.get('hot')), None, None
            try:
                if lease:
                    leased = pool_module().PooledProcess(lease)
                client = Acp(spec, cwd, timeout=timeout, stopped=bridge.cancelled.is_set,
                             on_update=turn.update, permission=config.get('permission') or 'allow',
                             is_busy=lambda: bool(server and server.active > 0),
                             **({'leased': leased} if leased else {}))
                if hot:
                    # Initialized, session open, MCP server running: go straight to the prompt.
                    state = lease['state']
                    client.caps, client.session, client.serial = state['caps'], state['session'], state['serial']
                    result, resumed = state['result'], True
                    found = options_of(result)
                    for name, value in (state.get('choice') or {}).items():
                        if value and found.get(name):
                            found[name]['current'] = value  # set by an earlier run, after `result`
                    apply_choice(client, found, 'model', model)
                    apply_choice(client, found, 'effort', effort)
                    if leased.poll() is not None:
                        raise AcpError('the idle agent process has exited')
                else:
                    client.initialize()
                    # The host's port outlives this run, so a pooled agent's MCP server can too.
                    link = (SimpleNamespace(port=lease['port'], token=lease['mcp_token'])
                            if lease and server else server)
                    tools = ga_tools_server(root if ga_on else None, cwd, link, disable_tools=disabled_tools)
                    result, resumed = client.open(cwd, binding.get('acp_session'), [tools] if tools else [])
                break
            except (OSError, AcpError):
                if not hot or bridge.cancelled.is_set():
                    raise
                # Nothing was sent to the model yet: drop the idle process and start a new one.
                if leased:
                    leased.close()
                client = None
        resume_failed = bool(binding.get('acp_session') and not resumed)
        after_ask = {**ask, 'handoff': {'agent': key, 'acp_session': client.session,
                                        'resumed': resumed, 'resume_failed': resume_failed}}
        if client.session != binding.get('acp_session'):
            after_ask['acp_session'] = client.session
        after = _direct_call(bridge, after_ask)
        handoff = after.get('handoff') if isinstance(after, dict) else None
        preset_ctx = after.get('preset') if isinstance(after, dict) else None
        if found is None:
            found = options_of(result)
            apply_choice(client, found, 'model', model)
            apply_choice(client, found, 'effort', effort)
        # Nothing picked: record the level the agent reports it is using.
        shown = effort_label(found, effort or (found.get('effort') or {}).get('current'))
        if shown and shown != effort:
            ctx.emit('assistant.metadata', {**display, 'reasoning_effort': shown})
        text = query
        if isinstance(handoff, dict) and handoff.get('text'):
            text = handoff['text'] + text
        elif resume_failed:
            text = ('[Note: the previous agent session could not be resumed; this is a fresh session '
                    'without earlier context.]\n\n' + text)
        preset_block = format_preset_context(
            preset_ctx,
            plugin_tools=() if conductor is not None else bridged_plugin_names,
        )
        if preset_block:
            text = preset_block + text
        if not resumed and config.get('ga_memory', True):
            text = memory_context(
                ctx, root, tools=ga_on,
                disabled_tools=disabled_tools,
                plugin_tools=() if conductor is not None else bridged_plugin_names,
            ) + text  # agent keeps it for later turns
        if conductor is not None:
            # Full instructions once per agent session; later turns only the live state.
            head = conductor.prompt(full=not resumed)
            if head.strip():
                text = head.rstrip() + (CONDUCTOR_NOTE if not resumed else '\n') + '\n' + text
        elif swarm is not None:
            text = swarm.prompt(full=not resumed).rstrip() + SWARM_NOTE + '\n' + text
        response = client.request('session/prompt', {'sessionId': client.session,
                                                      'prompt': [{'type': 'text', 'text': text}]})
        stop_reason = response.get('stopReason')
        usage = response.get('usage') or (response.get('_meta') or {}).get('usage')
        # Handle any user steer that arrived during the prompt right on the warm ACP session,
        # avoiding a second cold process spawn and preventing background swarm wakes from cutting in.
        for _ in range(6):
            if bridge.cancelled.is_set() or stop_reason == 'cancelled':
                break
            followup = consume_steers(mid_tool=False)
            if not followup:
                break
            turn.finish_open()
            turn.next_turn(ttft_known=False)
            response = client.request('session/prompt', {'sessionId': client.session,
                                                          'prompt': [{'type': 'text', 'text': followup}]})
            stop_reason = response.get('stopReason')
            usage = _merge_acp_usage(usage, response.get('usage') or (response.get('_meta') or {}).get('usage'))
        ack_body = {}
        if isinstance(handoff, dict) and handoff.get('target'):
            ack_body['handoff_ack'] = {'target': handoff['target'], 'cursor': handoff['cursor']}
        if isinstance(preset_ctx, dict) and isinstance(preset_ctx.get('ack'), dict):
            ack_body['preset_ack'] = preset_ctx['ack']
        if ack_body and stop_reason != 'cancelled':
            try:
                bridge.call(DIRECT_RPC, ack_body, timeout=10)
            except Exception:
                pass
        if leased and stop_reason != 'cancelled' and not bridge.cancelled.is_set():
            try:  # hand the agent back for the next message; otherwise the host stops it
                leased.release({'session': client.session, 'caps': client.caps, 'serial': client.serial,
                                'choice': choice, 'result': result})
            except OSError:
                pass
    except (OSError, ValueError, AcpError) as exc:
        error = str(exc)
        detail = (exc.user_message if isinstance(exc, AcpError) and exc.user_message
                  else _sanitize_user_detail(error) or type(exc).__name__)
        user_error = f'[{label}] {detail}'
    finally:
        try:
            off_steer()
        except Exception:
            pass
        with steer_lock:
            leftover = list(pending_steers)
            pending_steers.clear()
        if leftover:
            try:
                bridge.emit('steer.unused', {
                    'ids': [item['id'] for item in leftover if item.get('id') is not None],
                    'texts': [item['text'] for item in leftover],
                })
            except Exception:
                pass
        if client:
            client.close()
        if server:
            server.close()
    reply = turn.finish(stop_reason, usage, error)
    if error:
        logging.getLogger('gah.acp').warning('%s failed: %s', label, error)
        raise WorkerUserError(user_error)
    return reply


def apply(ctx, config):
    # Declaring web.host in the manifest would keep the plugin out of run workers.
    if ctx.has('plugin.catalog'):
        from ga_harness.kernel.plugin import Plugin
        view = Plugin('acp-agents.ui', mount_web, inject=['web.host', 'runs', 'sessions'])
        ctx.scope.add(ctx.runtime.add(view, dict(config)))

    if ctx.has('run.host') and ctx.has('run.context'):
        ctx.on('agent.request', lambda request, nxt: direct_request(ctx, config, request, nxt))

    def prompt(text, nxt):
        text = nxt(text)
        tools = ctx.get('ga.tools').names() if ctx.has('ga.tools') else ()
        if 'conductor_dispatch' in tools or 'swarm_hire' in tools:
            try:
                found = agents(config)
            except ValueError:
                found = AGENTS
            if 'swarm_hire' in tools:
                names = ', '.join(f'{key} ({spec["name"]})' for key, spec in found.items())
                text += ('\nExternal coding agents (ACP): use model "acp:<agent>" or "acp:<agent>:<model>" '
                         'in swarm_hire or swarm_update_member. Check swarm_models for availability '
                         'and model IDs. Agents: ' + names + '.\n')
            if 'conductor_dispatch' not in tools:
                return text
            # Keep mutable picker cache (gah-acp-options.json) out of system_prompt so
            # refreshing ACP models in the UI never busts Conductor prefix caches;
            # conductor_models still exposes cached_models on demand.
            names = ', '.join(f'{key} ({spec["name"]})' for key, spec in found.items())
            text += ('\nExternal coding agents (ACP): to hand a task to Claude Code, Codex, Antigravity, OpenCode '
                     '... call conductor_dispatch with model "acp:<agent>" or "acp:<agent>:<model>" - the agent id '
                     'always comes first, then one of that agent\'s own models (e.g. "acp:agy:gemini-4-neon" runs '
                     'gemini-4-neon in Antigravity; "acp:gemini-4-neon" is wrong, it names no agent). '
                     'conductor_models lists them under acp_agents with each agent\'s models. '
                     'That child talks to the agent: its objective '
                     'goes verbatim to the agent in the child workspace and the agent\'s reply becomes the child '
                     'result, so write each objective self-contained; conductor_send continues the same agent '
                     'conversation. Agents: ' + names + '.\n')
        return text

    ctx.on('ga.system_prompt', prompt)
