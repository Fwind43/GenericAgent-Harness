"""Host-side ACP agent processes that outlive the run which started them (#42).

A run's worker exits after every message, so the host owns the agent process and lends it to
one worker at a time. The worker talks to it through a loopback connection carrying the
agent's own stdio lines. Lines starting with NUL are ours:

    worker -> host   \\0{"release": {...state}}     the turn ended cleanly, keep the process
    host -> worker   \\0{"stderr": "..."} / \\0{"exit": code}

A connection that ends without a release (worker crashed, was killed, or gave up on the
agent) stops the process tree. The same listener is the stable address of ga_mcp.py: its
requests are forwarded to the tool bridge of the run currently holding the agent.
"""
import atexit
import json
import logging
import os
import secrets
import socket
import subprocess
import threading
import time

log = logging.getLogger('gah.acp')
MARK = b'\0'
ATTACH_TIMEOUT = 30
BUSY_WAIT = 3


class Entry:
    def __init__(self, key, fingerprint, proc):
        self.key, self.fingerprint, self.proc = key, fingerprint, proc
        self.mcp_token = secrets.token_urlsafe(24)
        self.token = None       # lease token; None while idle
        self.conn = None
        self.bridge = None      # {'port', 'token'} of the current run's tool bridge
        self.tools = None       # last tool list, for an MCP server started between runs
        self.state = None
        self.since = time.monotonic()
        self.write_lock = threading.Lock()
        self.stderr_done = threading.Event()


