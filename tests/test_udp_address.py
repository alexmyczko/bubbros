"""The client tells the game server where to send the UDP frames.  Through
the meta-server that address is the one seen from outside.  No network."""

import os
import sys
import threading
import unittest
from unittest import mock
from socket import socket, AF_INET, SOCK_DGRAM

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir)
sys.path[:0] = [ROOT, os.path.join(ROOT, 'common'), os.path.join(ROOT, 'display')]

from common import msgstruct
from common.transport import NativeTransport
import pclient


def decodemessage_all(data):
    values = []
    while data:
        v, data = msgstruct.decodemessage(data)
        values.append(v)
    return values


class FakeTCP:
    def __init__(self, peer):
        self.peer, self.sent = peer, b''
    def getpeername(self):
        return self.peer
    def sendall(self, data):
        self.sent += data


class ServerVersion(unittest.TestCase):

    def test_server_says_its_version(self):
        pf = pclient.Playfield.__new__(pclient.Playfield)
        self.assertEqual(pf.server_proto, 3)        # an older server
        fn = pclient.Playfield.MESSAGES[msgstruct.MSG_HELLO]
        fn(pf, 5)
        self.assertEqual(pf.server_proto, 5)


class NoBroadcast(unittest.TestCase):

    def test_older_servers_broadcast_not_taken(self):
        # an older server's frames by LAN broadcast: nothing is opened for
        # them, and the frames go on as they are
        pf = pclient.Playfield.__new__(pclient.Playfield)
        pf.transport = mock.Mock()
        fn = pclient.Playfield.MESSAGES[msgstruct.MSG_BROADCAST_PORT]
        fn(pf, 18412)
        self.assertEqual(pf.transport.mock_calls, [])
        self.assertEqual(vars(pf), {'transport': pf.transport})


class PingAnswer(unittest.TestCase):
    """A client answers the local network's pings for its game, saying if
    it is joined through a meta-server."""

    def test_direct(self):
        self.assertEqual(pclient.pong_answer(None, ('192.168.1.10', 8000)),
                         (('192.168.1.10', 8000), None))

    def test_through_the_meta_server(self):
        # the server's key on the meta-server, not where the connection
        # that won comes from
        join = 1234, ('203.0.113.7', 8000), ('meta.example.org', 8055)
        self.assertEqual(pclient.pong_answer(join, ('203.0.113.7', 41234)),
                         (('203.0.113.7', 8000), ('meta.example.org', 8055)))

    def test_own_machine(self):
        # no host, as a server answers: where the answer comes from
        self.assertEqual(pclient.pong_answer(None, ('127.0.0.1', 8000)),
                         (('', 8000), None))


