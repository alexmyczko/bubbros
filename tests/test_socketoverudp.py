"""SocketOverUdp (metaserver/socketoverudp.py): the game's stream over
UDP, when the meta-server could only make a UDP connection."""

import os
import socket
import sys
import threading
import time
import unittest
from select import select

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                os.pardir, 'metaserver'))
import socketoverudp
from socketoverudp import SocketOverUdp


class DropFirst:
    """A UDP socket that loses the first packet sent."""
    def __init__(self, sock):
        self.sock = sock
        self.dropped = False
    def send(self, data):
        if not self.dropped:
            self.dropped = True
            return len(data)
        return self.sock.send(data)
    def __getattr__(self, name):
        return getattr(self.sock, name)


def udp_pair():
    a = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    b = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    a.bind(('127.0.0.1', 0))
    b.bind(('127.0.0.1', 0))
    a.connect(b.getsockname())
    b.connect(a.getsockname())
    return a, b


class TestSocketOverUdp(unittest.TestCase):

    def test_close_survives_loss(self):
        # the other side learns of the end at once, even if one copy of
        # the shutdown packet is lost
        a, b = udp_pair()
        self.addCleanup(b.close)
        closing = SocketOverUdp(DropFirst(a), (1, 2))
        other = SocketOverUdp(b, (2, 1))
        closing.close()
        with self.assertRaises(socket.error) as cm:
            other.recv()
        self.assertIn('end-of-connexion', str(cm.exception))

    def test_recv_repeats_a_lost_packet(self):
        # The client sends the last packet of the handshake and then
        # waits in recv() for the server's welcome; the server answers
        # only once it has that packet.  It is lost: recv() must send it
        # again rather than wait forever.
        a, b = udp_pair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        client = SocketOverUdp(DropFirst(a), (1, 2))
        server = SocketOverUdp(b, (2, 1))

        def serve():
            got = b''
            while got != b'^':
                iwtd, owtd, ewtd = select([server], [], [], 5.0)
                if server not in iwtd:
                    return
                got += server.recv()
            server.sendall(b'welcome')
            server.flush()
            for i in range(20):     # answer the client's acks a while
                iwtd, owtd, ewtd = select([server], [], [], 0.1)
                if server in iwtd:
                    server.recv()
        t = threading.Thread(target=serve, daemon=True)
        t.start()
        self.addCleanup(t.join, 5.0)    # before the sockets are closed

        client.sendall(b'^')
        client.flush()              # this packet is lost
        result = []
        def read():
            data = b''
            while not data:
                data = client.recv()
            result.append(data)
        r = threading.Thread(target=read, daemon=True)
        r.start()
        r.join(10.0)
        self.assertEqual(result, [b'welcome'])

    def test_random_loss_both_ways(self):
        # 20% of the packets lost each way: all of the stream gets
        # through, in order, both ways
        from lossy import Lossy
        for seed in range(4):
            with self.subTest(seed=seed):
                a, b = udp_pair()
                self.addCleanup(a.close)
                self.addCleanup(b.close)
                la, lb = Lossy(a, 0.2, 2 * seed), Lossy(b, 0.2, 2 * seed + 1)
                client = SocketOverUdp(la, (1, 2))
                server = SocketOverUdp(lb, (2, 1))
                up = os.urandom(60000)
                down = os.urandom(60000)
                client.sendall(up)
                server.sendall(down)
                got = {client: b'', server: b''}
                deadline = time.time() + 30
                while (len(got[server]) < len(up) or
                       len(got[client]) < len(down)) and \
                        time.time() < deadline:
                    for side in (client, server):
                        if side.wait(0.01):
                            got[side] += side.recv()
                self.assertEqual(got[server], up)
                self.assertEqual(got[client], down)
                self.assertGreater(la.lost, 10)
                self.assertGreater(lb.lost, 10)

    def test_errors_count_as_lost_packets(self):
        # a network gone for a while (Wi-Fi: 'unreachable' on sending)
        # and error reports on reading, with random loss: the stream goes
        # on, and all of it gets through
        import errno
        from lossy import Lossy
        class Troubled:
            def __init__(self, sock):
                self.sock = sock
                self.sends = self.recvs = self.raised = 0
            def send(self, data, *flags):
                self.sends += 1
                if 10 <= self.sends < 40:       # the outage
                    self.raised += 1
                    raise OSError(errno.ENETUNREACH, 'Network unreachable')
                return self.sock.send(data, *flags)
            def recv(self, size):
                self.recvs += 1
                if self.recvs % 7 == 0:         # a report of an earlier one
                    self.raised += 1
                    raise OSError(errno.ECONNREFUSED, 'Connection refused')
                return self.sock.recv(size)
            def __getattr__(self, name):
                return getattr(self.sock, name)
        for seed in range(3):
            with self.subTest(seed=seed):
                a, b = udp_pair()
                self.addCleanup(a.close)
                self.addCleanup(b.close)
                ta, tb = Troubled(a), Troubled(b)
                client = SocketOverUdp(Lossy(ta, 0.2, 2 * seed), (1, 2))
                server = SocketOverUdp(Lossy(tb, 0.2, 2 * seed + 1), (2, 1))
                up = os.urandom(30000)
                down = os.urandom(30000)
                client.sendall(up)
                server.sendall(down)
                got = {client: b'', server: b''}
                deadline = time.time() + 30
                while (len(got[server]) < len(up) or
                       len(got[client]) < len(down)) and \
                        time.time() < deadline:
                    for side in (client, server):
                        if side.wait(0.01):
                            got[side] += side.recv()
                self.assertEqual(got[server], up)
                self.assertEqual(got[client], down)
                self.assertGreater(ta.raised, 20)
                self.assertGreater(tb.raised, 20)

    def test_timeout_sends_the_oldest_again(self):
        # on both ways out: the stream's own packets, and the frames that
        # carry them
        from unittest import mock
        import pipelayer
        for frame in (None, b'\x80frame'):
            with self.subTest(frame=frame):
                sent = []
                class Sock:
                    def send(self, data):
                        sent.append(data)
                    def setsockopt(self, *args):
                        pass
                    def fileno(self):
                        return -1
                clock = [100.0]
                with mock.patch.object(socketoverudp, 'now',
                                       lambda: clock[0]):
                    sock = SocketOverUdp(Sock(), (1, 2))
                    sock.sendall(b'hello')
                    sock.flush()
                    self.assertEqual(len(sent), 1)      # lost
                    clock[0] += 1.0
                    if frame is None:
                        sock.flush()
                    else:
                        sock.send_video_data(frame)
                self.assertEqual(sent[1][2:], sent[0][2:])
                self.assertEqual(len(sent), 3)
                if frame is None:
                    self.assertEqual(sent[2][0], pipelayer.FLAG_CFRM)
                    self.assertEqual(len(sent[2]), 4)
                else:   # the frame, with the repeat after it
                    self.assertEqual(sent[2][0], socketoverudp.SOU_MIXED_DATA)

    def test_buffers(self):
        # asked for; the system may give less
        asked = []
        class Sock:
            def setsockopt(self, level, option, value):
                asked.append((level, option, value))
        SocketOverUdp(Sock(), (1, 2))
        for option in (socket.SO_SNDBUF, socket.SO_RCVBUF):
            self.assertIn((socket.SOL_SOCKET, option,
                           socketoverudp.UDP_BUFFER), asked)

    def pair(self):
        a, b = udp_pair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        return SocketOverUdp(a, (1, 2)), SocketOverUdp(b, (2, 1))

    def test_recv_reads_all_that_waits(self):
        client, server = self.pair()
        data = os.urandom(5000)        # several packets
        server.sendall(data)
        server.flush()
        time.sleep(0.1)
        self.assertEqual(client.recv(), data)

    def test_recv_of_a_waiting_packet_sends_one_packet(self):
        # with much to send, reading a packet that is there sends one
        # packet in return, not a whole window: the sender keeps its pace
        client, server = self.pair()
        server.sendall(os.urandom(50000))        # about 50 packets
        client.sendall(b'key')
        client.flush()
        time.sleep(0.1)
        self.assertEqual(server.recv(), b'key')
        time.sleep(0.1)
        received = 0
        while select([client.udpsock], [], [], 0)[0]:
            client.udpsock.recv(65535)
            received += 1
        self.assertEqual(received, 1)

    def test_error_comes_after_the_data(self):
        client, server = self.pair()
        server.sendall(b'last words')
        server.flush()
        server.udpsock.send(socketoverudp.SHUTDOWN_PACKET)
        time.sleep(0.1)
        self.assertEqual(client.recv(), b'last words')
        with self.assertRaises(socket.error):
            client.recv()

    def test_error_after_the_data_shows_in_check_silence(self):
        # no more packets come, to call recv() again
        client, server = self.pair()
        server.sendall(b'last words')
        server.flush()
        server.udpsock.send(socketoverudp.SHUTDOWN_PACKET)
        time.sleep(0.1)
        self.assertEqual(client.recv(), b'last words')
        with self.assertRaises(socket.error):
            client.check_silence()
        client.check_silence()          # raised once

    def test_full_window_that_does_not_move(self):
        # the peer acknowledges nothing: congestion, then timing out
        client, server = self.pair()
        saved = socketoverudp.CONGESTION_TIMEOUT
        socketoverudp.CONGESTION_TIMEOUT = 0.1
        self.addCleanup(setattr, socketoverudp, 'CONGESTION_TIMEOUT', saved)
        server.pl.timeout = 0.02
        server.sendall(os.urandom(250000))     # more than a window
        deadline = time.time() + 2.0
        with self.assertRaises(socket.error):
            while time.time() < deadline:
                server.flush()
                time.sleep(0.01)

    def test_recv_gives_up_on_a_silent_peer(self):
        a, b = udp_pair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        saved = socketoverudp.SILENCE_TIMEOUT
        socketoverudp.SILENCE_TIMEOUT = 1.0
        self.addCleanup(setattr, socketoverudp, 'SILENCE_TIMEOUT', saved)
        client = SocketOverUdp(a, (1, 2))
        client.sendall(b'^')
        client.flush()
        self.assertRaises(socket.error, client.recv)

    def test_silent_peer_shows_in_check_silence(self):
        # A peer that is gone sends nothing, so recv() is never called;
        # select() calls fileno(), which must not fail, even after the
        # congestion timeout, while check_silence() reports the peer.
        a, b = udp_pair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        saved = (socketoverudp.SILENCE_TIMEOUT,
                 socketoverudp.CONGESTION_TIMEOUT)
        socketoverudp.SILENCE_TIMEOUT = 0.5
        socketoverudp.CONGESTION_TIMEOUT = 0.2
        def restore():
            (socketoverudp.SILENCE_TIMEOUT,
             socketoverudp.CONGESTION_TIMEOUT) = saved
        self.addCleanup(restore)
        server = SocketOverUdp(b, (2, 1))
        server.check_silence()
        server.pl.timeout = 0.05            # repeats come quickly
        server.sendall(b'x' * 300000)       # more than it may send unanswered
        server.flush()
        deadline = time.time() + 1.0
        while time.time() < deadline:
            server.fileno()
            time.sleep(0.01)
        self.assertTrue(server.pl.is_congested())
        self.assertRaises(socket.error, server.check_silence)


    def test_reserved_packets_are_dropped(self):
        # 0xE6 to 0xEF: reserved for future use, not taken for frames
        frames = []
        a, b = udp_pair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        sock = SocketOverUdp(a, (1, 2))
        sock.udp_over_udp_decoder = frames.append
        for first in range(0xE6, 0xF0):
            for packet in (bytes([first]), bytes([first]) + b'\x00' * 20):
                self.assertEqual(sock._decode(packet), b'')
        self.assertEqual(frames, [])
        sock._decode(b'\x80frame')      # a frame still is one
        self.assertEqual(frames, [b'\x80frame'])

    def test_frame_that_looks_reserved_is_wrapped(self):
        # a frame starting with 0xE0 to 0xEF goes inside a mixed packet,
        # so that it reaches the frame decoder on the other side
        a, b = udp_pair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        sender = SocketOverUdp(a, (1, 2))
        receiver = SocketOverUdp(b, (2, 1))
        frames = []
        receiver.udp_over_udp_decoder = frames.append
        for first in (0xE2, 0xE7, 0xEF):
            sender.send_video_data(bytes([first]) + b'frame')
            b.settimeout(2)
            receiver._decode(b.recv(65535))
        self.assertEqual(frames, [bytes([f]) + b'frame'
                                  for f in (0xE2, 0xE7, 0xEF)])

    def test_large_frame_that_looks_reserved_is_wrapped(self):
        # too large to share a datagram with a stream packet: still
        # wrapped, alone
        a, b = udp_pair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        sender = SocketOverUdp(a, (1, 2))
        receiver = SocketOverUdp(b, (2, 1))
        frames = []
        receiver.udp_over_udp_decoder = frames.append
        b.settimeout(2)
        big = [bytes([first]) + b'x' * 2000 for first in (0xE4, 0xE7)]
        for frame in big:
            sender.sendall(b'stream data')      # a stream packet waits
            sender.send_video_data(frame)
            sender.send_video_data(frame)       # and none
        received = []
        while len(frames) < 4:
            packet = b.recv(65535)
            self.assertTrue(packet)             # no empty datagram
            received.append(receiver._decode(packet))
        self.assertEqual(frames, [big[0], big[0], big[1], big[1]])
        self.assertEqual(b''.join(received), b'stream data' * 2)

if __name__ == '__main__':
    unittest.main()
