"""The meta-server address setting, and a local meta-server end to end.

No network beyond 127.0.0.1."""

import os
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir)
sys.path[:0] = [ROOT, os.path.join(ROOT, 'common'),
                os.path.join(ROOT, 'metaserver')]

from common import configfile
from common.msgstruct import message, decodemessage, HOSTNAME
from metaserver import metaclient
from metaserver.metastruct import (MMSG_INFO, MMSG_START, MMSG_LIST,
                                   RMSG_LIST, encodedict, decodedict)


def free_port(kind=socket.SOCK_STREAM):
    s = socket.socket(socket.AF_INET, kind)
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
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
        for bad in ('h:x', ':1', 'h:1:2:3'):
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
        start = time.time()
        self.assertIsNotNone(metaclient.reachable(addr))
        self.assertIsNone(metaclient.connect([], addr))
        self.assertLess(time.time() - start, 2 * metaclient.CONNECT_TIMEOUT)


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
    meta-server cannot be reached or the connection is lost."""

    def setUp(self):
        MetaServerHelpers.setUp(self)
        saved = metaclient.RETRY_DELAY
        metaclient.RETRY_DELAY = 0.5
        self.addCleanup(setattr, metaclient, 'RETRY_DELAY', saved)
        saved = os.environ.get(metaclient.ENVIRON_VAR)
        def restore():
            if saved is None:
                os.environ.pop(metaclient.ENVIRON_VAR, None)
            else:
                os.environ[metaclient.ENVIRON_VAR] = saved
        self.addCleanup(restore)

    def use(self, addr):
        os.environ[metaclient.ENVIRON_VAR] = '%s:%d:%d' % addr

    def registrar(self):
        class Game:
            metastatus = None
        self.game = Game()
        r = metaclient.Registrar(self.game)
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

    def accept(self, l):
        c = self.keep(l.accept()[0])
        c.settimeout(5)
        return c

    def receive(self, c, data):
        buf = b''
        while len(buf) < len(data):
            more = c.recv(4096)
            self.assertTrue(more, 'connection closed')
            buf += more
        self.assertEqual(buf, data)

    def wait_status(self, status, timeout=5):
        end = time.time() + timeout
        while self.game.metastatus != status and time.time() < end:
            time.sleep(0.02)
        self.assertEqual(self.game.metastatus, status)

    def test_listing_and_updates(self):
        l = self.metaserver()
        self.use(l.getsockname() + (1,))
        r = self.registrar()
        r.update(b'listing 1')
        c = self.accept(l)
        self.receive(c, b'listing 1')
        self.wait_status('listed')
        r.update(b'listing 2')
        self.receive(c, b'listing 2')
        r.send(b'traceback')
        self.receive(c, b'traceback')

    def test_messages_from_the_metaserver(self):
        from metaserver.metastruct import RMSG_PING, RMSG_PONG, MMSG_ROUTE
        l = self.metaserver()
        self.use(l.getsockname() + (1,))
        self.registrar().update(b'')
        c = self.accept(l)
        c.sendall(message(RMSG_PING, b'1.2.3.4:5', b'7.5'))
        buf = b''
        while decodemessage(buf)[0] is None:
            buf += c.recv(4096)
        msg = decodemessage(buf)[0]
        self.assertEqual(msg[:3], (MMSG_ROUTE, b'1.2.3.4:5', RMSG_PONG))

    def test_connection_lost(self):
        l = self.metaserver()
        self.use(l.getsockname() + (1,))
        r = self.registrar()
        r.update(b'listing 1')
        c = self.accept(l)
        self.receive(c, b'listing 1')
        c.close()
        self.wait_status('unreachable')
        r.update(b'listing 2')
        c = self.accept(l)                  # it tries again
        self.receive(c, b'listing 2')       # with the latest listing
        self.wait_status('listed')

    def test_no_answer_does_not_wait(self):
        self.use(self.no_answer())
        r = self.registrar()
        start = time.time()
        for i in range(5):
            r.update(b'listing')
        self.assertLess(time.time() - start, 0.1)
        self.wait_status('unreachable',
                         metaclient.CONNECT_TIMEOUT + 2)

    def test_metaserver_comes_back(self):
        port = free_port()
        self.use(('127.0.0.1', port, 1))
        r = self.registrar()
        r.update(b'listing')
        self.wait_status('unreachable')
        l = self.metaserver(port)
        c = self.accept(l)
        self.receive(c, b'listing')
        self.wait_status('listed')

    def test_stop(self):
        l = self.metaserver()
        self.use(l.getsockname() + (1,))
        r = self.registrar()
        r.update(b'listing')
        c = self.accept(l)
        self.receive(c, b'listing')
        r.stop()                    # the meta-server drops the listing
        self.assertEqual(c.recv(100), b'')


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
        cls.port, cls.http = free_port(), free_port()
        ms_module.metaserver = ms_module.MetaServer(cls.port, free_port(
            socket.SOCK_DGRAM))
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
        t = threading.Thread(target=self.cli.attempt_udp_connect, daemon=True)
        t0 = time.time()
        t.start()
        t.join(timeout)
        self.assertFalse(t.is_alive(), 'still reading the socket')
        return time.time() - t0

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
    when a packet of it is lost."""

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
        joined = []
        server_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(server_sock.close)
        server_sock.bind(('127.0.0.1', 0))
        lossy = LoseFirstStreamPacket(server_sock)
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
        def routemsg(code, secret, port):
            # the meta-server passes the client's request to the server
            threading.Thread(target=srv.udp_accept, daemon=True,
                             args=(('127.0.0.1', port), secret)).start()
        cli.routemsg = routemsg
        csock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(csock.close)
        csock.bind(('127.0.0.1', 0))
        metaclient.PORTS['*udpsock*'] = csock, csock.getsockname()
        self.addCleanup(metaclient.PORTS.pop, '*udpsock*', None)
        cli.attempt_udp_connect()
        self.assertTrue(lossy.lost)
        self.assertIsNotNone(cli.resultsocket)
        deadline = time.time() + 6.0
        while not joined and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(len(joined), 1)


