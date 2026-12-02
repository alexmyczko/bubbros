"""The meta-server address setting, and a local meta-server end to end.

No network beyond 127.0.0.1."""

import errno
import io
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.request

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir)
sys.path[:0] = [ROOT, os.path.join(ROOT, 'common'),
                os.path.join(ROOT, 'metaserver')]

from common import configfile
from common.msgstruct import message, decodemessage, HOSTNAME, PROTOCOL_VERSION
from metaserver import metaclient
from metaserver.metastruct import (MMSG_INFO, MMSG_START, MMSG_LIST,
                                   RMSG_LIST, encodedict, decodedict,
                                   RMSG_START, START_OK, START_UNAVAILABLE,
                                   START_REFUSED)


def free_port(kind=socket.SOCK_STREAM):
    s = socket.socket(socket.AF_INET, kind)
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


def meta_port():
    # a port free for TCP and for UDP: the meta-server takes both
    while True:
        port = free_port()
        u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            u.bind(('', port))
        except OSError:
            continue
        finally:
            u.close()
        return port


class Setting(unittest.TestCase):
    """metaclient.address(): environment first, then the config file."""

    def setUp(self):
        self.saved_env = os.environ.pop(metaclient.ENVIRON_VAR, None)
        self.saved_path = configfile.path
        fd, self.cfg = tempfile.mkstemp()
        os.close(fd)
        configfile.path = lambda sourcedir: self.cfg

    def tearDown(self):
        configfile.path = self.saved_path
        os.unlink(self.cfg)
        os.environ.pop(metaclient.ENVIRON_VAR, None)
        if self.saved_env is not None:
            os.environ[metaclient.ENVIRON_VAR] = self.saved_env

    def write_cfg(self, value):
        with open(self.cfg, 'w') as f:
            f.write(repr({HOSTNAME: {'metaserver': value}}))

    def test_public_list_by_default(self):
        self.assertEqual(metaclient.address(), ('bubble.aiei.ch', 8055, 8050))

    def test_default_without_config_file(self):
        configfile.path = lambda sourcedir: self.cfg + '.missing'
        self.assertEqual(metaclient.address(), ('bubble.aiei.ch', 8055, 8050))

    def test_empty_environment_means_none(self):
        os.environ[metaclient.ENVIRON_VAR] = ''
        self.assertIsNone(metaclient.address())

    def test_forms(self):
        p = metaclient.parse_address
        self.assertEqual(p('h'), ('h', 8055, 8050))
        self.assertEqual(p('h:1'), ('h', 1, 8050))
        self.assertEqual(p('h:1:2'), ('h', 1, 2))
        self.assertIsNone(p(''))
        for bad in ('h:x', ':1', 'h:1:2:3', 'h:99999', 'h:0', 'h:1:70000'):
            self.assertRaises(ValueError, p, bad)

    def test_config_file(self):
        self.write_cfg('meta.example.org:9000')
        self.assertEqual(metaclient.address(), ('meta.example.org', 9000, 8050))

    def test_environment_wins(self):
        self.write_cfg('meta.example.org:9000')
        os.environ[metaclient.ENVIRON_VAR] = 'other.example.org'
        self.assertEqual(metaclient.address(), ('other.example.org', 8055, 8050))

    def test_empty_field_means_none(self):
        self.write_cfg('')
        self.assertIsNone(metaclient.address())

    def test_bad_value_means_none(self):
        os.environ[metaclient.ENVIRON_VAR] = 'h:notaport'
        self.assertIsNone(metaclient.address())

    def test_unreachable_is_quick(self):
        addr = ('127.0.0.1', free_port(), 1)     # nothing listens there
        start = time.monotonic()
        self.assertIsNotNone(metaclient.reachable(addr))
        self.assertIsNone(metaclient.connect([], addr))
        self.assertLess(time.monotonic() - start, 2 * metaclient.CONNECT_TIMEOUT)


class NoMetaServer(unittest.TestCase):

    def test_join_gives_up_cleanly(self):
        # nothing answers: not the meta-server, not the game
        errors = []
        old_hook = sys.unraisablehook
        sys.unraisablehook = errors.append
        self.addCleanup(setattr, sys, 'unraisablehook', old_hook)
        metaserver = ('127.0.0.1', free_port(), 1)
        game = '127.0.0.1:%d' % free_port()
        c = metaclient.MetaClientCli(game, None, metaserver)
        self.assertRaises(SystemExit, c.run)    # "failed to connect"
        time.sleep(0.5)                  # let the helper threads end
        self.assertEqual([e.exc_value for e in errors], [])


