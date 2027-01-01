import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from queue import Queue
from unittest.mock import Mock, patch

from mux15 import link

# The real serve() with test ops, one Python process per connection.
_HOST = '''
import os, sys, time
from mux15 import link

@link.op("echo")
def echo(value):
    return [value, os.getpid()]

@link.op("fail")
def fail():
    raise ValueError("broken")

@link.op("exit")
def leave():
    os._exit(3)

@link.op("stall")
def stall():
    time.sleep(30)

@link.op("huge")
def huge():
    return "x" * link.LIMIT

@link.feed("count")
def count(start):
    values = iter(range(start, start + 3))
    return lambda: [next(values)] * 2 if start >= 0 else []

print("Welcome to this login shell")
sys.stdout.flush()
sys.exit(link.serve())
'''


class CodecTests(unittest.TestCase):
    def test_limits_apply_in_both_directions(self):
        frame = link.encode({'id': 'a'}, 32)
        self.assertEqual(link.decode(frame, 32), {'id': 'a', 'v': 1})
        with self.assertRaises(ValueError):
            link.encode({'id': 'a' * 32}, 32)
        with self.assertRaises(ValueError):
            link.decode(b' ' * 32 + b'\n', 32)
        with self.assertRaises(OSError):
            link.decode(b'')
        for data in (b'{"v":1}', b'[]\n', b'{"v":2}\n', b'nope\n', b'[' * 100000 + b'\n'):
            with self.subTest(data=data[:10]), self.assertRaises(ValueError):
                link.decode(data)


class HostLinkTests(unittest.TestCase):
    def open(self, script=_HOST):
        self.enterContext(patch.object(link.HostLink, '_command', return_value=(sys.executable, '-c', script)))
        opened = link.HostLink()
        self.addCleanup(opened._thread.join, 5)
        self.addCleanup(opened.close)
        return opened

    def ready(self, opened):
        deadline = time.monotonic() + 5
        while opened._process is None and time.monotonic() < deadline:
            time.sleep(.01)
        return opened

    def test_call_returns_replies_and_reports_failures(self):
        opened = self.ready(self.open())
        self.assertEqual(opened.call('echo', 5, value={'a': 'é'})[0], {'a': 'é'})
        with self.assertRaisesRegex(OSError, 'broken'):
            opened.call('fail', 5)
        with self.assertRaisesRegex(OSError, 'KeyError'):
            opened.call('missing', 5)
        with self.assertRaisesRegex(OSError, 'Oversized'):
            opened.call('huge', 5)
        # A failed op leaves the link usable, including for payloads larger than a pipe.
        self.assertEqual(opened.call('echo', 5, value='x' * 1_000_000)[0], 'x' * 1_000_000)

    def test_call_times_out_and_fails_when_the_link_drops(self):
        opened = self.ready(self.open())
        with self.assertRaises(TimeoutError):
            opened.call('stall', .1)
        self.assertEqual(opened._pending, {})
        opened.close()
        opened._thread.join(5)
        with self.assertRaisesRegex(OSError, 'Link is down'):
            opened.call('echo', 5, value=1)

    def test_dropped_link_fails_the_pending_call(self):
        with self.assertRaisesRegex(OSError, 'Link closed'):
            self.ready(self.open()).call('exit', 5)

    def test_watch_delivers_events_and_replays_after_reconnect(self):
        with patch.object(link, 'RETRY_DELAY', .05):
            opened, events = self.open(), Queue()
            opened.watch('count', events.put, start=5)
            self.assertEqual([events.get(timeout=5) for _ in range(4)], [5, 5, 6, 6])
            first = opened.call('echo', 5, value=0)[1]
            with self.assertRaises(OSError):
                opened.call('exit', 5)
            deadline = time.monotonic() + 5
            while (value := events.get(timeout=5)) != 5:
                self.assertLess(time.monotonic(), deadline)
            self.assertEqual(value, 5)
            self.assertNotEqual(opened.call('echo', 5, value=0)[1], first)
            opened.close()
            opened._thread.join(5)

    def test_flooding_host_does_not_starve_other_threads(self):
        opened = self.ready(self.open('import sys\nwhile True: sys.stdout.write(\'{"v":1,"feed":"zzz"}\\n\' * 100)'))
        started = time.monotonic()
        for _ in range(20):
            time.sleep(.01)
        elapsed = time.monotonic() - started
        opened.close()
        self.assertLess(elapsed, 2)

    def test_exit_waits_a_minute_before_retrying_and_close_interrupts_the_wait(self):
        self.assertEqual(link.RETRY_DELAY, 60)
        with patch.object(link.subprocess, 'Popen', side_effect=OSError('no ssh')) as popen:
            opened = self.open()
            time.sleep(.3)
            popen.assert_called_once()
            started = time.monotonic()
            opened.close()
            opened._thread.join(5)
        self.assertFalse(opened._thread.is_alive())
        self.assertLess(time.monotonic() - started, 1)

    def test_close_ends_the_child_and_spares_its_process_group(self):
        # An SSH master shares the child's group when that child opened it.
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'master'
            opened = self.open(f'''
import os, subprocess, sys, time
master = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdout=subprocess.DEVNULL)
open({str(path) + ".tmp"!r}, "w").write(str(master.pid))
os.rename({str(path) + ".tmp"!r}, {str(path)!r})
time.sleep(60)
''')
            deadline = time.monotonic() + 5
            while not path.exists() and time.monotonic() < deadline:
                time.sleep(.01)
            master, child = int(path.read_text()), opened._process
            self.addCleanup(os.kill, master, signal.SIGKILL)
            self.assertEqual(os.getpgid(master), child.pid)
            opened.close()
            opened._thread.join(5)
            self.assertEqual(child.returncode, -signal.SIGTERM)
            os.kill(master, 0)

    def test_remote_command_runs_link_over_batch_ssh(self):
        opened = object.__new__(link.HostLink)
        opened.host = 'me@dev'
        with patch('mux15.sessions.ssh_command', side_effect=lambda *args, batch=False: (batch, args)):
            batch, command = opened._command()
        self.assertTrue(batch)
        self.assertEqual(command[:2], ('-T', 'me@dev'))
        self.assertTrue(command[2].startswith('exec '))
        self.assertIn('link', command[2])


class ServeTests(unittest.TestCase):
    def test_real_command_exits_on_eof_while_a_feed_is_active(self):
        with tempfile.TemporaryDirectory() as directory:
            process = subprocess.Popen([sys.executable, '-m', 'mux15', 'link'], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, env={**os.environ, 'MUX15_AGENTS_DIR': directory})
            process.stdin.write(link.encode({'id': 'a', 'op': 'watch', 'feed': 'requests', 'params': {'server': 'default'}}))
            process.stdin.flush()
            self.assertEqual(link.decode(process.stdout.readline()), {'id': 'a', 'result': None, 'v': 1})
            process.stdin.close()
            self.assertEqual(process.wait(5), 0)
            process.stdout.close()


class LinkPoolTests(unittest.TestCase):
    def test_sync_keeps_the_local_link_and_tracks_available_hosts(self):
        opened = []
        with patch.object(link, 'HostLink', side_effect=lambda host: Mock(host=host)):
            pool = link.LinkPool(opened.append)
            pool.sync(['a', 'b'])
            pool.sync(iter(['b', 'c']))
        by_host = {item.host: item for item in opened}
        self.assertEqual(len(opened), 4)
        self.assertEqual(set(by_host), {None, 'a', 'b', 'c'})
        by_host['a'].close.assert_called_once_with()
        by_host[None].close.assert_not_called()
        pool.close()
        for item in opened:
            item.close.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
