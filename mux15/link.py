"""One long-lived `mux15 link` process per host, reached over a pipe or SSH.

The cockpit calls ops and gets replies. The host pushes events from feeds the cockpit watches.
Stdlib-only: remote hosts run serve() without the full CLI imports.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from concurrent.futures import Future
from contextlib import suppress
import json
import os
import select
import subprocess
import sys
import threading
from uuid import uuid4

from . import diagnostics

LIMIT = 2 * 1024 * 1024
TICK = 0.2
RETRY_DELAY = 60

Poll = Callable[[], Iterable[object]]
OPS: dict[str, Callable[..., object]] = {}
FEEDS: dict[str, Callable[..., Poll]] = {}


def op(name: str):
    """Register a function the cockpit can call by name with keyword fields."""
    return lambda function: OPS.setdefault(name, function)


def feed(name: str):
    """Register a factory. Its poll() runs every tick and returns the payloads to push."""
    return lambda factory: FEEDS.setdefault(name, factory)


def encode(frame: dict, limit: int = LIMIT) -> bytes:
    try:
        data = json.dumps({**frame, 'v': 1}, separators=(',', ':'), allow_nan=False).encode() + b'\n'
    except (TypeError, RecursionError) as exc:
        raise ValueError('Invalid control message') from exc
    if len(data) > limit:
        raise ValueError('Oversized control message')
    return data


def decode(data: bytes, limit: int = LIMIT) -> dict:
    if not data:
        raise OSError('Control channel closed')
    if len(data) > limit or not data.endswith(b'\n'):
        raise ValueError('Invalid control frame')
    try:
        frame = json.loads(data)
    except RecursionError as exc:
        raise ValueError('Invalid control message') from exc
    if not isinstance(frame, dict) or frame.get('v') != 1:
        raise ValueError('Invalid control version')
    return frame


def serve(stdin: int = 0, stdout: int = 1) -> int:
    """Host end. Exits when stdin closes, so a dropped connection leaves nothing running."""
    active: dict[str, Poll] = {}

    def write(data: bytes) -> None:
        while data:
            data = data[os.write(stdout, data):]

    def handle(frame: dict) -> None:
        key, name = frame['id'], frame['op']
        fields = {field: value for field, value in frame.items() if field not in ('id', 'op', 'v')}
        try:
            if name == 'watch':
                active[fields['feed']] = FEEDS[fields['feed']](**fields['params'])
                result = None
            else:
                # ponytail: ops run on this thread, so a slow op stalls every feed. Give it a worker then.
                result = OPS[name](**fields)
            reply = encode({'id': key, 'result': result})
        except Exception as error:
            reply = encode({'id': key, 'error': f'{type(error).__name__}: {error}'})
        write(reply)

    buffer = b''
    while True:
        # Read the descriptor directly: buffered reads hide complete frames from select.
        if select.select([stdin], [], [], TICK if active else None)[0]:
            chunk = os.read(stdin, 65536)
            if not chunk:
                return 0
            *lines, buffer = (buffer + chunk).split(b'\n')
            if len(buffer) > LIMIT:
                return 1
            for line in lines:
                handle(decode(line + b'\n'))
        for name, poll in active.items():
            for data in poll():
                write(encode({'feed': name, 'data': data}))


class HostLink:
    """Cockpit end: one child process, kept running until close()."""

    def __init__(self, host: str | None = None) -> None:
        self.host = host
        self._watches: dict[str, tuple[Callable[[object], None], dict]] = {}
        self._pending: dict[str, Future] = {}
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._run, name='mux15-link', daemon=True)
        self._thread.start()

    def call(self, name: str, timeout: float, **fields: object) -> object:
        """Run an op on the host. Raises OSError when the link is down, times out or the op fails.

        Fields share the frame with id, op and v, so ops cannot use those names.
        """
        key, future = uuid4().hex, Future()
        try:
            with self._lock:
                if self._process is None:
                    raise OSError('Link is down')
                self._pending[key] = future
                self._send({**fields, 'id': key, 'op': name})
            return future.result(timeout)
        finally:
            self._pending.pop(key, None)

    def watch(self, feed: str, callback: Callable[[object], None], **params: object) -> None:
        """Pass each event to callback on the reader thread. Reconnects restart the feed."""
        with self._lock:
            self._watches[feed] = callback, params
            if self._process is not None:
                self._send_watch(feed, params)

    def close(self) -> None:
        """End the child only. Its process group can hold the SSH master other sessions share."""
        self._closed.set()
        # No lock: a stalled write holds it until the child dies.
        if (process := self._process) is not None:
            process.terminate()

    def _send(self, frame: dict) -> None:
        self._process.stdin.write(encode(frame))
        self._process.stdin.flush()

    def _send_watch(self, feed: str, params: dict) -> None:
        self._send({'id': uuid4().hex, 'op': 'watch', 'feed': feed, 'params': params})

    def _command(self) -> tuple[str, ...]:
        if self.host is None:
            return sys.executable, '-P', '-m', 'mux15', 'link'
        from . import sessions
        return sessions.ssh_command('-T', '-o', 'BatchMode=yes', self.host,
                                    'exec ' + sessions.remote_mux15_command('link'))

    def _run(self) -> None:
        while not self._closed.is_set():
            try:
                self._connect()
            except (OSError, ValueError, SystemExit) as error:
                diagnostics.error(error, handling='retry', operation='link', host=self.host)
            self._closed.wait(RETRY_DELAY)

    def _connect(self) -> None:
        process = subprocess.Popen(self._command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            with self._lock:
                self._process = process
                for feed, (_, params) in self._watches.items():
                    self._send_watch(feed, params)
            if self._closed.is_set():
                return
            while line := process.stdout.readline(LIMIT + 1):
                self._receive(line)
                self._closed.wait(.001)  # A host that floods frames must not starve the UI thread.
        finally:
            process.terminate()
            with self._lock:
                self._process = None
                pending = list(self._pending.values())
            for future in pending:
                future.set_exception(OSError('Link closed'))
            process.stdout.close()
            with suppress(OSError):
                process.stdin.close()  # Flushes, which fails when the child died mid-write.
            try:
                process.wait(3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            diagnostics.log('link_closed', host=self.host, returncode=process.returncode)

    def _receive(self, line: bytes) -> None:
        try:
            frame = decode(line)
        except ValueError:
            return  # Login shells can print to stdout before mux15 starts.
        if 'feed' in frame:
            if watch := self._watches.get(str(frame['feed'])):
                watch[0](frame.get('data'))
        elif future := self._pending.pop(str(frame.get('id')), None):
            if 'error' in frame:
                future.set_exception(OSError(str(frame['error'])))
            else:
                future.set_result(frame.get('result'))


class LinkPool:
    """The local link plus one per host passed to sync(). on_open registers each link's watches."""

    def __init__(self, on_open: Callable[[HostLink], None]) -> None:
        self._on_open = on_open
        self._links: dict[str | None, HostLink] = {}
        self.sync(())

    def sync(self, hosts: Iterable[str]) -> None:
        wanted = {None, *hosts}
        for host in self._links.keys() - wanted:
            self._links.pop(host).close()
        for host in wanted - self._links.keys():
            link = self._links[host] = HostLink(host)
            self._on_open(link)

    def close(self) -> None:
        for link in self._links.values():
            link.close()