class DirectJoin(unittest.TestCase):

    def test_cannot_connect(self):
        # Client.py host:port: one line why, and exit status 1
        import subprocess
        port = free_port()
        p = subprocess.run([sys.executable,
                            os.path.join(ROOT, 'display', 'Client.py'),
                            '127.0.0.1:%d' % port],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 1)
        # the lines of a join all go to the errors, as through the
        # meta-server
        self.assertIn('connecting to 127.0.0.1:%d...' % port, p.stderr)
        self.assertIn('*** cannot connect to 127.0.0.1:%d: ' % port,
                      p.stderr)
        self.assertNotIn('Traceback', p.stderr)
        self.assertEqual(p.stdout, '')

    def test_fixed_udp_port_taken(self):
        # --port UDP=N where N is taken: one line why, and exit status 1,
        # before any join
        import subprocess
        taken = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(taken.close)
        taken.bind(('', 0))
        port = taken.getsockname()[1]
        p = subprocess.run([sys.executable,
                            os.path.join(ROOT, 'display', 'Client.py'),
                            '--port', 'UDP=%d' % port, '127.0.0.1:1'],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 1)
        self.assertIn('*** cannot use UDP port %d: ' % port, p.stderr)
        self.assertNotIn('connecting to', p.stderr)
        self.assertNotIn('Traceback', p.stderr)

    def test_meta_server_option(self):
        # --metaserver=ADDRESS: -m with that meta-server, not the one set
        import subprocess
        port = free_port()
        env = dict(os.environ, BUBBROS_METASERVER='192.0.2.1:1')
        p = subprocess.run([sys.executable,
                            os.path.join(ROOT, 'display', 'Client.py'),
                            '--metaserver=127.0.0.1:%d' % port],
                           capture_output=True, text=True, timeout=30,
                           env=env)
        self.assertIn('*** cannot contact meta-server 127.0.0.1:%d' % port,
                      p.stderr)
        self.assertNotIn('192.0.2.1', p.stderr)
        p = subprocess.run([sys.executable,
                            os.path.join(ROOT, 'display', 'Client.py'),
                            '--metaserver=a:b:c:d'],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 2)
        self.assertIn("bad meta-server address 'a:b:c:d'", p.stderr)

    def test_lan_game_through_its_meta_server(self):
        # a game found by LAN ping, whose answer says it is joined through
        # a meta-server: joined through that one, else directly
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            'Client', os.path.join(ROOT, 'display', 'Client.py'))
        client = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(client)
        calls = []
        with mock.patch.object(client, 'directconnect',
                               lambda addr: calls.append(('direct', addr))), \
             mock.patch.object(client, 'metaconnect',
                               lambda key, meta: calls.append((key, meta))):
            client.lanconnect((('10.0.0.5', 8000), None))
            client.lanconnect((('203.0.113.7', 8000),
                               ('meta.example.org', 8055)))
        self.assertEqual(calls, [('direct', ('10.0.0.5', 8000)),
                                 ('203.0.113.7:8000',
                                  ('meta.example.org', 8055))])

    def test_fixed_udp_port_bound_at_once(self):
        # Client.py --port UDP=N: N is bound before anything else, and the
        # join, then the frames, take that socket
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            'Client', os.path.join(ROOT, 'display', 'Client.py'))
        client = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(client)
        port = free_port(socket.SOCK_DGRAM)
        self.addCleanup(metaclient.PORTS.pop, '*udpsock*', None)
        client.bindudpport(port)
        sock, addr = metaclient.PORTS['*udpsock*']
        self.addCleanup(sock.close)
        self.assertEqual((sock.getsockname()[1], addr), (port, ('', port)))
        other = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(other.close)
        with self.assertRaises(OSError):
            other.bind(('', port))              # held

    def test_connected(self):
        import importlib.util, io
        spec = importlib.util.spec_from_file_location(
            'Client', os.path.join(ROOT, 'display', 'Client.py'))
        client = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(client)
        game = socket.socket()
        self.addCleanup(game.close)
        game.bind(('127.0.0.1', 0))
        game.listen(1)
        err, out = io.StringIO(), io.StringIO()
        with mock.patch.object(client, 'buildcolors', lambda: None), \
             mock.patch('sys.stderr', err), mock.patch('sys.stdout', out):
            s, addr = client.directconnect(game.getsockname())
        self.addCleanup(s.close)
        self.assertIsNone(s.gettimeout())       # blocking again
        self.assertIn('connected: direct TCP', err.getvalue())
        self.assertEqual(out.getvalue(), '')

    def test_time_limit(self):
        # a SYN that is never answered: given up after JOIN_TIMEOUT, as a
        # join through the meta-server, not after the system's time-out
        import importlib.util, io
        spec = importlib.util.spec_from_file_location(
            'Client', os.path.join(ROOT, 'display', 'Client.py'))
        client = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(client)
        timeouts = []
        class Unanswered:
            def __init__(self, *args):
                pass
            def settimeout(self, t):
                timeouts.append(t)
            def connect(self, addr):
                raise socket.timeout('timed out')
        err = io.StringIO()
        with mock.patch('socket.socket', Unanswered), \
             mock.patch.object(client, 'buildcolors', lambda: None), \
             mock.patch('sys.stderr', err), mock.patch('sys.stdout', io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                client.directconnect(('192.0.2.1', 8000))
        self.assertEqual(cm.exception.code, 1)
        self.assertEqual(timeouts, [metaclient.JOIN_TIMEOUT])
        self.assertIn('*** cannot connect to 192.0.2.1:8000: timed out',
                      err.getvalue())


class MetaServerHelpers:
    """Meta-servers that do not work, a shorter connection timeout."""

    def setUp(self):
        self.saved = metaclient.CONNECT_TIMEOUT
        metaclient.CONNECT_TIMEOUT = 0.5
        self.addCleanup(setattr, metaclient, 'CONNECT_TIMEOUT', self.saved)

    def keep(self, s):
        self.addCleanup(s.close)
        return s

    def no_answer(self):
        """An address that never answers a connection: the backlog of
        this socket is full.  (Where the system refuses instead, the
        tests still pass, only quicker.)"""
        l = self.keep(socket.socket())
        l.bind(('127.0.0.1', 0))
        l.listen(0)
        for i in range(4):
            c = self.keep(socket.socket())
            c.setblocking(False)
            try:
                c.connect(l.getsockname())
            except (BlockingIOError, OSError):
                pass
        time.sleep(0.1)
        return l.getsockname() + (1,)


class Registration(MetaServerHelpers, unittest.TestCase):
    """A game server's listing goes through a thread of its own: the game
    never waits for the meta-server, and the thread tries again when the
    meta-server cannot be reached or the connection is lost.  It sends its
    MMSG_START, and its MMSG_INFO only after the meta-server's answer."""

    def setUp(self):
        MetaServerHelpers.setUp(self)
        saved = metaclient.RETRY_DELAYS
        metaclient.RETRY_DELAYS = (0.5,)
        self.addCleanup(setattr, metaclient, 'RETRY_DELAYS', saved)
        saved = os.environ.get(metaclient.ENVIRON_VAR)
        def restore():
            if saved is None:
                os.environ.pop(metaclient.ENVIRON_VAR, None)
            else:
                os.environ[metaclient.ENVIRON_VAR] = saved
        self.addCleanup(restore)

    def use(self, addr):
        os.environ[metaclient.ENVIRON_VAR] = '%s:%d:%d' % addr

    def registrar(self, info=b'listing', start=b'+'):
        class Game:
            metastatus = None
        self.game = Game()
        r = metaclient.Registrar(self.game, info, start)
        metaclient.metaclisrv = r
        self.addCleanup(setattr, metaclient, 'metaclisrv', None)
        self.addCleanup(r.stop)
        return r

    def metaserver(self, port=0):
        l = self.keep(socket.socket())
        l.bind(('127.0.0.1', port))
        l.listen(5)
        l.settimeout(5)
        return l

    def accept(self, l, status=START_OK, version=PROTOCOL_VERSION,
               start=b'+'):
        # a meta-server that answers the MMSG_START so (status None: an
        # older one, it does not answer)
        c = self.keep(l.accept()[0])
        c.settimeout(5)
        self.receive(c, start)
        if status is not None:
            c.sendall(message(RMSG_START, status, version))
        return c

    def receive(self, c, data):
        buf = b''
        while len(buf) < len(data):
            more = c.recv(4096)
            self.assertTrue(more, 'connection closed')
            buf += more
        self.assertEqual(buf, data)

    def wait_status(self, status, timeout=5):
        end = time.monotonic() + timeout
        while self.game.metastatus != status and time.monotonic() < end:
            time.sleep(0.02)
        self.assertEqual(self.game.metastatus, status)

    def test_listing_and_updates(self):
        l = self.metaserver()
        self.use(l.getsockname() + (1,))
        r = self.registrar(b'listing 1')
        c = self.accept(l)
        self.receive(c, b'listing 1')
        self.wait_status('listed')
        r.update(b'listing 2', b'+')
        self.receive(c, b'listing 2')       # MMSG_START once per connection
        r.send(b'traceback')
        self.receive(c, b'traceback')

    def test_info_only_after_the_answer(self):
        saved = metaclient.START_TIMEOUT
        metaclient.START_TIMEOUT = 1.0
        self.addCleanup(setattr, metaclient, 'START_TIMEOUT', saved)
        l = self.metaserver()
        self.use(l.getsockname() + (1,))
        self.registrar()
        c = self.accept(l, None)
        c.settimeout(0.3)
        self.assertRaises(socket.timeout, c.recv, 100)
        c.settimeout(5)
        c.sendall(message(RMSG_START, START_OK, PROTOCOL_VERSION))
        self.receive(c, b'listing')
        self.wait_status('listed')

    def test_messages_from_the_metaserver(self):
        from metaserver.metastruct import RMSG_PING, RMSG_PONG, MMSG_ROUTE
        l = self.metaserver()
        self.use(l.getsockname() + (1,))
        self.registrar(b'')
        c = self.accept(l)                  # (the ping may come with it)
        c.sendall(message(RMSG_PING, b'1.2.3.4:5', b'7.5'))
        buf = b''
        while decodemessage(buf)[0] is None:
            buf += c.recv(4096)
        msg = decodemessage(buf)[0]
        self.assertEqual(msg[:3], (MMSG_ROUTE, b'1.2.3.4:5', RMSG_PONG))

    def test_connection_lost(self):
        l = self.metaserver()
        self.use(l.getsockname() + (1,))
        r = self.registrar(b'listing 1')
        c = self.accept(l)
        self.receive(c, b'listing 1')
        c.close()
        self.wait_status('unreachable')
        r.update(b'listing 2', b'+')
        c = self.accept(l)                  # it tries again, START again
        self.receive(c, b'listing 2')       # with the latest listing
        self.wait_status('listed')

    def test_no_answer_does_not_wait(self):
        self.use(self.no_answer())
        start = time.monotonic()
        r = self.registrar()
        for i in range(5):
            r.update(b'listing', b'+')
        self.assertLess(time.monotonic() - start, 0.1)
        self.wait_status('unreachable',
                         metaclient.CONNECT_TIMEOUT + 2)

    def test_metaserver_comes_back(self):
        port = free_port()
        self.use(('127.0.0.1', port, 1))
        self.registrar()
        self.wait_status('unreachable')
        l = self.metaserver(port)
        c = self.accept(l)
        self.receive(c, b'listing')
        self.wait_status('listed')

    def test_tries_again_less_often(self):
        # after a loss or a failed attempt: soon, then less and less often
        metaclient.RETRY_DELAYS = (0.2, 0.4, 0.8)
        port = free_port()
        self.use(('127.0.0.1', port, 1))
        tries = []
        real = metaclient.create_connection
        def connect(addr, timeout):
            tries.append(time.monotonic())
            return real(addr, timeout)
        with mock.patch.object(metaclient, 'create_connection', connect), \
                mock.patch('sys.stderr'):
            r = self.registrar()
            time.sleep(2.5)
            r.stop()
        gaps = [b - a for a, b in zip(tries, tries[1:])]
        for gap, delay in zip(gaps, (0.2, 0.4, 0.8, 0.8)):
            self.assertAlmostEqual(gap, delay, delta=0.1)
        self.assertGreaterEqual(len(gaps), 4)

    def test_after_a_lost_connection(self):
        # the first try after the loss waits the first delay, the next one
        # the second, and so on
        metaclient.RETRY_DELAYS = (0.2, 0.4, 0.8)
        l = self.metaserver()
        self.use(l.getsockname() + (1,))
        tries = []
        real = metaclient.create_connection
        def connect(addr, timeout):
            tries.append(time.monotonic())
            return real(addr, timeout)
        with mock.patch.object(metaclient, 'create_connection', connect), \
                mock.patch('sys.stderr'):
            r = self.registrar()
            c = self.accept(l)
            self.receive(c, b'listing')
            l.close()               # gone: the next tries fail
            lost = time.monotonic()
            c.close()
            time.sleep(1.8)
            r.stop()
        gaps = [tries[1] - lost] + [b - a for a, b in zip(tries[1:],
                                                           tries[2:])]
        for gap, delay in zip(gaps, (0.2, 0.4, 0.8)):
            self.assertAlmostEqual(gap, delay, delta=0.1)
        self.assertGreaterEqual(len(gaps), 3)

    def not_listed(self, c, status):
        # closed without a listing, and not tried again
        self.assertEqual(c.recv(100), b'')
        self.wait_status(status)
        time.sleep(1.2)                 # more than RETRY_DELAYS
        self.assertEqual(self.game.metastatus, status)

    def test_newer_metaserver(self):
        l = self.metaserver()
        self.use(l.getsockname() + (1,))
        self.registrar()
        c = self.accept(l, START_OK, PROTOCOL_VERSION + 1)
        self.receive(c, b'listing')
        self.wait_status('listed')

    def given_up(self, status, version, state):
        l = self.metaserver()
        self.use(l.getsockname() + (1,))
        with mock.patch('sys.stderr', io.StringIO()):
            self.registrar()
            c = self.accept(l, status, version)
            l.settimeout(0.1)
            self.not_listed(c, state)
            self.assertRaises(socket.timeout, l.accept)

    def test_older_metaserver(self):
        self.given_up(START_OK, PROTOCOL_VERSION - 1, 'outofdate')

    def test_refused(self):
        self.given_up(START_REFUSED, PROTOCOL_VERSION, 'refused')

    def test_no_answer(self):
        # a meta-server held up, or one older than 4 (which lists the game
        # on MMSG_START and does not answer): tried again, as an
        # unreachable one
        saved = metaclient.START_TIMEOUT
        metaclient.START_TIMEOUT = 0.3
        self.addCleanup(setattr, metaclient, 'START_TIMEOUT', saved)
        l = self.metaserver()
        self.use(l.getsockname() + (1,))
        with mock.patch('sys.stderr', io.StringIO()):
            self.registrar()
            c = self.accept(l, None)
            self.assertEqual(c.recv(100), b'')
            self.wait_status('noanswer')
            c = self.accept(l)              # tried again: answered now
            self.receive(c, b'listing')
            self.wait_status('listed')

    def test_unknown_status(self):
        # as refused
        self.given_up(99, PROTOCOL_VERSION, 'refused')

    def test_not_a_metaserver(self):
        # e.g. a web server: not our messages
        l = self.metaserver()
        self.use(l.getsockname() + (1,))
        err = io.StringIO()
        with mock.patch('sys.stderr', err):
            self.registrar()
            c = self.keep(l.accept()[0])
            c.settimeout(5)
            self.receive(c, b'+')
            c.sendall(b'HTTP/1.1 400 Bad Request\r\nContent-Type: '
                      b'text/html\r\nConnection: close\r\n\r\n'
                      b'<html><body>Bad Request</body></html>')
            l.settimeout(0.1)
            self.not_listed(c, 'notmeta')
            self.assertRaises(socket.timeout, l.accept)
            # the same with a reply too short for a message, then closed
            self.game.metastatus = None
            self.use(l.getsockname() + (2,))    # another address
            l.settimeout(5)
            c = self.keep(l.accept()[0])
            c.settimeout(5)
            self.receive(c, b'+')
            c.sendall(b'HTTP/1.1 400\r\n\r\n')
            c.close()
            self.wait_status('notmeta')

    def test_temporarily_unavailable(self):
        # tried again, as an unreachable meta-server
        l = self.metaserver()
        self.use(l.getsockname() + (1,))
        err = io.StringIO()
        with mock.patch('sys.stderr', err):
            self.registrar()
            c = self.accept(l, START_UNAVAILABLE)
            self.assertEqual(c.recv(100), b'')
            self.wait_status('unavailable')
            c = self.accept(l, START_UNAVAILABLE)
            self.assertEqual(c.recv(100), b'')
            c = self.accept(l)
            self.receive(c, b'listing')
            self.wait_status('listed')

    def test_another_metaserver_after_one_given_up(self):
        old = self.metaserver()
        self.use(old.getsockname() + (1,))
        with mock.patch('sys.stderr', io.StringIO()):
            r = self.registrar()
            self.not_listed(self.accept(old, START_REFUSED), 'refused')
            new = self.metaserver()
            self.use(new.getsockname() + (1,))
            r.update(b'listing', b'+')  # the game registers again
            c = self.accept(new)
            self.receive(c, b'listing')
            self.wait_status('listed')
            # back to the first one: tried again, as another address
            self.use(old.getsockname() + (1,))
            new.close()
            c.close()
            self.not_listed(self.accept(old, START_REFUSED), 'refused')

    def test_lost_before_the_answer(self):
        # as any lost connection: tried again
        l = self.metaserver()
        self.use(l.getsockname() + (1,))
        with mock.patch('sys.stderr', io.StringIO()):
            self.registrar()
            self.accept(l, None).close()
            self.wait_status('unreachable')
            c = self.accept(l)
            self.receive(c, b'listing')
            self.wait_status('listed')

    def test_stop(self):
        l = self.metaserver()
        self.use(l.getsockname() + (1,))
        r = self.registrar()
        c = self.accept(l)
        self.receive(c, b'listing')
        r.stop()                    # the meta-server drops the listing
        self.assertEqual(c.recv(100), b'')


class Listing(unittest.TestCase):

    def test_protocol_version(self):
        # the meta-server introduces clients only to servers of protocol 4
        # and up (see Introduction)
        from metaserver.metastruct import decodedict, PROTOCOL_VERSION
        fake = mock.Mock()
        fake.displaysockport.side_effect = lambda s: 1234
        fake.joined_hooks = []
        updates = []
        class Registrar:
            def __init__(self, game, info, start):
                updates.append((info, start))
        game = mock.Mock(FnDesc='x')
        game.FnExtraDesc.return_value = 'y'
        with mock.patch.dict(sys.modules, {'gamesrv': fake}), \
             mock.patch.object(metaclient, 'Registrar', Registrar), \
             mock.patch.object(metaclient, 'metaclisrv', None):
            metaclient.meta_register(game)
        info, start = updates[0]
        msg = decodemessage(info)[0]
        self.assertEqual(msg[0], MMSG_INFO)
        self.assertEqual(decodedict(msg[1])['protocol'], PROTOCOL_VERSION)
        self.assertEqual(decodemessage(start)[0],
                         (MMSG_START, 1234, PROTOCOL_VERSION))
        self.assertGreaterEqual(PROTOCOL_VERSION, 4)


class LocalMetaServer(unittest.TestCase):
    """metaserver/metaserver.py in a thread: a game server registers, and
    both the protocol and the web page list it."""

    @classmethod
    def setUpClass(cls):
        import importlib.util       # metaserver/metaserver.py, not the package
        spec = importlib.util.spec_from_file_location(
            'metaserver_main', os.path.join(ROOT, 'metaserver', 'metaserver.py'))
        ms_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ms_module)
        cls.ms = ms_module
        cls.port, cls.http = meta_port(), free_port()
        ms_module.metaserver = ms_module.MetaServer(cls.port)
        ms_module.openhttpsocket(cls.http)
        threading.Thread(target=ms_module.mainloop, daemon=True).start()

    def test_register_and_list(self):
        addr = ('127.0.0.1', self.port, self.http)
        self.assertIsNone(metaclient.reachable(addr))
        game = metaclient.connect([], addr)
        game.sendall(message(MMSG_INFO, encodedict({'desc': b'Test game'})) +
                     message(MMSG_START, 12345))
        time.sleep(0.5)
        # the protocol: what Client.py -m lists
        q = metaclient.connect([], addr)
        q.sendall(message(MMSG_LIST))
        buf = b''
        while decodemessage(buf)[0] is None:
            buf += q.recv(8192)
        q.close()
        msg = decodemessage(buf)[0]
        self.assertEqual(msg[0], RMSG_LIST)
        entries = decodedict(msg[1])
        self.assertEqual(len(entries), 1)
        self.assertTrue(list(entries)[0].endswith(':12345'))
        # the web page the "Internet servers page" link leads to
        page = urllib.request.urlopen(metaclient.list_url(addr) + '?join=x',
                                      timeout=5).read().decode('latin-1')
        self.assertIn('Test game', page)
        game.close()


