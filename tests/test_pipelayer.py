"""PipeLayer (metaserver/pipelayer.py): reliable delivery over UDP."""

import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                os.pardir, 'metaserver'))
import pipelayer
from pipelayer import PipeLayer


def exchange(data_a, data_b, lose=0.0, reorder=False, seed=0):
    """Send data_a from A to B and data_b from B to A over a simulated
    link that drops a fraction 'lose' of the packets.  Returns what
    each side received."""
    rnd = random.Random(seed)
    a = PipeLayer((1234, 5678))
    b = PipeLayer((5678, 1234))
    for chunk in data_a:
        a.queue(chunk)
    for chunk in data_b:
        b.queue(chunk)
    got_a, got_b = [], []
    clock = 0.0
    for step in range(5000):
        clock += 0.25
        packets = []
        for src, dst, got in ((a, b, got_b), (b, a, got_a)):
            src.settime(clock)
            packet = src.encode(200)
            if packet is not None and rnd.random() >= lose:
                packets.append((dst, got, packet))
        if reorder:
            rnd.shuffle(packets)
        for dst, got, packet in packets:
            dst.settime(clock)
            data = dst.decode(packet)
            assert isinstance(data, bytes)
            got.append(data)
        if (a.in_sync() and b.in_sync() and
                len(b''.join(got_b)) == len(b''.join(data_a)) and
                len(b''.join(got_a)) == len(b''.join(data_b))):
            break
    return b''.join(got_a), b''.join(got_b)


class TestPipeLayer(unittest.TestCase):

    def setUp(self):
        rnd = random.Random(42)
        self.data_a = [bytes(rnd.randrange(256) for i in range(rnd.randrange(1, 500)))
                       for j in range(40)]
        self.data_b = [b'pong %d ' % i for i in range(100)]

    def check(self, **kw):
        got_a, got_b = exchange(self.data_a, self.data_b, **kw)
        self.assertEqual(got_b, b''.join(self.data_a))
        self.assertEqual(got_a, b''.join(self.data_b))

    def test_perfect_link(self):
        self.check()

    def test_lossy_link(self):
        self.check(lose=0.3, seed=1)

    def test_lossy_reordering_link(self):
        self.check(lose=0.2, reorder=True, seed=2)

    def test_short_packet_is_invalid(self):
        from pipelayer import InvalidPacket
        with self.assertRaises(InvalidPacket):
            PipeLayer().decode(b'\xe2')


class TestFullWindow(unittest.TestCase):
    """A sender with a whole window of packets not acknowledged yet."""

    window = pipelayer.max_old_packets

    def setUp(self):
        self.sender = PipeLayer((1, 2))
        self.receiver = PipeLayer((2, 1))
        self.chunks = [bytes([i % 256]) * 92 for i in range(self.window + 5)]
        for chunk in self.chunks:
            self.sender.queue(chunk)
        self.sender.settime(0.0)
        self.packets = []
        while self.sender.settime(0.0) == 0:
            self.packets.append(self.sender.encode(100))
        self.assertEqual(len(self.packets), self.window)
        self.assertTrue(self.sender.is_congested())

    def resend_after(self, nak, clock):
        # the receiver's NAK makes the sender send its first packet again
        self.sender.settime(clock)
        self.sender.decode(nak)
        self.assertEqual(self.sender.settime(clock), 0)
        self.assertEqual(self.sender.encode(100)[4:], self.packets[0][4:])

    def test_resend_with_full_window(self):
        self.receiver.settime(0.1)
        for packet in self.packets[1:]:     # the first one is lost
            self.assertEqual(self.receiver.decode(packet), b'')
        self.resend_after(self.receiver.encode(100), 0.1)
        self.assertEqual(self.receiver.decode(self.packets[0]),
                         b''.join(self.chunks[:len(self.packets)]))

    def test_empty_repeat_with_full_window(self):
        # all lost: after its timeout the sender repeats an empty packet,
        # which the receiver must answer
        self.assertEqual(self.sender.settime(1.0), 0)
        repeat = self.sender.encode(100)
        self.receiver.settime(1.0)
        self.assertEqual(self.receiver.decode(repeat), b'')
        nak = self.receiver.encode(100)
        self.assertIsNotNone(nak)
        self.resend_after(nak, 1.1)

    def test_asks_for_an_ack_at_half_and_all_of_the_window(self):
        asks = [i + 1 for i, packet in enumerate(self.packets)
                if packet[0] == pipelayer.FLAG_CFRM]
        self.assertEqual(asks, [self.window // 2, self.window])
        # the receiver answers at once, and the window moves
        self.receiver.settime(0.0)
        for packet in self.packets[:self.window // 2]:
            self.receiver.decode(packet)
        self.assertEqual(self.receiver.settime(0.0), 0)
        self.sender.decode(self.receiver.encode(100))
        self.assertEqual(self.sender.settime(0.0), 0)

    def test_last_resent_packet_asks_for_an_ack(self):
        self.receiver.settime(0.0)
        for packet in self.packets[:-2] + self.packets[-1:]:  # one lost
            self.receiver.decode(packet)
        self.sender.decode(self.receiver.encode(100))
        self.assertEqual(self.sender.settime(0.0), 0)
        resent = self.sender.encode(100)    # then new ones
        self.assertEqual(resent[4:], self.packets[-2][4:])
        self.assertEqual(resent[0], pipelayer.FLAG_CFRM)


if __name__ == '__main__':
    unittest.main()
