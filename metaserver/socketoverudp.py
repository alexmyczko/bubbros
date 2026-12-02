from time import monotonic as now   # a clock that does not jump
from pipelayer import PipeLayer, InvalidPacket, max_old_packets
from pipelayer import FLAG_RANGE_START, FLAG_RANGE_STOP
import errno, socket, struct
from select import select

SOU_RANGE_START = FLAG_RANGE_START
SOU_MIXED_DATA  = FLAG_RANGE_STOP + 0
SOU_SHUTDOWN    = FLAG_RANGE_STOP + 1
SOU_RANGE_STOP  = FLAG_RANGE_STOP + 2
SOU_RESERVED_STOP = 0xF0    # SOU_RANGE_STOP to 0xEF: reserved for future
                            # use, dropped (also by common/transport.py)

SHUTDOWN_PACKET = bytes([SOU_SHUTDOWN]) + b'**'    #  < 4 characters
SHUTDOWN_COPIES = 3     # sent at once: a lost one costs SILENCE_TIMEOUT

CONGESTION_TIMEOUT = 20.0
UDP_BUFFER = 1 << 20
SILENCE_TIMEOUT = 20.0     # nothing at all received from the peer

# Errors that concern packets, not the stream: the report (ICMP) of an
# earlier packet that did not get there, on reading; a network that is
# gone for a while (e.g. Wi-Fi), on sending.  The packet counts as lost:
# it is sent again, and the time-outs above end a stream that stays dead.
PACKET_ERRORS = set(getattr(errno, name) for name in
                    ('ECONNRESET', 'ECONNREFUSED', 'ENETRESET', 'ENETUNREACH',
                     'EHOSTUNREACH', 'ENETDOWN', 'EHOSTDOWN')
                    if hasattr(errno, name))
#CONSOLIDATE_DELAY  = 0.1