class UdpConnectAttempt(unittest.TestCase):
    # The client's UDP connection attempt reads the UDP socket that the
    # game then uses for its frames, when another connection won.

    def setUp(self):
        self.cli = metaclient.MetaClientCli('127.0.0.1:1', None,
                                            ('127.0.0.1', free_port()))
        self.cli.routemsg = lambda *args: None
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(('127.0.0.1', 0))
        self.addCleanup(self.sock.close)
        metaclient.PORTS['*udpsock*'] = self.sock, self.sock.getsockname()
        self.addCleanup(metaclient.PORTS.pop, '*udpsock*', None)
        self.sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(self.sender.close)
        self.stop = threading.Event()
        self.addCleanup(self.stop.set)

    def frames(self):
        # the frames of the game, arriving all the time
        def send():
            while not self.stop.is_set():
                try:
                    self.sender.sendto(b'\x80frame', self.sock.getsockname())
                except OSError:
                    return
                time.sleep(0.02)
        threading.Thread(target=send, daemon=True).start()

    def attempt(self, timeout):
        t = threading.Thread(target=self.cli.attempt_udp_connect,
                             args=(time.monotonic() + 10,), daemon=True)
        t0 = time.monotonic()
        t.start()
        t.join(timeout)
        self.assertFalse(t.is_alive(), 'still reading the socket')
        return time.monotonic() - t0

    def test_stops_when_another_connection_won(self):
        self.frames()
        threading.Timer(0.3, setattr, (self.cli, 'resultsocket',
                                       object())).start()
        self.assertLess(self.attempt(5.0), 1.5)

    def test_stops_when_the_game_closes_the_socket(self):
        self.frames()
        threading.Timer(0.3, self.sock.close).start()
        self.attempt(5.0)


class UdpHandshake(unittest.TestCase):
    """The stream over UDP's handshake between a server and a client,
    when its packets are lost."""

    def join(self, wrap_server, wrap_client):
        # a join with the plain request, which the meta-server passes on;
        # wrap_*(sock): what that side's socket loses.  Returns the two
        # ends of the stream (None for a side that has none).
        joined = []
        server_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(server_sock.close)
        server_sock.bind(('127.0.0.1', 0))
        lossy = wrap_server(server_sock)
        class Endpoint:
            def open_peer(self, addr):
                server_sock.connect(addr)
                return lossy
        class Game:
            def udp_endpoint(self):
                return Endpoint()
            def newclient_threadsafe(self, sock, addr, how):
                joined.append(sock)
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        srv = metaclient.MetaClientSrv(a, Game())
        cli = metaclient.MetaClientCli('127.0.0.1:1', None,
                                       ('127.0.0.1', free_port()))
        def routemsg(code, secret, port, version):
            srv.udp_request(('127.0.0.1', port), secret, 'asks')
        cli.routemsg = routemsg
        csock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(csock.close)
        csock.bind(('127.0.0.1', 0))
        metaclient.PORTS['*udpsock*'] = wrap_client(csock), csock.getsockname()
        self.addCleanup(metaclient.PORTS.pop, '*udpsock*', None)
        cli.attempt_udp_connect(time.monotonic() + 6.0)
        # the game runs the client's stream: it repeats what is lost
        deadline = time.monotonic() + 12.0
        while not joined and time.monotonic() < deadline:
            if cli.resultsocket is None:
                break
            if cli.resultsocket.wait(0.05):
                self.assertEqual(cli.resultsocket.recv(), b'')
        return cli.resultsocket, (joined[0] if joined else None)

    def test_lost_packet_is_sent_again(self):
        from socketoverudp import SOU_RANGE_START, SOU_RANGE_STOP
        class LoseFirstStreamPacket:
            # the server's socket: its first packet of the stream is lost
            def __init__(self, sock):
                self.sock = sock
                self.lost = False
            def send(self, data):
                if (not self.lost and
                        SOU_RANGE_START <= data[0] < SOU_RANGE_STOP):
                    self.lost = True
                    return len(data)
                return self.sock.send(data)
            def __getattr__(self, name):
                return getattr(self.sock, name)
        wrapped = []
        def wrap(sock):
            wrapped.append(LoseFirstStreamPacket(sock))
            return wrapped[0]
        client, server = self.join(wrap, lambda sock: sock)
        self.assertTrue(wrapped[0].lost)
        self.assertIsNotNone(client)
        self.assertIsNotNone(server)

    def test_random_loss(self):
        # 20% of the packets of each side lost: every join gets through,
        # and the stream then carries what each side sends
        from lossy import Lossy
        for seed in range(6):
            with self.subTest(seed=seed):
                client, server = self.join(
                    lambda sock: Lossy(sock, 0.2, 2 * seed),
                    lambda sock: Lossy(sock, 0.2, 2 * seed + 1))
                self.assertIsNotNone(client)
                self.assertIsNotNone(server)
                client.sendall(b'from the client')
                server.sendall(b'from the server')
                got = {client: b'', server: b''}
                deadline = time.monotonic() + 10.0
                while (len(got[client]) < 15 or len(got[server]) < 15) \
                        and time.monotonic() < deadline:
                    for side in (client, server):
                        if side.wait(0.02):
                            got[side] += side.recv()
                self.assertEqual(got[server], b'from the client')
                self.assertEqual(got[client], b'from the server')
                client.close()
                server.close()


