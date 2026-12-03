"""A UDP socket that loses part of what it sends, at random: UDP never
promises that a datagram arrives.  Seeded, so that a run can be made
again."""

import random


class Lossy:
    def __init__(self, sock, lose, seed):
        self.sock = sock
        self.lose = lose        # the fraction lost
        self.rnd = random.Random(seed)
        self.sent = self.lost = 0

    def _loses(self):
        self.sent += 1
        if self.rnd.random() < self.lose:
            self.lost += 1
            return True
        return False

    def send(self, data, *flags):
        if self._loses():
            return len(data)
        return self.sock.send(data, *flags)

    def sendto(self, data, *args):
        if self._loses():
            return len(data)
        return self.sock.sendto(data, *args)

    def __getattr__(self, name):
        return getattr(self.sock, name)