class AttemptOrder(unittest.TestCase):
    """Joining through the meta-server: TCP first, the stream over UDP
    only if no TCP way got through after a while."""

    def run_client(self, tcp_works):
        cli = metaclient.MetaClientCli('127.0.0.1:1', None,
                                       ('127.0.0.1', free_port()))
        started = {}
        t0 = time.time()
        def attempt(name, result=None):
            def fn():
                started[name] = time.time() - t0
                if result is not None:
                    time.sleep(0.1)
                    cli.resultsocket = result
            return fn
        cli.try_direct_connect = attempt('direct',
                                         'tcp' if tcp_works else None)
        cli.try_indirect_connect = attempt('indirect')
        cli.try_udp_connect = attempt('udp', None if tcp_works else 'udp')
        # no meta-server connection: the client's port is set
        metaclient.PORTS['CLIENT'] = free_port(socket.SOCK_DGRAM)
        self.addCleanup(metaclient.PORTS.pop, 'CLIENT', None)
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


class Found(unittest.TestCase):
    """The first way that connects wins, the others are closed."""

    def test_second_way_is_closed(self):
        cli = metaclient.MetaClientCli('127.0.0.1:1', None,
                                       ('127.0.0.1', 1))
        first, second = socket.socketpair()
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        cli.found(first, 'test')
        cli.found(second, 'test')
        self.assertIs(cli.resultsocket, first)
        self.assertEqual(second.fileno(), -1)

    def test_one_winner_among_threads(self):
        cli = metaclient.MetaClientCli('127.0.0.1:1', None,
                                       ('127.0.0.1', 1))
        socks = [socket.socket() for i in range(20)]
        for s in socks:
            self.addCleanup(s.close)
        start = threading.Event()
        def find(s):
            start.wait()
            cli.found(s, 'test')
        threads = [threading.Thread(target=find, args=(s,)) for s in socks]
        for t in threads:
            t.start()
        start.set()
        for t in threads:
            t.join()
        self.assertEqual([s for s in socks if s.fileno() != -1],
                         [cli.resultsocket])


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
        cls.port, cls.udpport = free_port(), free_port(socket.SOCK_DGRAM)
        ms_module.metaserver = ms_module.MetaServer(cls.port, cls.udpport)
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

    def test_introduction(self):
        from metaserver.metastruct import MMSG_PUNCH, RMSG_PUNCH, \
            RMSG_PUNCH_PROBE
        server, gameport = self.connect(), self.udp()
        server.sendall(message(MMSG_INFO, encodedict({'desc': b'x'})) +
                       message(MMSG_START, 23456))
        time.sleep(0.3)
        serverkey = server.getsockname()[0].encode() + b':23456'
        client, clientudp = self.connect(), self.udp()
        clientudp.sendto(b'0xpattern', ('127.0.0.1', self.udpport))
        time.sleep(0.2)
        client.sendall(message(MMSG_PUNCH, serverkey, b'0xpattern', 1234))
        probe = self.read(server)
        self.assertEqual(probe[0], RMSG_PUNCH_PROBE)
        nonce, udpport = probe[1], probe[2]
        self.assertEqual(udpport, self.udpport)
        gameport.sendto(nonce, ('127.0.0.1', udpport))
        to_client = self.read(client)
        to_server = self.read(server)
        self.assertEqual(to_client, (RMSG_PUNCH, serverkey, b'127.0.0.1',
                                     gameport.getsockname()[1]))
        self.assertEqual(to_server[0], RMSG_PUNCH)
        self.assertEqual(to_server[2:], (b'127.0.0.1',
                                         clientudp.getsockname()[1], 1234))

    def test_unknown_server(self):
        from metaserver.metastruct import MMSG_PUNCH, RMSG_PUNCH
        client, clientudp = self.connect(), self.udp()
        clientudp.sendto(b'0xother', ('127.0.0.1', self.udpport))
        time.sleep(0.2)
        client.sendall(message(MMSG_PUNCH, b'1.2.3.4:5', b'0xother', 1))
        self.assertEqual(self.read(client), (RMSG_PUNCH, b'1.2.3.4:5'))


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