class UdpHandshakeClosed(unittest.TestCase):
    """A client that closes its side in the middle of the handshake: the
    server's handshake ends, and forgets that join."""

    def test_closed_in_the_middle(self):
        from socketoverudp import SocketOverUdp
        server_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(server_sock.close)
        server_sock.bind(('127.0.0.1', 0))
        csock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(csock.close)
        csock.bind(('127.0.0.1', 0))
        caddr = csock.getsockname()
        class Endpoint:
            def open_peer(self, addr):
                server_sock.connect(addr)
                return server_sock
        class Game:
            def udp_endpoint(self):
                return Endpoint()
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        srv = metaclient.MetaClientSrv(a, Game())
        done = threading.Event()
        def accept(addr, secret, join):
            try:
                metaclient.MetaClientSrv.udp_accept(srv, addr, secret, join)
            finally:
                done.set()
        srv.udp_accept = accept
        srv.udp_request(caddr, 1234, 'asks')
        csock.settimeout(5)
        packet, addr = csock.recvfrom(200)          # the server's 'B'
        self.assertEqual(packet[:3], b'B' + bytes([1234 & 0xFF, 1234 >> 8]))
        csock.connect(addr)
        sock = SocketOverUdp(csock, (1234, packet[3] | (packet[4] << 8)))
        sock.sendall(b'[bnb c->s]' + packet[3:5])   # 2 bytes short
        sock.flush()
        time.sleep(0.3)
        sock.close()                                # the end-of-connexion
        self.assertTrue(done.wait(5), 'the handshake still waits')
        self.assertNotIn(caddr, srv.udpjoins)


class UdpAsks(unittest.TestCase):
    """The stream over UDP asks the server again, with the same secret,
    while it listens: until a handshake would not fit in before the
    client gives up."""

    def test_asks_again_while_listening(self):
        cli = metaclient.MetaClientCli('127.0.0.1:1', None,
                                       ('127.0.0.1', free_port()))
        asks = []
        cli.routemsg = lambda code, secret, port, version: asks.append(
            (time.monotonic(), secret, version))
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(sock.close)
        sock.bind(('127.0.0.1', 0))
        metaclient.PORTS['*udpsock*'] = sock, sock.getsockname()
        self.addCleanup(metaclient.PORTS.pop, '*udpsock*', None)
        t0 = time.monotonic()
        cli.attempt_udp_connect(t0 + 4.5)
        self.assertAlmostEqual(time.monotonic() - t0, 4.5, delta=0.2)
        self.assertEqual(len(asks), 3)          # at 0, 2 and 4 s
        self.assertEqual(len(set(secret for t, secret, v in asks)), 1)
        # with our protocol version, for a newer server
        self.assertEqual(set(v for t, secret, v in asks),
                         {metaclient.PROTOCOL_VERSION})
        for i, (t, secret, v) in enumerate(asks):
            self.assertAlmostEqual(t - t0, i * metaclient.UDP_ASK_AGAIN,
                                   delta=0.2)


    def test_asks_introduction_again_until_answered(self):
        # the server's probe for an introduction is a UDP packet: lost,
        # the meta-server never answers
        from metaserver.metastruct import MMSG_PUNCH
        cli = metaclient.MetaClientCli('127.0.0.1:1', None,
                                       ('127.0.0.1', free_port()))
        cli.s = True
        cli.udpshown = True
        cli.metaversion = 4
        cli.routemsg = lambda code, secret, port, version: None
        cli.recvlock = threading.Lock()
        cli._readnextmsg = lambda blocking: None
        intros = []
        cli.sendmsg = lambda data: intros.append(
            (time.monotonic(), decodemessage(data)[0]))
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(sock.close)
        sock.bind(('127.0.0.1', 0))
        metaclient.PORTS['*udpsock*'] = sock, sock.getsockname()
        self.addCleanup(metaclient.PORTS.pop, '*udpsock*', None)
        def answer():
            time.sleep(1.25)
            cli.punchreply = (b'127.0.0.1', free_port())
        threading.Thread(target=answer, daemon=True).start()
        t0 = time.monotonic()
        cli.attempt_udp_connect(t0 + 3.0)
        self.assertEqual(len(intros), 3)    # at 0, 0.5 and 1 s, then answered
        for i, (t, msg) in enumerate(intros):
            self.assertEqual(msg[0], MMSG_PUNCH)
            self.assertAlmostEqual(t - t0, i * metaclient.PUNCH_ASK_AGAIN,
                                   delta=0.1)
        self.assertEqual(len(set(msg[2] for t, msg in intros)), 1)
        self.assertEqual(set(msg[3] for t, msg in intros),
                         {metaclient.PROTOCOL_VERSION})

    def test_no_introduction_from_older_metaserver(self):
        # its address answer said no version: it would not know MMSG_PUNCH
        cli = metaclient.MetaClientCli('127.0.0.1:1', None,
                                       ('127.0.0.1', free_port()))
        cli.s = True
        cli.udpshown = True
        asks = []
        cli.routemsg = lambda *args: asks.append(args)
        intros = []
        cli.sendmsg = intros.append
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(sock.close)
        sock.bind(('127.0.0.1', 0))
        metaclient.PORTS['*udpsock*'] = sock, sock.getsockname()
        self.addCleanup(metaclient.PORTS.pop, '*udpsock*', None)
        cli.attempt_udp_connect(time.monotonic() + 1.0)
        self.assertEqual(intros, [])
        self.assertEqual(len(asks), 1)      # the plain request still goes

class Errors(unittest.TestCase):
    """What the stream over UDP does when its sockets fail, or when
    another thread reads the connection to the meta-server."""

    def test_reading_while_another_thread_reads(self):
        # that thread takes in the answers: not blocking, we do not wait
        # for it (it may wait for a message that only we would ask for)
        import _thread
        cli = metaclient.MetaClientCli('127.0.0.1:1', None,
                                       ('127.0.0.1', free_port()))
        cli.recvlock = _thread.allocate_lock()
        cli.recvlock.acquire()          # the other thread
        self.addCleanup(cli.recvlock.release)
        t = threading.Thread(target=cli._readnextmsg, args=(False,),
                             daemon=True)
        t.start()
        t.join(1.0)
        self.assertFalse(t.is_alive())

    def test_fixed_port_goes_to_the_frames(self):
        # the fixed port that Client.py bound: the stream over UDP uses
        # that socket, and if another way wins, or later, the frames take
        # it too (see pclient.py)
        for won in (True, False):
            with self.subTest(won=won):
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self.addCleanup(sock.close)
                sock.bind(('', 0))
                port = sock.getsockname()[1]
                metaclient.PORTS['*udpsock*'] = sock, ('', port)
                self.addCleanup(metaclient.PORTS.pop, '*udpsock*', None)
                cli = metaclient.MetaClientCli('127.0.0.1:1', None,
                                               ('127.0.0.1', free_port()))
                cli.routemsg = lambda *args: None
                if won:
                    threading.Timer(0.3, setattr,
                                    (cli, 'resultsocket', object())).start()
                cli.attempt_udp_connect(time.monotonic() + 1.0)
                self.assertEqual(metaclient.PORTS['*udpsock*'],
                                 (sock, ('', port)))
                del metaclient.PORTS['*udpsock*']

    def server(self, open_peer):
        class Endpoint:
            pass
        endpoint = Endpoint()
        endpoint.open_peer = open_peer
        class Game:
            def udp_endpoint(self):
                return endpoint
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        return metaclient.MetaClientSrv(a, Game())

    def test_server_cannot_send(self):
        # e.g. no route to the client: the handshake ends, closes its
        # socket and forgets the join
        closed = []
        class Peer:
            def send(self, data):
                raise OSError(errno.ENETUNREACH, 'Network is unreachable')
            def close(self):
                closed.append(self)
        srv = self.server(lambda addr: Peer())
        addr = ('1.2.3.4', 5)
        join = [1234, 'sending', time.monotonic() + 3.0]
        srv.udpjoins[addr] = join
        srv.udp_accept(addr, 1234, join)
        self.assertEqual(len(closed), 1)
        self.assertNotIn(addr, srv.udpjoins)

    def test_server_has_no_socket(self):
        def open_peer(addr):
            raise OSError(errno.EMFILE, 'Too many open files')
        srv = self.server(open_peer)
        addr = ('1.2.3.4', 5)
        join = [1234, 'sending', time.monotonic() + 3.0]
        srv.udpjoins[addr] = join
        srv.udp_accept(addr, 1234, join)
        self.assertNotIn(addr, srv.udpjoins)

    def test_client_cannot_send(self):
        # in the handshake: the client closes its side and gives up this
        # way, without an error out of its thread
        server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(server.close)
        server.bind(('127.0.0.1', 0))
        class Client:
            def __init__(self, sock):
                self.sock = sock
            def send(self, data):
                raise OSError(errno.ENETUNREACH, 'Network is unreachable')
            def __getattr__(self, name):
                return getattr(self.sock, name)
        csock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(csock.close)
        csock.bind(('127.0.0.1', 0))
        client = Client(csock)
        metaclient.PORTS['*udpsock*'] = client, csock.getsockname()
        self.addCleanup(metaclient.PORTS.pop, '*udpsock*', None)
        cli = metaclient.MetaClientCli('127.0.0.1:1', None,
                                       ('127.0.0.1', free_port()))
        secrets = []
        def routemsg(code, secret, port, version):
            # the server's first packet answers the request
            secrets.append(secret)
            server.sendto(b'B' + bytes([secret & 0xFF, secret >> 8, 1, 2]),
                          csock.getsockname())
        cli.routemsg = routemsg
        cli.s = True
        cli.starttime = time.monotonic() - metaclient.JOIN_TIMEOUT + 4.0
        cli.try_udp_connect()
        self.assertTrue(secrets)
        self.assertIsNone(cli.resultsocket)
        self.assertEqual(csock.fileno(), -1)    # closed


