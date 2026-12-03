"""The answers to the pings that find the game servers (hostchooser.py)."""

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir)
sys.path[:0] = [ROOT, os.path.join(ROOT, 'common')]

import hostchooser
from hostchooser import PING_MESSAGE, PONG_MESSAGE, DESCR_SIZE, EXTRA_SIZE


class Pong(unittest.TestCase):

    def answer(self, *args):
        # what answer_ping() sends to a ping
        sent = []
        class Sock:
            def recvfrom(self, size):
                return PING_MESSAGE.encode('ascii'), ('x', 1)
            def sendto(self, data, addr):
                sent.append(data)
        with mock.patch('sys.stderr'):
            hostchooser.answer_ping(Sock(), *args)
        return sent[0]

    def fields(self, *args):
        fields = self.answer(*args).decode('utf-8', 'replace').split(':')
        self.assertEqual(fields[0], PONG_MESSAGE)
        return fields[1:]

    def test_fields(self):
        self.assertEqual(
            self.fields('Bub & Bob Levels', ('', 8000), 'one player', 8001),
            ['Bub & Bob Levels', '', '8000', 'one player', '8001'])

    def test_no_separator_in_the_texts(self):
        # the description ends with the name of the level file
        self.assertEqual(
            self.fields('Bub & Bob a:b', ('', 8000), 'x:y', 8001),
            ['Bub & Bob a b', '', '8000', 'x y', '8001'])

    def test_texts_are_cut(self):
        self.assertEqual(self.fields('d' * 300, ('', 8000), 'e' * 300, 8001),
                         ['d' * DESCR_SIZE, '', '8000', 'e' * EXTRA_SIZE,
                          '8001'])

    def test_longest_answer(self):
        # what the readers read of it: 200 bytes
        self.assertEqual(len(self.answer('d' * 300, ('255.255.255.255', 65535),
                                         'e' * 300, 65535)), 198)

    def test_meta_server(self):
        # a client that joined its game through a meta-server says so,
        # after the fields that an older client reads (200 bytes of it)
        fields = self.fields('d' * 300, ('255.255.255.255', 65535),
                             'e' * 300, 65535,
                             ('meta.example.org', 8055))
        self.assertEqual(fields[5], 'meta meta.example.org 8055')
        self.assertEqual(hostchooser.pong_meta([PONG_MESSAGE] + fields),
                         ('meta.example.org', 8055))
        old = self.answer('d' * 300, ('255.255.255.255', 65535),
                          'e' * 300, 65535, ('meta.example.org', 8055))[:200]
        self.assertEqual(old.decode('utf-8').split(':')[:6],
                         [PONG_MESSAGE] + fields[:5])

    def test_no_meta_server(self):
        fields = self.fields('Bub & Bob', ('', 8000), '', 8001)
        self.assertIsNone(hostchooser.pong_meta([PONG_MESSAGE] + fields))
        for bad in ('meta x', 'meta x y', 'other a 1'):
            self.assertIsNone(hostchooser.pong_meta(
                [PONG_MESSAGE] + fields + [bad]))

    def test_answer_of_a_client(self):
        # a playing client answers with the server it plays on
        self.assertEqual(self.fields('Bub & Bob', ('10.0.0.1', 8000)),
                         ['Bub & Bob', '10.0.0.1', '8000', '', ''])


class SharedPingPort(unittest.TestCase):
    """Every server and client of a machine binds the ping port, and each
    answers a broadcast ping."""

    def test_two_get_the_broadcast(self):
        import socket
        port = 18000 + os.getpid() % 1000
        a = hostchooser.serverside_ping(port)
        b = hostchooser.serverside_ping(port)
        for s in (a, b):
            self.assertIsNotNone(s)
            self.addCleanup(s.close)
            s.settimeout(1.0)
        c = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(c.close)
        c.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            c.sendto(PING_MESSAGE.encode('ascii'), ('<broadcast>', port))
        except OSError as e:
            self.skipTest('no broadcast here: %s' % e)
        for s in (a, b):
            self.assertEqual(s.recvfrom(100)[0], PING_MESSAGE.encode('ascii'))

    def test_a_server_after_a_client(self):
        # a client that plays, then a server of the same machine
        port = 18000 + (os.getpid() + 1) % 1000
        for i in range(2):
            s = hostchooser.serverside_ping(port)
            self.assertIsNotNone(s)
            self.addCleanup(s.close)


class Pick(unittest.TestCase):
    """pick(): the first answer, and how its game is joined."""

    def run_pick(self, answer):
        import socket, threading
        server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(server.close)
        server.bind(('127.0.0.1', 0))
        def serve():
            data, addr = server.recvfrom(100)
            server.sendto(answer, addr)
        threading.Thread(target=serve, daemon=True).start()
        with mock.patch.object(hostchooser, 'UDP_PORT',
                               server.getsockname()[1]), \
                mock.patch('sys.stderr'):
            return hostchooser.pick(['127.0.0.1'])

    def test_direct(self):
        self.assertEqual(self.run_pick(
            (PONG_MESSAGE + ':Bub:10.0.0.5:8000:x:8001').encode()),
            (('10.0.0.5', 8000), None))

    def test_through_a_meta_server(self):
        self.assertEqual(self.run_pick(
            (PONG_MESSAGE + ':Bub:203.0.113.7:8000::'
             ':meta meta.example.org 8055').encode()),
            (('203.0.113.7', 8000), ('meta.example.org', 8055)))


class PickLoss(unittest.TestCase):
    """A ping or its answer can be lost: pick() pings each host of its
    list in turn, and takes the first answer."""

    def run_pick(self, lose, seed, tries=8):
        import socket, threading, random
        rnd = random.Random(seed)
        server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(server.close)
        server.bind(('127.0.0.1', 0))
        answered = []
        def serve():
            while True:
                try:
                    data, addr = server.recvfrom(100)
                except OSError:
                    return
                if rnd.random() >= lose:    # else the ping or the answer
                    answered.append(addr)   # is lost
                    server.sendto((PONG_MESSAGE + ':Bub:10.0.0.5:8000::'
                                   ).encode(), addr)
        threading.Thread(target=serve, daemon=True).start()
        with mock.patch.object(hostchooser, 'UDP_PORT',
                               server.getsockname()[1]), \
                mock.patch('sys.stderr'):
            try:
                return hostchooser.pick(['127.0.0.1'] * tries, delay=0.05)
            except SystemExit:
                return None

    def test_random_loss(self):
        for seed in range(20):
            with self.subTest(seed=seed):
                self.assertEqual(self.run_pick(0.5, seed),
                                 (('10.0.0.5', 8000), None))

    def test_all_lost(self):
        self.assertIsNone(self.run_pick(1.0, 0, tries=3))


class PingPortTaken(unittest.TestCase):

    def test_no_socket(self):
        # the pings come to that port only: no socket on another one
        import socket
        taken = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(taken.close)
        taken.bind(('', 0))
        with mock.patch.object(hostchooser, 'UDP_PORT',
                               taken.getsockname()[1]):
            self.assertIsNone(hostchooser.serverside_ping())


if __name__ == '__main__':
    unittest.main()