class SocketOverUdp(object):
    RECV_CAN_RETURN_EMPTY = True
    PACKETSIZE = 996
    MIXEDPACKETSIZE = 1080
    RECV_BATCH = max_old_packets    # packets read at most by one recv()

    def __init__(self, udpsock, initialcrcs):
        self.udpsock = udpsock
        for option in (socket.SO_SNDBUF, socket.SO_RCVBUF):
            try:
                udpsock.setsockopt(socket.SOL_SOCKET, option, UDP_BUFFER)
            except (socket.error, AttributeError):
                pass
        self.pl = PipeLayer(initialcrcs)
        self.congested_since = None
        self.last_received = now()
        self.pending_error = None
        #self.consolidate_sends = None
        #self.encode_delayed_until = now()

    def close(self):
        self._send_shutdown()
        self.udpsock.close()

    def _send_shutdown(self):
        for i in range(SHUTDOWN_COPIES):
            try:
                self.udpsock.send(SHUTDOWN_PACKET)
            except socket.error:
                pass

    def _send(self, packet):
        try:
            self.udpsock.send(packet)
        except socket.error as e:
            if e.errno not in PACKET_ERRORS:
                raise

    def _progress(self):
        if self.pl.settime(now()) == 0.0:
            self._encode()

    def _encode(self):
        #if self.consolidate_sends:
        #    if self.pl.cur_time < self.encode_delayed_until:
        #        return False
        #    self.encode_delayed_until = self.pl.cur_time + CONSOLIDATE_DELAY
        packet = self.pl.encode(self.PACKETSIZE)
        if packet is not None:
            #print 'send:', repr(packet)
            if self.pl.is_congested():
                if self.congested_since is None:
                    self.congested_since = now()
                else:
                    if now() > self.congested_since + CONGESTION_TIMEOUT:
                        self._send_shutdown()
                        raise socket.error("peer not responding, timing out")
            else:
                self.congested_since = None
            #print repr(packet[:10])
            #print "out:", len(packet)
            #print ' ---'
            self._send_oldest()
            self._send(packet)

    def _send_oldest(self):
        # with a repeat: the oldest packet that is not acknowledged
        if self.pl.out_oldest is not None:
            self._send(self.pl.out_oldest)
            self.pl.out_oldest = None

    def _decode(self, packet):
        try:
            data = self.pl.decode(packet)
            #print ' ~~~'
            return data
        except InvalidPacket:
            if packet and SOU_RANGE_STOP <= packet[0] < SOU_RESERVED_STOP:
                return b''      # reserved for future use
            if len(packet) >= 4:
                hdr, reserved, size = struct.unpack("!BBH", packet[:4])
                if hdr == SOU_MIXED_DATA:
                    #print ' ~~~[unmix%d/%d]' % (len(packet[4+size:]),
                    #                            len(packet))
                    self.udp_over_udp_decoder(packet[4:4+size])
                    return self._decode(packet[4+size:])
                else:
                    # non-tiny packets with no recognized hdr byte are
                    # assumed to be pure video traffic
                    #print ' ~~~[video]'
                    self.udp_over_udp_decoder(packet)
                    return b''
            elif packet == SHUTDOWN_PACKET:
                raise socket.error("received an end-of-connexion packet")
            else:
                #print ' ~~~[INVALID%d]' % (len(packet),)
                return b''

    def check_silence(self):
        """Raise socket.error if nothing came from the peer for a while:
        a peer that is gone sends nothing, so recv() is never called.
        Also raise an error that recv() kept for after its data: no more
        packets may come to call recv() again."""
        if self.pending_error is not None:
            e, self.pending_error = self.pending_error, None
            raise e
        if now() > self.last_received + SILENCE_TIMEOUT:
            raise socket.error("peer not responding, timing out")

    def fileno(self):
        # called by select(), which must not fail for one connection:
        # a peer that stopped answering shows up in check_silence()
        try:
            self._progress()
        except socket.error:
            pass
        return self.udpsock.fileno()

    def flush(self):
        while self.pl.settime(now()) == 0.0:
            #self.encode_delayed_until = self.pl.cur_time
            self._encode()

    def wait(self, timeout):
        """Wait up to 'timeout' seconds for a packet to read, and meanwhile
        send what the PipeLayer must repeat.  Return True if one came."""
        deadline = now() + timeout
        while True:
            delay = self.pl.settime(now())
            if delay == 0.0:
                self._encode()
                continue
            left = deadline - now()
            if left <= 0:
                return False
            if delay is None or delay > left:
                delay = left
            if select([self.udpsock], [], [], delay)[0]:
                return True

    def recv(self, _ignoredbufsize=None):
        if self.pending_error is not None:
            e, self.pending_error = self.pending_error, None
            raise e
        # If no packet is there yet, wait for one, and meanwhile send what
        # the PipeLayer must repeat.
        while not select([self.udpsock], [], [], 0)[0]:
            delay = self.pl.settime(now())
            if delay == 0.0:
                self._encode()
                continue
            silence = self.last_received + SILENCE_TIMEOUT - now()
            if silence <= 0:
                raise socket.error("peer not responding, timing out")
            if delay is None or delay > silence:
                delay = silence
            select([self.udpsock], [], [], delay)
        # Read all the packets that wait (up to a whole window): what is
        # left unread fills the receive buffer.  An error after some data
        # comes at the next call, after that data.
        data = []
        for i in range(self.RECV_BATCH):
            try:
                packet = self.udpsock.recv(65535)
                self.last_received = now()
                self.pl.settime(now())
                data.append(self._decode(packet))
                self._encode()
            except socket.error as e:
                if e.errno in PACKET_ERRORS:
                    pass    # the report of an earlier packet: lost
                elif not any(data):
                    raise
                else:
                    self.pending_error = e
                    break
            if not select([self.udpsock], [], [], 0)[0]:
                break
        return b''.join(data)

    def sendall(self, data):
        #print 'queuing', repr(data)
        #print '                        OUT:', len(data)
        self.pl.queue(data)
        #self._progress()
        return len(data)

    send = sendall

    def send_video_data(self, udpdata):
        # a frame that starts like one of our packets, or like a reserved
        # one, is sent inside a mixed packet: else it would be read as such
        forced_embedded = SOU_RANGE_START <= udpdata[0] < SOU_RESERVED_STOP
        self.pl.settime(now())
        packet = self.pl.encode(self.PACKETSIZE) or b''
        self._send_oldest()
        if not forced_embedded and not packet:
            # no PipeLayer packet, send as plain udp data
            datagram = udpdata
        elif len(packet) + len(udpdata) <= self.MIXEDPACKETSIZE:
            # fits in a single mixed data packet
            datagram = (struct.pack("!BBH", SOU_MIXED_DATA, 0, len(udpdata))
                        + udpdata + packet)
            #print ' ---[mix%d/%d]' % (len(packet), len(datagram))
        else:
            # two packets needed
            #print repr(packet[:10])
            #print "out:", len(packet)
            #print ' ---'
            if packet:
                self._send(packet)
            if forced_embedded:
                # a mixed packet with nothing after the frame
                datagram = (struct.pack("!BBH", SOU_MIXED_DATA, 0,
                                        len(udpdata)) + udpdata)
            else:
                datagram = udpdata
        #print repr(datagram[:10])
        #print "out:", len(datagram), hex(ord(datagram[0]))
        self._send(datagram)
        #self.encode_delayed_until = self.pl.cur_time + CONSOLIDATE_DELAY
        #if self.consolidate_sends is None:
        #    self.consolidate_sends = True
        return len(udpdata)

    def udp_over_udp_mixer(self):
        return UdpOverUdpMixer(self)

    def udp_over_udp_decoder(self, data):
        pass    # method overridden by pclient.py

    def getpeername(self):
        return self.udpsock.getpeername()

    def getsockname(self):
        return self.udpsock.getsockname()

    def setsockopt(self, level, opt, value):
        # note that TCP_NODELAY is set by the bub-n-bros client, not the server
        #if level == socket.SOL_TCP and opt == socket.TCP_NODELAY:
        #    self.consolidate_sends = not value
        #else:
        #   ignored
        pass

    def setblocking(self, _ignored):
        pass   # XXX good enough for common/gamesrv.py


class UdpOverUdpMixer(object):
    def __init__(self, sockoverudp):
        self.send = sockoverudp.send_video_data

    def setsockopt(self, *args):
        pass   # ignored