class UdpJoins(unittest.TestCase):
    """The server makes one handshake for a join of a client, whatever
    requests of it come, and leaves a stream that is made alone."""

    def setUp(self):
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        self.srv = metaclient.MetaClientSrv(a, None)
        self.started = []
        self.srv.udp_accept = lambda addr, secret, join: \
            self.started.append((addr, secret, join))

    def request(self, addr, secret, asks='asks'):
        # udp_accept() runs in a thread of its own
        self.srv.udp_request(addr, secret, asks)
        time.sleep(0.05)

    def test_one_handshake_per_join(self):
        addr = ('1.2.3.4', 5)
        self.request(addr, 1234)            # the plain request
        self.request(addr, 1234)            # the introduction
        self.assertEqual(len(self.started), 1)
        join = self.started[0][2]
        until = join[2]
        time.sleep(0.1)
        self.request(addr, 1234)            # asked again
        self.assertEqual(len(self.started), 1)
        self.assertGreater(join[2], until)          # sends for longer

    def test_late_request_after_the_stream_is_made(self):
        addr = ('1.2.3.4', 5)
        self.request(addr, 1234)
        join = self.started[0][2]
        self.srv.udp_state(addr, join, 'connected')
        self.request(addr, 1234)
        self.assertEqual(len(self.started), 1)

    def test_new_secret_is_a_new_join(self):
        # an older client asks again with a new secret
        addr = ('1.2.3.4', 5)
        self.request(addr, 1234)
        self.request(addr, 4321)
        self.assertEqual([s for a, s, j in self.started], [1234, 4321])

    def test_bad_requests_are_ignored(self):
        # what comes from the network may be anything
        self.request(('1.2.3.4', 5), b'0xpattern')
        self.request(('1.2.3.4', 5), 70000)
        self.request(('1.2.3.4', b'5'), 1234)
        self.request(('1.2.3.4', 0), 1234)
        self.assertEqual(self.started, [])

    def test_after_a_failed_handshake(self):
        addr = ('1.2.3.4', 5)
        self.request(addr, 1234)
        self.srv.udp_state(addr, self.started[0][2], None)
        self.request(addr, 1234)
        self.assertEqual(len(self.started), 2)


class AttemptOrder(unittest.TestCase):
    """Joining through the meta-server: TCP first, the stream over UDP
    only if no TCP way got through after a while."""

    def run_client(self, tcp_works):
        cli = metaclient.MetaClientCli('127.0.0.1:1', None,
                                       ('127.0.0.1', free_port()))
        started = {}
        t0 = time.monotonic()
        def attempt(name, result=None):
            def fn():
                started[name] = time.monotonic() - t0
                if result is not None:
                    time.sleep(0.1)
                    cli.resultsocket = result
            return fn
        cli.try_direct_connect = attempt('direct',
                                         'tcp' if tcp_works else None)
        cli.try_indirect_connect = attempt('indirect')
        cli.try_udp_connect = attempt('udp', None if tcp_works else 'udp')
        # a meta-server that answers at once, but shows no UDP port
        cli.acquire_udp_port = lambda: (cli.start_udp_connect(),
                                        cli.ev2.signal())
        with mock.patch.object(metaclient, 'connect',
                               lambda addr=None, say=None: object()):
            result = cli.run()
        time.sleep(0.2)     # what would still start
        return result, started

    def test_tcp_first(self):
        result, started = self.run_client(tcp_works=True)
        self.assertEqual(result, 'tcp')
        self.assertLess(started['direct'], 0.2)
        self.assertNotIn('udp', started)

    def test_stream_over_udp_when_tcp_fails(self):
        result, started = self.run_client(tcp_works=False)
        self.assertEqual(result, 'udp')
        self.assertLess(started['direct'], 0.2)
        self.assertAlmostEqual(started['indirect'],
                               metaclient.INDIRECT_DELAY, delta=0.2)
        self.assertAlmostEqual(started['udp'],
                               metaclient.UDP_STREAM_DELAY, delta=0.2)


class DirectFirst(unittest.TestCase):
    """The direct TCP attempt starts at once, whatever the meta-server
    does: a lost connection request to it costs up to CONNECT_TIMEOUT."""

    def test_slow_meta_server(self):
        server = socket.socket()
        self.addCleanup(server.close)
        server.bind(('127.0.0.1', 0))
        server.listen(1)
        def slow(addr=None, say=None):
            time.sleep(2.0)
            return None
        cli = metaclient.MetaClientCli('127.0.0.1:%d' % server.getsockname()[1],
                                       None, ('127.0.0.1', 1))
        t0 = time.monotonic()
        with mock.patch.object(metaclient, 'connect', slow):
            s = cli.run()
        self.addCleanup(s.close)
        self.assertLess(time.monotonic() - t0, 1.0)

    def test_meta_server_after_the_join(self):
        # it answers once the join is made: no lines after it, no UDP
        # port shown for the frames, and the connection is closed at once
        import io
        server = socket.socket()
        self.addCleanup(server.close)
        server.bind(('127.0.0.1', 0))
        server.listen(1)
        meta = socket.socket()
        self.addCleanup(meta.close)
        meta.bind(('127.0.0.1', 0))
        meta.listen(1)
        real = metaclient.connect
        def slow(addr=None, say=None):
            time.sleep(0.5)
            return real([], addr, say)
        cli = metaclient.MetaClientCli('127.0.0.1:%d' % server.getsockname()[1],
                                       None, meta.getsockname())
        shown = []
        cli.acquire_udp_port = lambda: shown.append(1)
        err = io.StringIO()
        with mock.patch.object(metaclient, 'connect', slow):
            s = cli.run()
            cli.done()
            self.addCleanup(s.close)
            with mock.patch('sys.stderr', err):
                time.sleep(1.0)
        self.assertIsNone(cli.s)
        conn, _ = meta.accept()
        self.addCleanup(conn.close)
        conn.settimeout(1.0)
        self.assertEqual(conn.recv(100), b'')
        self.assertEqual(err.getvalue(), '')
        self.assertEqual(shown, [])
        self.assertNotIn('*udpsock*', metaclient.PORTS)

    def test_meta_server_closed_after_the_join(self):
        # connected before the join: done() closes it, and the thread
        # that reads it ends without a line
        import io, threading
        server = socket.socket()
        self.addCleanup(server.close)
        server.bind(('127.0.0.1', 0))
        server.listen(1)
        meta = socket.socket()
        self.addCleanup(meta.close)
        meta.bind(('127.0.0.1', 0))
        meta.listen(1)
        cli = metaclient.MetaClientCli('127.0.0.1:%d' % server.getsockname()[1],
                                       None, meta.getsockname())
        cli.s = socket.create_connection(meta.getsockname())
        conn, _ = meta.accept()
        self.addCleanup(conn.close)
        cli.buffer = b''
        cli.recvlock = threading.Lock()
        cli.inputmsgqueue = []
        def read():
            try:
                cli._readnextmsg(True)
            except SystemExit:
                pass    # how the client's threads end (_thread.start_new_thread)
        reader = threading.Thread(target=read)
        reader.start()
        cli.joined = True
        err = io.StringIO()
        with mock.patch('sys.stderr', err):
            cli.done()
            reader.join(2.0)
        self.assertFalse(reader.is_alive())
        self.assertEqual(cli.s.fileno(), -1)
        conn.settimeout(1.0)
        self.assertEqual(conn.recv(100), b'')
        self.assertEqual(err.getvalue(), '')

    def test_meta_server_resets(self):
        # during the join: one line, and the thread that reads ends
        import io, struct, threading
        meta = socket.socket()
        self.addCleanup(meta.close)
        meta.bind(('127.0.0.1', 0))
        meta.listen(1)
        cli = metaclient.MetaClientCli('127.0.0.1:1', None,
                                       meta.getsockname())
        cli.s = socket.create_connection(meta.getsockname())
        self.addCleanup(cli.s.close)
        conn, _ = meta.accept()
        cli.buffer = b''
        cli.recvlock = threading.Lock()
        cli.inputmsgqueue = []
        ended = []
        def read():
            try:
                cli._readnextmsg(True)
            except SystemExit:
                ended.append(1)
        reader = threading.Thread(target=read)
        err = io.StringIO()
        with mock.patch('sys.stderr', err):
            reader.start()
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                            struct.pack('ii', 1, 0))
            conn.close()        # a reset
            reader.join(2.0)
        self.assertEqual(ended, [1])
        self.assertTrue(err.getvalue().startswith(
            'disconnected from the meta-server: '), err.getvalue())


class Deadline(unittest.TestCase):
    """Every way stops waiting JOIN_TIMEOUT after the start, and the
    client gives up then."""

    def test_ways_wait_until_the_deadline_only(self):
        cli = metaclient.MetaClientCli('127.0.0.1:1', None, ('127.0.0.1', 1))
        cli.starttime = time.monotonic() - metaclient.JOIN_TIMEOUT + 1.0
        self.assertAlmostEqual(cli.timeleft(metaclient.INDIRECT_WAIT), 1.0,
                               delta=0.1)
        cli.starttime = time.monotonic() - metaclient.JOIN_TIMEOUT - 1.0
        self.assertGreater(cli.timeleft(metaclient.INDIRECT_WAIT), 0)

    def test_gives_up_at_the_deadline(self):
        cli = metaclient.MetaClientCli('127.0.0.1:1', None, ('127.0.0.1', 1))
        cli.threads = {object(): time.monotonic()}   # a way started just now
        cli.starttime = time.monotonic() - metaclient.JOIN_TIMEOUT + 0.5
        cli.threadsleft()                       # not yet
        cli.starttime -= 0.5
        with mock.patch('sys.stderr'):
            with self.assertRaises(SystemExit):
                cli.threadsleft()