class UdpAddress(unittest.TestCase):

    def named_port(self, public, shown=True):
        # the port that the client names for its frames, with a server
        # at a public address or not (see frames_from_outside())
        server = socket(AF_INET, SOCK_DGRAM)
        server.bind(('127.0.0.1', 0))
        self.addCleanup(server.close)
        udp = socket(AF_INET, SOCK_DGRAM)
        udp.bind(('127.0.0.1', 0))
        self.addCleanup(udp.close)
        msgstruct.PORTS['*udpsock*'] = (
            udp, ('203.0.113.5', 4321) if shown else ('', udp.getsockname()[1]))
        self.addCleanup(msgstruct.PORTS.pop, '*udpsock*')
        pf = pclient.Playfield.__new__(pclient.Playfield)
        pf.s = FakeTCP(server.getsockname())
        pf.transport = NativeTransport(pf.s, blocking=True)
        pf.snd = None
        pf.pending_udp_data = None
        pf.iwtd, pf.initial_iwtd = [], []
        pf.udpbytecounter = 0
        pf.animdelay = 0.5
        with mock.patch.object(pclient, 'frames_from_outside',
                               lambda host: public):
            pf.startplaying()
        return decodemessage_all(pf.s.sent)[0][1], udp.getsockname()[1]

    def test_address_seen_from_outside(self):
        # a server on the Internet: the NAT's port, which the meta-server saw
        self.assertEqual(self.named_port(public=True)[0], 4321)

    def test_own_port_on_a_lan(self):
        # no NAT between: the socket's own port
        named, own = self.named_port(public=False)
        self.assertEqual(named, own)

    def test_own_port_when_not_shown(self):
        named, own = self.named_port(public=True, shown=False)
        self.assertEqual(named, own)

    def test_which_addresses_are_public(self):
        for host, public in [('192.168.1.10', False), ('10.0.0.5', False),
                             ('172.20.0.1', False), ('127.0.0.1', False),
                             ('169.254.3.4', False), ('100.64.0.9', False),
                             ('8.8.8.8', True), ('2.16.0.1', True)]:
            self.assertEqual(pclient.frames_from_outside(host), public, host)

    def test_token_goes_to_the_game_port(self):
        # a server that sent MSG_UDP_TOKEN: the client sends b'.'+token
        # to the UDP port it said, not to the stream's port
        server = socket(AF_INET, SOCK_DGRAM)
        server.bind(('127.0.0.1', 0))
        self.addCleanup(server.close)
        pf = pclient.Playfield.__new__(pclient.Playfield)
        pf.s = FakeTCP(('127.0.0.1', 1))        # the stream's port: not there
        pf.transport = NativeTransport(pf.s, blocking=True)
        self.addCleanup(pf.transport.close_udp)
        pf.snd = None
        pf.pending_udp_data = None
        pf.iwtd, pf.initial_iwtd = [], []
        pf.udpbytecounter = 0
        pf.animdelay = 0.5
        pf.msg_udp_token(server.getsockname()[1], b'tokn')
        pf.startplaying()
        server.settimeout(2)
        self.assertEqual(server.recvfrom(100)[0], msgstruct.datagram(
            msgstruct.message(msgstruct.DMSG_TOKEN, b'tokn')))


    def test_unknown_control_datagram_is_ignored(self):
        pf = pclient.Playfield.__new__(pclient.Playfield)
        seen = []
        pf.update_sprites = seen.append
        pf.udp_control(msgstruct.datagram(msgstruct.message(b'?', 1)))
        self.assertEqual(seen, [])