class AgentPool:
    def __init__(self, stop_tree, ttl=600, limit=4, exists=lambda sid: True):
        self.stop_tree, self.ttl, self.limit, self.exists = stop_tree, ttl, limit, exists
        self.changed = threading.Condition()
        self.entries = {}       # (sid, agent) -> Entry
        self.closed = False
        self.wake = threading.Event()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(('127.0.0.1', 0))
        self.sock.listen(32)
        self.port = self.sock.getsockname()[1]
        atexit.register(self._kill_all)
        threading.Thread(target=self._accept, daemon=True, name='acp-pool').start()
        threading.Thread(target=self._sweep, daemon=True, name='acp-pool-sweep').start()

    # -- leasing -----------------------------------------------------------------

    def lease(self, sid, agent, *, fingerprint, argv, cwd, env=None, session=None, choice=None, bridge=None):
        """Lend the agent to a run. None: the caller must start a process of its own."""
        key, stale = (sid, agent), None
        with self.changed:
            self.changed.wait_for(lambda: self.closed or key not in self.entries
                                  or self.entries[key].token is None, timeout=BUSY_WAIT)
            entry = self.entries.get(key)
            if self.closed or self.ttl <= 0 or (entry is not None and entry.token is not None):
                return None
            if entry is not None:
                if self._reusable(entry, fingerprint, session, choice or {}):
                    return self._lend(entry, bridge, hot=True)
                stale = self.entries.pop(key)
        if stale is not None:
            self._stop(stale)  # wait: two processes must not hold the same agent session
        full_env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GAH_')}
        full_env.update(env or {})
        proc = subprocess.Popen(argv, cwd=cwd, env=full_env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=os.name != 'nt',
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        entry = Entry(key, fingerprint, proc)
        with self.changed:
            usable = not self.closed and key not in self.entries
            if usable:
                self.entries[key] = entry
                lent = self._lend(entry, bridge, hot=False)
        if not usable:
            self._stop(entry)
            return None
        threading.Thread(target=self._stdout, args=(entry,), daemon=True, name='acp-pool-out').start()
        threading.Thread(target=self._stderr, args=(entry,), daemon=True, name='acp-pool-err').start()
        return lent

    @staticmethod
    def _reusable(entry, fingerprint, session, choice):
        state = entry.state or {}
        if entry.proc.poll() is not None or entry.fingerprint != fingerprint:
            return False
        if not session or state.get('session') != session:
            return False
        # Back to "agent default": only a new process forgets the earlier pick.
        used = state.get('choice') or {}
        return all(choice.get(name) or not used.get(name) for name in ('model', 'effort'))

    def _lend(self, entry, bridge, hot):
        entry.token, entry.bridge, entry.since = secrets.token_urlsafe(24), bridge, time.monotonic()
        return {'port': self.port, 'token': entry.token, 'mcp_token': entry.mcp_token,
                'pid': entry.proc.pid, 'hot': hot, 'state': entry.state if hot else None}

    def retain(self, sid, agent):
        """The session now talks to ``agent``: stop its other idle agents."""
        self._drop(lambda e: e.key[0] == sid and e.key[1] != agent)

    def _drop(self, match):
        with self.changed:
            gone = [e for e in self.entries.values() if e.token is None and match(e)]
            for entry in gone:
                del self.entries[entry.key]
        for entry in gone:
            threading.Thread(target=self._stop, args=(entry,), daemon=True).start()

    # -- connections -------------------------------------------------------------

    def _accept(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        with conn, conn.makefile('rb') as lines:
            try:
                conn.settimeout(ATTACH_TIMEOUT)
                hello = json.loads(lines.readline() or b'null')
                conn.settimeout(None)
            except (OSError, ValueError):
                return
            token = str(hello.get('token') or '') if isinstance(hello, dict) else ''
            if not token:
                return
            with self.changed:
                worker = next((e for e in self.entries.values()
                               if e.token and secrets.compare_digest(e.token, token)), None)
                mcp = next((e for e in self.entries.values()
                            if secrets.compare_digest(e.mcp_token, token)), None)
                if worker is not None:
                    if worker.conn is not None:
                        return
                    worker.conn = conn
            if worker is not None:
                self._relay(worker, lines)
            elif mcp is not None:
                self._forward(mcp, conn, hello)
            else:
                self._reply(conn, {'ok': False, 'error': 'Invalid bridge token.', 'text': 'Invalid bridge token.'})

    def _relay(self, entry, lines):
        state = None
        try:
            if entry.proc.poll() is not None:
                self._send(entry, MARK + json.dumps({'exit': entry.proc.poll()}).encode() + b'\n')
                return
            for line in lines:
                if line.startswith(MARK):
                    state = json.loads(line[1:]).get('release')
                    break
                entry.proc.stdin.write(line)
                entry.proc.stdin.flush()
        except (OSError, ValueError):
            state = None
        finally:
            self._settle(entry, state)

    def _settle(self, entry, state):
        keep = isinstance(state, dict) and entry.proc.poll() is None
        with self.changed:
            keep = keep and not self.closed and self.ttl > 0
            entry.conn = entry.bridge = None
            if keep:
                entry.token, entry.state, entry.since = None, state, time.monotonic()
                self.changed.notify_all()
        if not keep:
            # Unlisted only once it is gone, so the next run cannot resume the session beside it.
            self._stop(entry)
            with self.changed:
                if self.entries.get(entry.key) is entry:
                    del self.entries[entry.key]
                self.changed.notify_all()
            return
        with self.changed:
            idle = sorted((e for e in self.entries.values() if e.token is None), key=lambda e: e.since)
            extra = {id(e) for e in idle[:max(0, len(idle) - self.limit)]}
        if extra:
            self._drop(lambda e: id(e) in extra)

    @staticmethod
    def _reply(conn, reply):
        try:
            conn.sendall((json.dumps(reply, ensure_ascii=False) + '\n').encode('utf-8'))
        except OSError:
            pass

    def _forward(self, entry, conn, message):
        bridge = entry.bridge
        listing = message.get('op') == 'list'
        if not bridge:
            self._reply(conn, entry.tools if listing and entry.tools else
                        {'ok': False, 'tools': [], 'text': 'Error: no GAH run is active for this session.'})
            return
        try:
            with socket.create_connection(('127.0.0.1', bridge['port']), timeout=30) as peer:
                peer.settimeout(None)  # tools may run for as long as the run allows
                peer.sendall((json.dumps({**message, 'token': bridge['token']}, ensure_ascii=False)
                              + '\n').encode('utf-8'))
                with peer.makefile('rb') as answer:
                    reply = json.loads(answer.readline())
        except (OSError, ValueError) as exc:
            reply = {'ok': False, 'tools': [], 'text': f'Error: tool bridge unavailable: {exc}'}
        else:
            if listing and isinstance(reply, dict) and reply.get('tools'):
                entry.tools = reply
        self._reply(conn, reply)

    # -- process output ----------------------------------------------------------

    @staticmethod
    def _send(entry, data):
        with entry.write_lock:
            conn = entry.conn
            if conn is None:
                return False
            try:
                conn.sendall(data)
            except OSError:
                pass  # the relay notices the lost connection
            return True

    def _stdout(self, entry):
        try:
            for line in entry.proc.stdout:
                if not line.endswith(b'\n'):
                    line += b'\n'
                if not line.startswith(MARK) and not self._send(entry, line):
                    self._refuse(entry, line)
        except (OSError, ValueError):
            pass
        entry.stderr_done.wait(1)
        try:
            code = entry.proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            code = None
        self._send(entry, MARK + json.dumps({'exit': code}).encode() + b'\n')
        self._drop(lambda e: e is entry)

    @staticmethod
    def _refuse(entry, line):
        """Between runs nobody can answer the agent's own requests; do not leave it waiting."""
        try:
            msg = json.loads(line)
            if isinstance(msg, dict) and msg.get('method') and msg.get('id') is not None:
                entry.proc.stdin.write((json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'error': {
                    'code': -32603, 'message': 'No active run'}}) + '\n').encode())
                entry.proc.stdin.flush()
        except (OSError, ValueError):
            pass

    def _stderr(self, entry):
        try:
            for line in entry.proc.stderr:
                text = line.decode('utf-8', 'replace').rstrip()
                self._send(entry, MARK + json.dumps({'stderr': text}).encode() + b'\n')
        except (OSError, ValueError):
            pass
        finally:
            entry.stderr_done.set()

    # -- cleanup -----------------------------------------------------------------

    def _stop(self, entry):
        try:
            entry.proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            entry.proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.stop_tree(entry.proc)

    def _sweep(self):
        while not self.wake.wait(max(.05, min(15, self.ttl / 4 if self.ttl > 0 else 15))):
            now = time.monotonic()
            with self.changed:
                idle = [e for e in self.entries.values() if e.token is None]
                lost = [e for e in self.entries.values()
                        if e.token and e.conn is None and e.bridge is not None and now - e.since > ATTACH_TIMEOUT]
            gone = set()
            for entry in idle:
                try:
                    if now - entry.since >= self.ttl or not self.exists(entry.key[0]):
                        gone.add(id(entry))
                except Exception:  # noqa: BLE001 - keep sweeping
                    log.exception('ACP pool: session lookup failed')
            if gone:
                self._drop(lambda e: id(e) in gone and e.since <= now)
            for entry in lost:  # the worker died before it connected
                self._settle(entry, None)

    def close(self):
        """Stop idle agents now; agents in use stop when their run lets go of them."""
        with self.changed:
            self.closed = True
            self.changed.notify_all()
            idle = [e for e in self.entries.values() if e.token is None]
            for entry in idle:
                del self.entries[entry.key]
            busy = bool(self.entries)
        self.wake.set()
        threads = [threading.Thread(target=self._stop, args=(e,), daemon=True) for e in idle]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=7)
        if busy:  # their tool calls still come through the listener
            threading.Thread(target=self._drain, daemon=True, name='acp-pool-drain').start()
        else:
            self._shut()

    def _drain(self):
        with self.changed:
            self.changed.wait_for(lambda: not self.entries)
        self._shut()

    def _shut(self):
        atexit.unregister(self._kill_all)
        try:
            self.sock.close()
        except OSError:
            pass

    def _kill_all(self):
        for entry in list(self.entries.values()):
            self.stop_tree(entry.proc)


class PooledProcess:
    """Worker side of a lease; offers the parts of ``subprocess.Popen`` that ``Acp`` uses."""

    stderr = ()

    def __init__(self, lease):
        self.pid, self.code, self.log = lease['pid'], None, []
        self.sock = socket.create_connection(('127.0.0.1', lease['port']), timeout=30)
        self.sock.settimeout(None)
        self.lines = self.sock.makefile('rb')
        self.stdin = self
        self.lock = threading.Lock()
        self.write(json.dumps({'token': lease['token']}).encode() + b'\n')

    def write(self, data):
        with self.lock:
            self.sock.sendall(data)

    def flush(self):
        pass

    @property
    def stdout(self):
        for line in self.lines:
            if not line.startswith(MARK):
                yield line
                continue
            note = json.loads(line[1:])
            if 'stderr' in note:
                self.log.append(note['stderr'])
                del self.log[:-20]
            elif 'exit' in note:
                self.code = -1 if note['exit'] is None else note['exit']
                return
        if self.code is None:
            self.code = -1

    def poll(self):
        return self.code

    def release(self, state):
        self.write(MARK + json.dumps({'release': state}).encode() + b'\n')

    def close(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()