class FixedClientPort(unittest.TestCase):
    """--port UDP=N only sets the port the join's UDP socket is bound to:
    Client.py binds it at the start, and the join shows that socket to the
    meta-server at once, which may see another port."""

    def make(self):
        cli = metaclient.MetaClientCli('127.0.0.1:1', None, ('127.0.0.1', 1))
        cli.starttime = time.monotonic()
        cli.ev2 = metaclient.Event()
        cli.start_udp_connect = lambda: None
        # as Client.py leaves it (bindudpport())
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(sock.close)
        sock.bind(('', 0))
        port = sock.getsockname()[1]
        metaclient.PORTS['*udpsock*'] = sock, ('', port)
        self.addCleanup(metaclient.PORTS.pop, '*udpsock*', None)
        return cli, sock, port

    def test_fixed_port_shown(self):
        cli, sock, port = self.make()
        def show(s, until):
            self.assertIs(s, sock)
            cli.gotudpport = ('203.0.113.5', 61234)     # the NAT's port
            return True
        cli.show_udp_port = show
        cli.acquire_udp_port()
        self.assertEqual(metaclient.PORTS['*udpsock*'],
                         (sock, ('203.0.113.5', 61234)))

    def test_fixed_port_not_shown(self):
        # no answer from the meta-server: the frames still take it
        cli, sock, port = self.make()
        cli.show_udp_port = lambda s, until: False
        with mock.patch('sys.stderr'):
            cli.acquire_udp_port()
        self.assertEqual(metaclient.PORTS['*udpsock*'], (sock, ('', port)))

    def test_meta_server_at_once(self):
        # as without a fixed port: the connection to it starts at once
        cli, sock, port = self.make()
        called = []
        def connect(addr=None, say=None):
            called.append(time.monotonic())
            return None
        cli.metatried = metaclient.Event()
        with mock.patch.object(metaclient, 'connect', connect):
            cli.start_meta()
        self.assertEqual(len(called), 1)


class KeepAlive(unittest.TestCase):

    def test_options(self):
        from metaserver import metastruct
        s = socket.socket()
        self.addCleanup(s.close)
        metastruct.keepalive(s)
        self.assertTrue(s.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE))
        if hasattr(socket, 'TCP_KEEPIDLE'):
            self.assertEqual(s.getsockopt(socket.IPPROTO_TCP,
                                          socket.TCP_KEEPIDLE),
                             metastruct.KEEPALIVE_IDLE)


def hanging_address(test):
    # a TCP address whose connection requests go unanswered: a listener
    # with a full queue drops them
    l = socket.socket()
    test.addCleanup(l.close)
    l.bind(('127.0.0.1', 0))
    l.listen(0)
    for i in range(3):
        c = socket.socket()
        test.addCleanup(c.close)
        c.setblocking(False)
        c.connect_ex(l.getsockname())
    time.sleep(0.1)
    return l.getsockname()


class SynSockets(unittest.TestCase):
    """The sockets prepared for simultaneous SYNs: one whose SYN fails is
    closed, and those never used are closed after the join."""

    def cli(self):
        cli = metaclient.MetaClientCli('127.0.0.1:1', None,
                                       ('127.0.0.1', free_port()))
        cli.starttime = time.monotonic()
        return cli

    def test_failed_syn_closes_its_socket(self):
        cli = self.cli()
        s = socket.socket()
        s.bind(('127.0.0.1', 0))
        cli.socketcache = {s.getsockname()[1]: s}
        with mock.patch('sys.stderr'):
            cli.try_synconnect(b'127.0.0.1:1', free_port(),
                               s.getsockname()[1])
        self.assertEqual(s.fileno(), -1)
        self.assertEqual(cli.socketcache, {})
        self.assertIsNone(cli.resultsocket)

    def test_none_after_the_join(self):
        cli = self.cli()
        s = socket.socket()
        self.addCleanup(s.close)
        cli.socketcache = {1234: s}
        cli.joined = True
        with mock.patch('sys.stderr'):
            cli.try_synconnect(b'127.0.0.1:1', 1, 1234)
        self.assertEqual(cli.socketcache, {1234: s})
        self.assertNotEqual(s.fileno(), -1)

    def test_unused_ones_closed_after_the_join(self):
        cli = metaclient.MetaClientCli('127.0.0.1:1', None,
                                       ('127.0.0.1', free_port()))
        unused = socket.socket()
        def indirect():
            cli.socketcache = {1234: unused}
        def direct():
            time.sleep(metaclient.INDIRECT_DELAY + 0.2)    # after it
            cli.resultsocket = socket.socket()
            self.addCleanup(cli.resultsocket.close)
        cli.try_direct_connect = direct
        cli.try_indirect_connect = indirect
        cli.try_udp_connect = lambda: None
        cli.acquire_udp_port = lambda: cli.ev2.signal()
        with mock.patch.object(metaclient, 'connect',
                               lambda addr=None, say=None: None), \
                mock.patch('sys.stderr'):
            result = cli.run()
        self.assertIs(result, cli.resultsocket)
        self.assertEqual(unused.fileno(), -1)
        self.assertNotEqual(result.fileno(), -1)


class JoinOver(unittest.TestCase):
    """A v4 client names its join with its secret, in its requests and
    over the connection that won: the server's other ways of that join
    stop at once."""

    def setUp(self):
        saved = dict(metaclient.joinways.over)
        def restore():
            metaclient.joinways.over.clear()
            metaclient.joinways.over.update(saved)
        self.addCleanup(restore)

    def test_connect_stops(self):
        addr = hanging_address(self)
        s = socket.socket()
        self.addCleanup(s.close)
        def over():
            time.sleep(0.3)
            metaclient.joinways.done(4321)
        threading.Thread(target=over, daemon=True).start()
        t0 = time.monotonic()
        self.assertFalse(metaclient.connect_unless_over(s, addr, 5.0, 4321))
        self.assertLess(time.monotonic() - t0, 0.3 + 2 * metaclient.JOIN_STOP_CHECK)

    def test_connect_without_a_name(self):
        # an older client: no name, the way runs its time
        addr = hanging_address(self)
        s = socket.socket()
        self.addCleanup(s.close)
        metaclient.joinways.done(4321)
        t0 = time.monotonic()
        with self.assertRaises(socket.timeout):
            metaclient.connect_unless_over(s, addr, 0.5, None)
        self.assertGreaterEqual(time.monotonic() - t0, 0.45)

    def test_connect_works(self):
        l = socket.socket()
        self.addCleanup(l.close)
        l.bind(('127.0.0.1', 0))
        l.listen(1)
        s = socket.socket()
        self.addCleanup(s.close)
        self.assertTrue(metaclient.connect_unless_over(
            s, l.getsockname(), 5.0, 4321))
        self.assertIsNone(s.gettimeout())       # blocking again

    def test_connect_refused(self):
        s = socket.socket()
        self.addCleanup(s.close)
        with self.assertRaises(OSError):
            metaclient.connect_unless_over(s, ('127.0.0.1', free_port()),
                                           5.0, 4321)

    def server(self):
        srv = metaclient.MetaClientSrv.__new__(metaclient.MetaClientSrv)
        srv.udpjoins = {}
        srv.udplock = threading.Lock()
        started = []
        srv.udp_accept = lambda *args: started.append(args)
        return srv, started

    def test_late_requests_start_nothing(self):
        srv, started = self.server()
        metaclient.joinways.done(4321)
        with mock.patch('sys.stderr'):
            srv.udp_request(('127.0.0.1', 5000), 4321, 'asks')
            srv.msg_connect(b'127.0.0.1:1', 5000, 4321)
            srv.msg_sync(b'127.0.0.1:1', 5000, b'0', b'0', b'0', 4321)
        time.sleep(0.1)
        self.assertEqual(started, [])
        srv.udp_request(('127.0.0.1', 5000), 1234, 'asks')   # another join
        time.sleep(0.1)
        self.assertEqual(len(started), 1)

    def test_over_is_forgotten(self):
        metaclient.joinways.done(4321)
        self.assertTrue(metaclient.joinways.is_over(4321))
        metaclient.joinways.over[4321] -= metaclient.UDP_JOIN_MEMORY + 1
        self.assertFalse(metaclient.joinways.is_over(4321))
        self.assertFalse(metaclient.joinways.is_over(None))

    def test_hellos_stop(self):
        # the stream over UDP: no more hellos once the join is over
        srv = metaclient.MetaClientSrv.__new__(metaclient.MetaClientSrv)
        srv.udpjoins = {}
        srv.udplock = threading.Lock()
        class Game:
            def udp_endpoint(self):
                return None
        srv.game = Game()
        client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(client.close)
        client.bind(('127.0.0.1', 0))
        client.settimeout(1.0)
        addr = client.getsockname()
        with mock.patch('sys.stderr'):
            srv.udp_request(addr, 4321, 'asks')
            client.recv(100)                    # a hello
            metaclient.joinways.done(4321)
            time.sleep(0.4)
            try:
                while True:
                    client.recv(100)            # one in flight, maybe
            except socket.timeout:
                pass
        self.assertNotIn(addr, srv.udpjoins)

    def test_backconnect_port_taken(self):
        # a fixed back-connect port that is taken: no request, no
        # exception, and the other ways go on
        taken = socket.socket()
        self.addCleanup(taken.close)
        taken.bind(('', 0))
        taken.listen(1)
        port = taken.getsockname()[1]
        cli = metaclient.MetaClientCli('127.0.0.1:1', port, ('127.0.0.1', 1))
        sent = []
        cli.routemsg = lambda *args: sent.append(args)
        cli.say = lambda line: None
        cli.try_backconnect()
        self.assertEqual(sent, [])

    def test_named_requests(self):
        # each request of a join carries the same secret: the back-connect
        # and the simultaneous SYN; the stream over UDP's has it already
        cli = metaclient.MetaClientCli('127.0.0.1:1', None, ('127.0.0.1', 1))
        sent = []
        cli.routemsg = lambda *args: sent.append(args)
        cli.starttime = time.monotonic() - metaclient.JOIN_TIMEOUT + 0.1
        with mock.patch('sys.stderr'):
            cli.try_backconnect()
        self.assertEqual(sent[-1][0], metaclient.RMSG_CONNECT)
        self.assertEqual(sent[-1][-1], cli.secret)
        # a pong: the request for a simultaneous SYN
        cli.s = True
        cli.metatried = metaclient.Event()
        cli.metatried.signal()
        cli.startthread = lambda *args, **kwds: None
        answers = [(metaclient.RMSG_PONG, b'srv', b'2.0', b'1.0')]
        def inputmsg():
            if answers:
                return answers.pop()
            cli.resultsocket = 'won'
            return (b'?',)
        cli.inputmsg = inputmsg
        cli.try_indirect_connect()
        for s in cli.socketcache.values():
            s.close()
        sync = [m for m in sent if m[0] == metaclient.RMSG_SYNC][0]
        self.assertEqual(sync[3:], (b'2.0', b'1.0', cli.secret))

    def test_client_names_its_join(self):
        cli = metaclient.MetaClientCli('127.0.0.1:1', None, ('127.0.0.1', 1))
        sent = []
        cli.routemsg = lambda *args: sent.append(args)
        cli.s = True
        cli.startthread = lambda *args, **kwds: None
        cli.resultsocket = 'won'                # the loop ends at once
        cli.metatried = metaclient.Event()
        cli.metatried.signal()
        cli.try_indirect_connect()
        self.assertEqual(sent, [(metaclient.RMSG_WAKEUP, cli.secret)])