class Resend(unittest.TestCase):
    """What the client sends over UDP for its NAT, and for a server's
    token: any of it can be lost, so it goes several times a second
    until the first frame comes, then now and then."""

    def run_client(self, token, lose, seed):
        import random
        rnd = random.Random(seed)
        clock = [100.0]
        sent, arrived = [], []
        pf = pclient.Playfield.__new__(pclient.Playfield)
        pf.udp_token = token
        pf.udpsock = object()
        pf.udpbytecounter = 0
        pf.animdelay = 0.5
        pf.udp_punch_until = clock[0] + 5.0
        class Transport:
            def send_udp(self, data):
                sent.append((clock[0], data))
                if rnd.random() >= lose:
                    arrived.append((clock[0], data))
        pf.transport = Transport()
        with mock.patch.object(pclient.time, 'monotonic', lambda: clock[0]):
            for ms in range(30000):
                clock[0] = 100.0 + ms / 1000.0
                pf.udp_punch()      # the main loop, as often as it turns
                if arrived and not pf.udpbytecounter and \
                        clock[0] >= arrived[0][0] + 0.1:
                    pf.udpbytecounter = 1000    # the first frame
        return sent, arrived

    def test_trial_tokens_go_again(self):
        # in a trial, the token goes to the server 4 times a second: the
        # server learns where to send from any one that gets through
        import random
        for seed in range(20):
            with self.subTest(seed=seed):
                rnd = random.Random(seed)
                clock = [100.0]
                sent, arrived = [], []
                pf = pclient.Playfield.__new__(pclient.Playfield)
                pf.udp_token = (1234, b'tokn')
                pf.animdelay = 0.5
                pf.trial_punch_next = 0.0
                pf.transport = mock.Mock()
                pf.transport.getpeername.return_value = ('10.0.0.1', 8000)
                class Sock:
                    def sendto(self, data, addr):
                        sent.append(clock[0])
                        if rnd.random() >= 0.5:
                            arrived.append(addr)
                pf.trialsock = Sock()
                with mock.patch.object(pclient.time, 'monotonic',
                                       lambda: clock[0]):
                    for ms in range(5000):      # the trial's 5 s
                        clock[0] = 100.0 + ms / 1000.0
                        pf.trial_punch()        # as the main loop does
                self.assertEqual(len(sent), 20)
                self.assertTrue(arrived)
                self.assertEqual(set(arrived), {('10.0.0.1', 1234)})

    def test_lost_ones_are_sent_again(self):
        token = msgstruct.datagram(msgstruct.message(msgstruct.DMSG_TOKEN,
                                                     b'tokn'))
        for udp_token, data in (((1234, b'tokn'), token),
                                (None, b'.')):      # an older server
            for seed in range(20):
                with self.subTest(data=data, seed=seed):
                    sent, arrived = self.run_client(udp_token, 0.5, seed)
                    self.assertTrue(arrived)
                    self.assertEqual(set(d for t, d in sent), {data})
                    # every 0.25 s until the first frame, then every 15 s
                    first = arrived[0][0] + 0.1
                    fast = [t for t, d in sent if t < first + 0.25]
                    for a, b in zip(fast, fast[1:]):
                        self.assertAlmostEqual(b - a, 0.25, delta=0.002)
                    slow = [t for t, d in sent if t >= first + 0.25]
                    for a, b in zip(slow, slow[1:]):
                        self.assertAlmostEqual(b - a, 15.0, delta=0.002)

    def test_all_lost_for_5_seconds(self):
        # nothing got through: then every 15 s, for NATs that forget
        sent, arrived = self.run_client((1234, b'tokn'), 1.0, 0)
        times = [t for t, d in sent]
        self.assertEqual(len([t for t in times if t < 105.0]), 20)
        later = [t for t in times if t >= 105.0]
        for a, b in zip(later, later[1:]):
            self.assertAlmostEqual(b - a, 15.0, delta=0.002)


class ErrorReports(unittest.TestCase):
    """On Windows, an error report (ICMP) for a datagram, e.g. one to a
    port where nothing listens (an older server's game port), comes back
    as an error of the next recv(): the client reads on, however many
    come."""

    def test_error_reports_are_skipped(self):
        import socket as _socket
        a, b = _socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        udp = socket(AF_INET, SOCK_DGRAM)
        udp.bind(('127.0.0.1', 0))
        self.addCleanup(udp.close)
        sender = socket(AF_INET, SOCK_DGRAM)
        self.addCleanup(sender.close)
        for i in range(30):
            sender.sendto(b'x', udp.getsockname())
        pf = pclient.Playfield.__new__(pclient.Playfield)
        pf.s = a
        pf.transport = NativeTransport(a, blocking=True)
        import errno, itertools
        reports = itertools.cycle([
            ConnectionResetError(errno.ECONNRESET, 'reset by the host'),
            OSError(errno.ENETRESET, 'time to live ran out')])
        def recv_udp(size):
            udp.recv(size)      # each report takes its place in the queue
            raise next(reports)
        pf.transport.recv_udp = recv_udp
        pf.initialbuf = b''
        pf.udpsock = udp
        def process_inbuf(inbuf):
            if udp not in pf.iwtd:
                pf.iwtd.append(udp)     # as startplaying() does
                threading.Timer(0.5, b.close).start()   # the server ends
            return inbuf
        pf.process_inbuf = process_inbuf
        class Display:
            def flip(self):
                return None
        pf.dpy = Display()
        pf.processkeys = lambda: None
        pf.udp_punch = lambda: None
        pf.raise_requested = False
        pf.snd = None
        pf.taskbarmode = False
        pf.pending_udp_data = None
        pf.tcpbytecounter = pf.udpbytecounter = 0
        # (no LAN ping port: a ping from elsewhere would need an answer)
        with mock.patch('sys.stdout'), mock.patch.object(
                pclient.hostchooser, 'serverside_ping', lambda: None):
            pf.mainloop()               # ends as the server closes


