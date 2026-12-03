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
            for p in (src.out_oldest, packet):  # as SocketOverUdp sends
                if p is not None and rnd.random() >= lose:
                    packets.append((dst, got, p))
            src.out_oldest = None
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
        for seed in range(2, 12):
            with self.subTest(seed=seed):
                self.check(lose=0.2, reorder=True, seed=seed)

    def test_reordering_link(self):
        for seed in range(5):
            with self.subTest(seed=seed):
                self.check(reorder=True, seed=seed)

    def test_short_packet_is_invalid(self):
        from pipelayer import InvalidPacket
        with self.assertRaises(InvalidPacket):
            PipeLayer().decode(b'\xe2')


class TestTimeout(unittest.TestCase):
    """No ACK for a while: the sender repeats an empty packet that asks
    for one, and sends its oldest packet not acknowledged again just
    before it."""

    def setUp(self):
        self.a = PipeLayer((1, 2))
        self.b = PipeLayer((2, 1))
        self.a.queue(b'hello')
        self.a.settime(0.0)
        self.sent = self.a.encode(100)
        self.assertIsNone(self.a.out_oldest)

    def repeat(self, at=1.0):
        self.assertEqual(self.a.settime(at), 0)
        probe = self.a.encode(100)
        self.assertEqual(probe[0], pipelayer.FLAG_CFRM)
        self.assertEqual(len(probe), 4)
        oldest, self.a.out_oldest = self.a.out_oldest, None
        self.assertEqual(oldest[2:], self.sent[2:])     # seqid and data
        return oldest, probe

    def answer(self, *packets):
        self.b.settime(1.0)
        data = b''.join(self.b.decode(p) for p in packets)
        self.assertEqual(self.b.settime(1.0), 0)        # an ACK at once
        self.a.decode(self.b.encode(100))
        self.assertTrue(self.a.in_sync())
        return data

    def test_lost_packet_goes_again(self):
        # one round trip: no NAK needed
        self.assertEqual(self.answer(*self.repeat()), b'hello')

    def test_lost_ack(self):
        self.b.settime(0.0)
        self.assertEqual(self.b.decode(self.sent), b'hello')
        self.b.encode(100)                  # its ACK is lost
        self.assertEqual(self.answer(*self.repeat()), b'')  # not twice

    def test_not_with_an_answer(self):
        # 'a' answers 'b' before its time-out (here a NAK): nothing again
        self.b.queue(b'lost')
        self.b.settime(0.5)
        self.b.encode(100)
        self.b.queue(b'from b')
        self.a.settime(0.5)
        self.assertEqual(self.a.decode(self.b.encode(100)), b'')
        self.assertEqual(self.a.settime(0.5), 0)
        nak = self.a.encode(100)
        self.assertIn(nak[0], (pipelayer.FLAG_NAK, pipelayer.FLAG_NAK1))
        self.assertIsNone(self.a.out_oldest)
        # its time-out comes all the same, 1 s after its last packet
        self.assertEqual(self.repeat(1.5)[0][2:], self.sent[2:])


class TestLateAck(unittest.TestCase):
    """A packet that comes after a newer one carries an ACK that is out
    of date: its payload is taken all the same, its ACK and flags are
    not."""

    def setUp(self):
        self.a = PipeLayer((1, 2))
        self.b = PipeLayer((2, 1))
        self.a.settime(0.0)
        self.b.settime(0.0)
        self.a.queue(b'frame 1')
        self.b.decode(self.a.encode(100))
        self.b.queue(b'left')
        self.first = self.b.encode(100)     # acknowledges frame 1
        self.a.queue(b'frame 2')
        self.b.decode(self.a.encode(100))
        self.b.queue(b'jump')
        self.second = self.b.encode(100)    # acknowledges frame 2

    def test_late_payload_is_taken(self):
        self.assertEqual(self.a.decode(self.second), b'')   # held
        self.assertEqual(self.a.decode(self.first), b'leftjump')
        self.assertFalse(self.a.out_oldpackets)  # the newer ACK stands

    def test_late_flags_are_not_taken(self):
        self.a.decode(self.second)
        late = bytes([pipelayer.FLAG_NAK]) + self.first[1:]
        self.assertEqual(self.a.decode(late), b'leftjump')
        self.assertFalse(self.a.out_queue)      # nothing sent again

    def test_in_order(self):
        self.assertEqual(self.a.decode(self.first), b'left')
        self.assertEqual(self.a.decode(self.second), b'jump')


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

    def test_full_window_whose_oldest_is_lost(self):
        # at its timeout the sender sends the oldest packet again: the
        # whole window gets through, without a NAK
        self.receiver.settime(0.1)
        for packet in self.packets[1:]:
            self.assertEqual(self.receiver.decode(packet), b'')
        self.receiver.encode(100)           # its NAK is lost
        self.assertEqual(self.sender.settime(1.0), 0)
        repeat = self.sender.encode(100)
        self.assertEqual(self.sender.out_oldest[2:], self.packets[0][2:])
        self.receiver.settime(1.0)
        self.assertEqual(self.receiver.decode(self.sender.out_oldest),
                         b''.join(self.chunks[:len(self.packets)]))
        self.receiver.decode(repeat)
        self.sender.decode(self.receiver.encode(100))
        self.assertFalse(self.sender.is_congested())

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