class Found(unittest.TestCase):
    """The first way that connects wins, and says so; the others are
    closed, without a word."""

    def test_second_way_is_closed(self):
        cli = metaclient.MetaClientCli('127.0.0.1:1', None,
                                       ('127.0.0.1', 1))
        first, second = socket.socketpair()
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        with mock.patch('sys.stderr', new_callable=io.StringIO) as err:
            cli.found(first, 'test', 'first won')
            cli.found(second, 'test', 'second won')
        self.assertIs(cli.resultsocket, first)
        self.assertEqual(second.fileno(), -1)
        self.assertEqual(err.getvalue(), 'first won\n')

    def test_one_winner_among_threads(self):
        cli = metaclient.MetaClientCli('127.0.0.1:1', None,
                                       ('127.0.0.1', 1))
        socks = [socket.socket() for i in range(20)]
        for s in socks:
            self.addCleanup(s.close)
        start = threading.Event()
        def find(s):
            start.wait()
            cli.found(s, 'test', 'won')
        threads = [threading.Thread(target=find, args=(s,)) for s in socks]
        for t in threads:
            t.start()
        with mock.patch('sys.stderr', new_callable=io.StringIO) as err:
            start.set()
            for t in threads:
                t.join()
        self.assertEqual([s for s in socks if s.fileno() != -1],
                         [cli.resultsocket])
        self.assertEqual(err.getvalue(), 'won\n')


class Introduction(unittest.TestCase):
    """The meta-server introduces a client to a server for a UDP
    connection: each side gets the other's address as seen from outside."""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            'metaserver_intro', os.path.join(ROOT, 'metaserver', 'metaserver.py'))
        ms_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ms_module)
        cls.port = meta_port()
        ms_module.metaserver = ms_module.MetaServer(cls.port)
        threading.Thread(target=ms_module.mainloop, daemon=True).start()

    def connect(self):
        s = socket.create_connection(('127.0.0.1', self.port), 5)
        self.addCleanup(s.close)
        return s

    def udp(self):
        u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        u.bind(('127.0.0.1', 0))
        u.settimeout(5)
        self.addCleanup(u.close)
        return u

    def read(self, s):
        # the next message from 's'; what comes after it stays for later
        if not hasattr(self, 'buffers'):
            self.buffers = {}
        data = self.buffers.get(s, b'')
        while True:
            msg, rest = decodemessage(data)
            if msg is not None:
                self.buffers[s] = rest
                return msg
            data += s.recv(4096)

    def show(self, client, clientudp, pattern):
        # what the client does first: its UDP address, as the meta-server
        # sees it, and the meta-server's protocol version
        from metaserver.metastruct import MMSG_UDP_ADDR, RMSG_UDP_ADDR
        clientudp.sendto(pattern, ('127.0.0.1', self.port))
        time.sleep(0.2)
        client.sendall(message(MMSG_UDP_ADDR, pattern, 4))
        self.assertEqual(self.read(client),
                         (RMSG_UDP_ADDR, b'127.0.0.1',
                          clientudp.getsockname()[1],
                          metaclient.PROTOCOL_VERSION))

    def test_older_client_shows_its_address(self):
        # without its protocol version: the same answer, which it reads
        # up to the port
        from metaserver.metastruct import MMSG_UDP_ADDR, RMSG_UDP_ADDR
        client, clientudp = self.connect(), self.udp()
        clientudp.sendto(b'0xv1', ('127.0.0.1', self.port))
        time.sleep(0.2)
        client.sendall(message(MMSG_UDP_ADDR, b'0xv1'))
        self.assertEqual(self.read(client)[:3],
                         (RMSG_UDP_ADDR, b'127.0.0.1',
                          clientudp.getsockname()[1]))

    def test_newest_copy_of_a_pattern(self):
        # the same pattern from two addresses (a NAT that changed between
        # rounds): the answer is the address of the newest copy
        from metaserver.metastruct import MMSG_UDP_ADDR, RMSG_UDP_ADDR
        client, old, new = self.connect(), self.udp(), self.udp()
        old.sendto(b'0xnew', ('127.0.0.1', self.port))
        time.sleep(0.1)
        new.sendto(b'0xnew', ('127.0.0.1', self.port))
        time.sleep(0.2)
        client.sendall(message(MMSG_UDP_ADDR, b'0xnew', 4))
        self.assertEqual(self.read(client)[:3],
                         (RMSG_UDP_ADDR, b'127.0.0.1', new.getsockname()[1]))

    def test_introduction_without_version(self):
        # MMSG_PUNCH says the client's protocol version, which the server
        # gets: without it, no introduction
        from metaserver.metastruct import MMSG_PUNCH, RMSG_PUNCH
        server = self.connect()
        server.sendall(message(MMSG_INFO, encodedict({'protocol': 4})) +
                       message(MMSG_START, 23471))
        time.sleep(0.3)
        serverkey = server.getsockname()[0].encode() + b':23471'
        client, clientudp = self.connect(), self.udp()
        self.show(client, clientudp, b'0xnoversion')
        client.sendall(message(MMSG_PUNCH, serverkey, 1234))
        self.assertEqual(self.read(client), (RMSG_PUNCH, serverkey))

    def test_introduction(self):
        from metaserver.metastruct import MMSG_PUNCH, RMSG_PUNCH_PROBE, \
            RMSG_PUNCH
        server, gameport = self.connect(), self.udp()
        server.sendall(message(MMSG_INFO, encodedict({'desc': b'x',
                                                      'protocol': 4})) +
                       message(MMSG_START, 23456))
        time.sleep(0.3)
        serverkey = server.getsockname()[0].encode() + b':23456'
        client, clientudp = self.connect(), self.udp()
        self.show(client, clientudp, b'0xpattern')
        client.sendall(message(MMSG_PUNCH, serverkey, 1234, 4))
        probe = self.read(server)
        self.assertEqual(probe[0], RMSG_PUNCH_PROBE)
        nonce, udpport = probe[1], probe[2]
        self.assertEqual(udpport, self.port)
        gameport.sendto(nonce, ('127.0.0.1', udpport))
        to_client = self.read(client)
        to_server = self.read(server)
        self.assertEqual(to_client, (RMSG_PUNCH, serverkey,
                                     b'127.0.0.1', gameport.getsockname()[1]))
        self.assertEqual(to_server[0], RMSG_PUNCH)
        self.assertEqual(to_server[2:], (b'127.0.0.1',
                                         clientudp.getsockname()[1], 1234, 4))

    def test_lost_probe(self):
        # the server's probe is a UDP packet: lost, there is no
        # introduction until the client asks again
        from metaserver.metastruct import MMSG_PUNCH, RMSG_PUNCH_PROBE, \
            RMSG_PUNCH
        server, gameport = self.connect(), self.udp()
        server.sendall(message(MMSG_INFO, encodedict({'desc': b'x',
                                                      'protocol': 4})) +
                       message(MMSG_START, 23459))
        time.sleep(0.3)
        serverkey = server.getsockname()[0].encode() + b':23459'
        client, clientudp = self.connect(), self.udp()
        self.show(client, clientudp, b'0xlost')
        client.sendall(message(MMSG_PUNCH, serverkey, 1234, 4))
        first = self.read(server)               # its nonce is lost
        self.assertEqual(first[0], RMSG_PUNCH_PROBE)
        client.sendall(message(MMSG_PUNCH, serverkey, 1234, 4))
        second = self.read(server)
        self.assertEqual(second[0], RMSG_PUNCH_PROBE)
        gameport.sendto(second[1], ('127.0.0.1', self.port))
        self.assertEqual(self.read(client)[0], RMSG_PUNCH)
        self.assertEqual(self.read(server)[0], RMSG_PUNCH)
        # the first nonce, late: the same introduction again, which
        # neither side minds (see UdpJoins)
        gameport.sendto(first[1], ('127.0.0.1', self.port))
        self.assertEqual(self.read(client)[0], RMSG_PUNCH)
        self.assertEqual(self.read(server)[2:],
                         (b'127.0.0.1', clientudp.getsockname()[1], 1234, 4))

    def test_probes_lost_at_random(self):
        # the client asks every PUNCH_ASK_AGAIN until one probe's nonce
        # gets through
        import random
        from metaserver.metastruct import MMSG_PUNCH, RMSG_PUNCH_PROBE, \
            RMSG_PUNCH
        for seed in range(5):
            with self.subTest(seed=seed):
                rnd = random.Random(seed)
                port = 23460 + seed
                server, gameport = self.connect(), self.udp()
                server.sendall(message(MMSG_INFO, encodedict({'protocol': 4})) +
                               message(MMSG_START, port))
                time.sleep(0.3)
                serverkey = server.getsockname()[0].encode() + b':%d' % port
                client, clientudp = self.connect(), self.udp()
                self.show(client, clientudp, b'0xrandom%d' % seed)
                for i in range(20):
                    client.sendall(message(MMSG_PUNCH, serverkey, 1234, 4))
                    probe = self.read(server)
                    self.assertEqual(probe[0], RMSG_PUNCH_PROBE)
                    if rnd.random() >= 0.7:     # 70% of them are lost
                        gameport.sendto(probe[1], ('127.0.0.1', self.port))
                        break
                self.assertEqual(self.read(client),
                                 (RMSG_PUNCH, serverkey, b'127.0.0.1',
                                  gameport.getsockname()[1]))

    def test_older_server(self):
        # an older server, without 'protocol' 4 in its listing, does not
        # know the probe: no introduction, at once, and no probe for it
        from metaserver.metastruct import MMSG_PUNCH, RMSG_PUNCH
        server = self.connect()
        server.sendall(message(MMSG_INFO, encodedict({'desc': b'x'})) +
                       message(MMSG_START, 23470))
        time.sleep(0.3)
        serverkey = server.getsockname()[0].encode() + b':23470'
        client, clientudp = self.connect(), self.udp()
        self.show(client, clientudp, b'0xolder')
        client.sendall(message(MMSG_PUNCH, serverkey, 1234, 4))
        self.assertEqual(self.read(client), (RMSG_PUNCH, serverkey))
        server.settimeout(0.5)
        self.assertRaises(socket.timeout, server.recv, 100)

    def client(self):
        # a client's connection to the meta-server, as run() makes it
        import _thread
        cli = metaclient.MetaClientCli('127.0.0.1:1', None,
                                       ('127.0.0.1', self.port))
        cli.s = self.connect()
        cli.buffer = b''
        cli.sendlock = _thread.allocate_lock()
        cli.recvlock = _thread.allocate_lock()
        cli.inputmsgqueue = []
        cli.gotudpport = None
        return cli

    def test_address_shown_through_loss(self):
        from lossy import Lossy
        for seed in range(5):
            with self.subTest(seed=seed):
                cli, udp = self.client(), self.udp()
                lossy = Lossy(udp, 0.6, seed)
                self.assertTrue(cli.show_udp_port(lossy, time.monotonic() + 3.0))
                self.assertEqual(cli.gotudpport,
                                 ('127.0.0.1', udp.getsockname()[1]))
                self.assertEqual(cli.metaversion, metaclient.PROTOCOL_VERSION)

    def test_address_shown_again_later(self):
        # nothing gets through at first: the stream over UDP shows the
        # same socket again
        from lossy import Lossy
        cli, udp = self.client(), self.udp()
        lossy = Lossy(udp, 1.0, 0)
        self.assertFalse(cli.show_udp_port(lossy, time.monotonic() + 0.5))
        lossy.lose = 0.0
        self.assertTrue(cli.show_udp_port(lossy, time.monotonic() + 2.0))
        self.assertEqual(cli.gotudpport, ('127.0.0.1', udp.getsockname()[1]))

    def test_no_address_shown(self):
        # no MMSG_UDP_ADDR on this connection: no introduction
        from metaserver.metastruct import MMSG_PUNCH, RMSG_PUNCH
        server = self.connect()
        server.sendall(message(MMSG_INFO, encodedict({'desc': b'x',
                                                      'protocol': 4})) +
                       message(MMSG_START, 23457))
        time.sleep(0.3)
        serverkey = server.getsockname()[0].encode() + b':23457'
        client = self.connect()
        client.sendall(message(MMSG_PUNCH, serverkey, 1234, 4))
        self.assertEqual(self.read(client), (RMSG_PUNCH, serverkey))

    def test_bad_secret(self):
        from metaserver.metastruct import MMSG_PUNCH, RMSG_PUNCH
        server = self.connect()
        server.sendall(message(MMSG_INFO, encodedict({'desc': b'x',
                                                      'protocol': 4})) +
                       message(MMSG_START, 23458))
        time.sleep(0.3)
        serverkey = server.getsockname()[0].encode() + b':23458'
        client, clientudp = self.connect(), self.udp()
        self.show(client, clientudp, b'0xbad')
        client.sendall(message(MMSG_PUNCH, serverkey, b'0xpattern', 4))
        self.assertEqual(self.read(client), (RMSG_PUNCH, serverkey))

    def test_unknown_server(self):
        from metaserver.metastruct import MMSG_PUNCH, RMSG_PUNCH
        client, clientudp = self.connect(), self.udp()
        self.show(client, clientudp, b'0xother')
        client.sendall(message(MMSG_PUNCH, b'1.2.3.4:5', 1, 4))
        self.assertEqual(self.read(client), (RMSG_PUNCH, b'1.2.3.4:5'))