class BrokenUdpSocket(unittest.TestCase):
    """A UDP frames socket that fails with another error than a report:
    the frames go in the game's connection, the game goes on."""

    def test_falls_back_to_tcp(self):
        import socket as _socket, errno
        a, b = _socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        udp = socket(AF_INET, SOCK_DGRAM)
        udp.bind(('127.0.0.1', 0))
        self.addCleanup(udp.close)
        sender = socket(AF_INET, SOCK_DGRAM)
        self.addCleanup(sender.close)
        sender.sendto(b'x', udp.getsockname())
        pf = pclient.Playfield.__new__(pclient.Playfield)
        pf.s = a
        pf.transport = mock.Mock()
        pf.transport.recv_tcp.side_effect = lambda size: a.recv(size)
        pf.transport.at_eof.return_value = True
        def recv_udp(size):
            udp.recv(size)
            raise OSError(errno.EBADF, 'Bad file descriptor')
        pf.transport.recv_udp = recv_udp
        pf.initialbuf = b''
        pf.udpsock = udp
        fallbacks = []
        def start_udp_over_tcp():
            pf.iwtd.remove(udp)
            pf.udpsock = None
        pf.start_udp_over_tcp = start_udp_over_tcp
        def process_inbuf(inbuf):
            if udp not in pf.iwtd and not fallbacks:
                pf.iwtd.append(udp)     # as startplaying() does
                fallbacks.append(0)
                threading.Timer(0.5, b.close).start()   # the server ends
            return inbuf
        pf.process_inbuf = process_inbuf
        class Display:
            def flip(self):
                return None
        pf.dpy = Display()
        pf.processkeys = lambda: None
        pf.udp_punch = lambda: None
        pf.raise_requested = False
        pf.snd = None
        pf.taskbarmode = False
        pf.pending_udp_data = None
        pf.tcpbytecounter = pf.udpbytecounter = 0
        import io
        out = io.StringIO()
        with mock.patch('sys.stdout', out), mock.patch('sys.stderr', out), \
                mock.patch.object(pclient.hostchooser, 'serverside_ping',
                                  lambda: None):
            pf.mainloop()               # ends as the server closes
        self.assertIsNone(pf.udpsock)
        pf.transport.sendall_tcp.assert_any_call(msgstruct.message(
            msgstruct.CMSG_UDP_PORT, msgstruct.MSG_INLINE_FRAME))
        self.assertIn('routing UDP traffic over TCP (UDP error: ', out.getvalue())
        self.assertIsNotNone(pf.udp_retry_at)


class FallbackToTcp(unittest.TestCase):
    # msg_ping(): the frames go into the TCP stream when less than 60% of
    # the UDP bytes came in, three pings in a row, unless 90% came in
    # since the last ping; frames every 50 ms, pings as the server sends
    # them (once a kbyte is sent, then 0.8 s later, 0.2 s more each time,
    # up to 2.4 s); 'old' servers send whole kbytes only

    def setUp(self, old=False):
        pf = self.pf = pclient.Playfield.__new__(pclient.Playfield)
        pf.transport = mock.Mock()
        pf.checkcfgfile = lambda: None
        pf.initlevel = 1
        pf.udpsock_low = 0
        pf.udpbytecounter = 0
        pf.udpwindow = [(0, 0)]
        pf.udppings = 0
        self.fallback = None
        def start_udp_over_tcp():
            self.fallback = self.now
            pf.udpsock_low = None
        pf.start_udp_over_tcp = start_udp_over_tcp
        self.old = old
        self.now = 0.0
        self.sent = 0           # bytes, as the server counts them
        self.lastping = 0.0
        self.delay = 0.6

    def play(self, seconds, rate=3.5, lost=lambda t: False):
        # 'rate' kbytes per second; 'lost(t)': the frame at t is lost
        end = self.now + seconds
        frame = int(rate * 1024 * 0.05)
        while self.now < end - 1e-9 and self.fallback is None:
            self.now = round(self.now + 0.05, 2)
            self.sent += frame
            if not lost(self.now):
                self.pf.udpbytecounter += frame
            if (self.now - self.lastping > self.delay + 1e-9 and
                    self.sent >= 1024):
                values = (self.sent >> 10,)
                if not self.old:
                    values += (self.sent & 1023,)
                with mock.patch('builtins.print'):
                    self.pf.msg_ping(*values)
                self.lastping = self.now
                self.delay = min(self.delay + 0.2, 2.4)

    def both(self):
        for old in (False, True):
            self.setUp(old)
            yield old

    def test_nothing_ever_received(self):
        for old in self.both():
            self.play(10, lost=lambda t: True)
            # 0.6 s after connecting (the 1st kbyte was at 0.3 s), then
            # 0.8 s and 1.0 s later
            self.assertAlmostEqual(self.fallback, 2.55, msg=old)

    def test_nothing_received_from_a_slow_start(self):
        # whole kbytes: the first pings may say the same one, which says
        # nothing, unless nothing came in at all, as here
        self.setUp(old=True)
        self.play(2.9, rate=0.5, lost=lambda t: True)
        pings = self.pf.udppings
        self.play(10, lost=lambda t: True)
        self.assertEqual(pings, 2)      # at 2.05 and 2.9 s: 1 kbyte each
        # strikes at the 1st, 2nd and 3rd ping
        self.assertAlmostEqual(self.fallback, 3.95, delta=0.06)

    def test_server_cannot_send_frames(self):
        # every ping says the same: the most the message holds, or for
        # an older server on 32-bit, sys.maxsize; in whole kbytes from an
        # old server
        for values in ((0x7FFFFFFF, 1023), (0x7FFFFFFF,),
                       ((2**31 - 1) >> 10, 1023)):
            self.setUp()
            for ping in range(1, 10):
                with mock.patch('builtins.print'):
                    self.pf.msg_ping(*values)
                if self.fallback is not None:
                    break
            self.assertEqual(ping, 3, values)

    def test_blackout(self):
        for old in self.both():
            for start in (0.0, 0.5, 1.2, 2.0):  # where between two pings
                self.setUp(old)
                self.play(300 + start)
                begin = self.now
                self.play(60, lost=lambda t: True)
                self.assertTrue(12 <= self.fallback - begin <= 15.5,
                                (old, start, self.fallback - begin))

    def trial(self, lose):
        # what the client does UDP_RETRY_DELAY after the fallback: a trial
        # beside the TCP frames, which a v4 server answers with the bytes
        # it sent; 'lose(i)': datagram i of the trial is lost
        import random, time
        self.assertAlmostEqual(self.pf.udp_retry_at,
                               time.monotonic() + pclient.UDP_RETRY_DELAY,
                               delta=1.0)
        server = socket(AF_INET, SOCK_DGRAM)
        server.bind(('127.0.0.1', 0))
        self.addCleanup(server.close)
        self.pf.server_proto = 4
        self.pf.udp_token = server.getsockname()[1], b'tokn'
        self.pf.transport.getpeername.return_value = ('127.0.0.1', 1)
        self.pf.iwtd, self.pf.initial_iwtd = [], []
        self.pf.animdelay = 0.5
        self.pf.start_udp_trial()
        self.addCleanup(lambda: self.pf.trialsock and self.pf.trialsock.close())
        port = self.pf.trialsock.getsockname()[1]
        self.pf.transport.sendall_tcp.assert_called_with(
            msgstruct.message(msgstruct.CMSG_UDP_TRIAL, port))
        server.settimeout(1)
        token, addr = server.recvfrom(100)          # the NAT opens
        self.assertEqual(token, msgstruct.datagram(
            msgstruct.message(msgstruct.DMSG_TOKEN, b'tokn')))
        sent = 0
        for i in range(100):                        # 5 s of frames
            frame = bytes(150)
            sent += len(frame)
            if not lose(i):
                server.sendto(frame, addr)
        time.sleep(0.1)
        self.pf.read_trial()
        sock = self.pf.trialsock
        self.pf.open_udp_frames = mock.Mock(return_value=port)
        self.fallback = None
        self.pf.msg_udp_trial(sent)
        self.assertIsNone(self.pf.trialsock)
        return sock

    def test_trial_then_udp(self):
        # UDP works again: the frames go back to it, to the trial's socket
        import random
        for old in self.both():
            self.play(30)
            self.play(60, lost=lambda t: True)
            rnd = random.Random(1)
            self.pf.dyndecompress = [[object(), 7, 0, b'old']] * 8
            self.pf.dynnorepeat = 7
            sock = self.trial(lambda i: rnd.random() < 0.05)
            self.pf.open_udp_frames.assert_called_once_with(sock=sock)
            # the server compresses the frames anew
            self.assertEqual(self.pf.dyndecompress,
                             [[None, None, None, None]] * 8)
            self.assertIsNone(self.pf.dynnorepeat)
            self.pf.transport.sendall_tcp.assert_called_with(
                msgstruct.message(msgstruct.CMSG_UDP_PORT,
                                  sock.getsockname()[1]))
            self.assertIsNone(self.pf.pending_udp_data)
            self.sent += 200000         # the TCP frames meanwhile: counted
            self.play(120)
            self.assertIsNone(self.fallback, old)

    def test_trial_still_bad(self):
        # UDP still loses too much: the frames stay in the TCP stream,
        # nothing shows, and the next trial is UDP_RETRY_DELAY later
        import random, time
        for old in self.both():
            self.play(30)
            self.play(60, lost=lambda t: True)
            rnd = random.Random(2)
            sock = self.trial(lambda i: rnd.random() < 0.3)
            self.pf.open_udp_frames.assert_not_called()
            self.assertEqual(sock.fileno(), -1)     # closed
            self.assertAlmostEqual(self.pf.udp_retry_at,
                                   time.monotonic() + pclient.UDP_RETRY_DELAY,
                                   delta=1.0)

    def test_no_trial_with_an_older_server(self):
        for old in self.both():
            self.play(30)
            self.play(60, lost=lambda t: True)
            self.pf.server_proto = 3
            self.pf.start_udp_trial()
            self.assertIsNone(self.pf.trialsock)
            self.assertIsNone(self.pf.udp_retry_at)

    def test_blackout_that_ends(self):
        for old in self.both():
            for rate in (3.5, 2.7, 0.8):
                for start in (0.0, 0.35, 0.9, 1.6):
                    for length in (5, 7, 9, 10):
                        self.setUp(old)
                        self.play(300 + start, rate=rate)
                        end = self.now + length
                        self.play(120, rate=rate, lost=lambda t: t <= end)
                        self.assertIsNone(self.fallback,
                                          (old, rate, start, length))

    def test_steady_loss(self):
        for old in self.both():
            self.play(600, lost=lambda t: int(t * 20) % 10 < 3)     # 30%
            self.assertIsNone(self.fallback, old)
            self.setUp(old)
            self.play(600, lost=lambda t: int(t * 20) % 2 == 0)     # 50%
            self.assertIsNotNone(self.fallback, old)

    def test_slow_game(self):
        for old in self.both():
            self.play(600, rate=0.8)
            self.assertIsNone(self.fallback, old)
            begin = self.now
            self.play(60, rate=0.8, lost=lambda t: True)
            self.assertTrue(12 <= self.fallback - begin <= 15.5, old)

    def test_window_size(self):
        self.play(300)
        self.assertEqual(len(self.pf.udpwindow), 9)     # 8 ping spacings

if __name__ == '__main__':
    unittest.main()