class NotRegistered(unittest.TestCase):
    """A server that is not on the meta-server: the ways through it stop,
    the direct TCP attempt goes on."""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            'metaserver_nohost', os.path.join(ROOT, 'metaserver', 'metaserver.py'))
        ms_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ms_module)
        cls.port = meta_port()
        ms_module.metaserver = ms_module.MetaServer(cls.port)
        threading.Thread(target=ms_module.mainloop, daemon=True).start()

    def join(self, gameport, delay):
        # the direct attempt gets its answer after 'delay'
        import io
        # connect() stops trying after two failures in this process: here
        # the earlier tests' ones do not count
        del metaclient.connect.__defaults__[0][:]
        cli = metaclient.MetaClientCli('127.0.0.1:%d' % gameport, None,
                                       ('127.0.0.1', self.port))
        direct = cli.try_direct_connect
        def slow():
            time.sleep(delay)
            direct()
        cli.try_direct_connect = slow
        err = io.StringIO()
        t0 = time.monotonic()
        with mock.patch('sys.stderr', err):
            try:
                result = cli.run()
            except SystemExit as e:
                result = e
        return result, time.monotonic() - t0, err.getvalue()

    def test_direct_still_wins(self):
        game = socket.socket()
        self.addCleanup(game.close)
        game.bind(('127.0.0.1', 0))
        game.listen(1)
        s, t, err = self.join(game.getsockname()[1], 1.5)
        self.assertIsInstance(s, socket.socket)
        self.addCleanup(s.close)
        self.assertEqual(err.count('is not registered on the meta-server'), 1)
        self.assertNotIn('time out', err)

    def test_gives_up_when_direct_fails(self):
        result, t, err = self.join(free_port(), 1.5)
        self.assertIsInstance(result, SystemExit)
        self.assertEqual(result.code, 1)
        self.assertLess(t, 2.5)                 # not JOIN_TIMEOUT
        self.assertEqual(err.count('is not registered on the meta-server'), 1)


class NotAMetaServerClient(unittest.TestCase):
    """A meta-server address where another service answers (here a web
    server): the client says so, without a traceback."""

    PAGE = (b'HTTP/1.1 400 Bad Request\r\nContent-Type: text/html\r\n'
            b'Connection: close\r\n\r\n<html><body>Bad Request</body>'
            b'</html>')

    def service(self, reply, close=False):
        l = socket.socket()
        self.addCleanup(l.close)
        l.bind(('127.0.0.1', 0))
        l.listen(5)
        conns = []
        self.addCleanup(lambda: [c.close() for c in conns])
        def serve():
            while True:
                try:
                    c, addr = l.accept()
                except OSError:
                    return
                conns.append(c)
                c.sendall(reply)
                if close:
                    c.close()
        threading.Thread(target=serve, daemon=True).start()
        return l.getsockname() + (1,)

    def test_join(self):
        # the ways through it stop; the direct attempt goes on
        import io
        del metaclient.connect.__defaults__[0][:]
        addr = self.service(self.PAGE)
        cli = metaclient.MetaClientCli('127.0.0.1:%d' % free_port(), None,
                                       addr)
        err = io.StringIO()
        t0 = time.monotonic()
        with mock.patch('sys.stderr', err):
            with self.assertRaises(SystemExit) as cm:
                cli.run()
            time.sleep(0.5)             # what the other threads print
        self.assertEqual(cm.exception.code, 1)
        self.assertLess(time.monotonic() - t0, 5)   # not JOIN_TIMEOUT
        self.assertNotIn('Traceback', err.getvalue())

    def list(self, addr):
        # no list, no exception, and it does not wait for ever
        import io
        del metaclient.connect.__defaults__[0][:]
        out = io.StringIO()
        t0 = time.monotonic()
        with mock.patch('sys.stdout', out), mock.patch('sys.stderr'):
            metaclient.print_server_list(addr)
        self.assertEqual(out.getvalue(), '')
        return time.monotonic() - t0

    def test_list_says_the_protocol_version(self):
        from metaserver.metastruct import encodedict
        l = socket.socket()
        self.addCleanup(l.close)
        l.bind(('127.0.0.1', 0))
        l.listen(1)
        got = []
        def serve():
            c, addr = l.accept()
            c.settimeout(5)
            got.append(c.recv(100))
            c.sendall(message(RMSG_LIST, encodedict({}), PROTOCOL_VERSION))
            c.close()
        threading.Thread(target=serve, daemon=True).start()
        self.list(l.getsockname() + (1,))
        self.assertEqual(got, [message(MMSG_LIST, PROTOCOL_VERSION)])

    def test_list(self):
        self.assertLess(self.list(self.service(self.PAGE)), 2)

    def test_list_closed(self):
        self.assertLess(self.list(self.service(b'', close=True)), 2)

    def test_list_no_answer(self):
        saved = metaclient.ANSWER_TIMEOUT
        metaclient.ANSWER_TIMEOUT = 0.3
        self.addCleanup(setattr, metaclient, 'ANSWER_TIMEOUT', saved)
        self.assertLess(self.list(self.service(b'SSH-2.0-OpenSSH_9.6\r\n')),
                        2)


class Page(unittest.TestCase):
    """What the web interface shows, without starting a game server."""

    def setUp(self):
        self.saved_env = os.environ.pop(metaclient.ENVIRON_VAR, None)
        self.saved_path = configfile.path
        configfile.path = lambda sourcedir: os.devnull
        sys.path.insert(0, os.path.join(ROOT, 'http2'))
        import httppages
        self.PageServer = httppages.PageServer

    def tearDown(self):
        configfile.path = self.saved_path
        os.environ.pop(metaclient.ENVIRON_VAR, None)
        if self.saved_env is not None:
            os.environ[metaclient.ENVIRON_VAR] = self.saved_env

    def test_no_link_when_none_is_set(self):
        os.environ[metaclient.ENVIRON_VAR] = ''
        box = self.PageServer.metaserverbox(None)
        self.assertIn('No Internet server list is set', box)
        self.assertNotIn('http://', box)

    def test_link_to_local_page_when_set(self):
        os.environ[metaclient.ENVIRON_VAR] = 'meta.example.org'
        box = self.PageServer.metaserverbox(None)
        self.assertIn('meta.html', box)
        self.assertIn('meta.example.org:8055', box)

    def test_unreachable_page(self):
        os.environ[metaclient.ENVIRON_VAR] = '127.0.0.1:%d' % free_port()
        f, ctype = self.PageServer.metaloader(None, {})
        self.assertEqual(ctype, 'text/html')
        self.assertIn('Cannot reach the Internet server list', f.read())


if __name__ == '__main__':
    unittest.main()
