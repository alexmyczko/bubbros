import sys, os, time, random, ast
from select import select
from socket import *
from metastruct import *
import struct

# what decodemessage() raises for data that is not our messages: whatever
# answers there is not a meta-server (e.g. a web server)
NOT_MESSAGES = (struct.error, ValueError, OverflowError)

class NotAMetaServer(Exception):
    pass

VERSION_TAG = 1601

# The meta-server keeps the list of Internet games.  The public one,
# ctpug.org.za, no longer runs, so there is no default: set one with the
# environment variable below or on the Options page ("metaserver" in the
# configuration file), as HOST, HOST:PORT or HOST:PORT:HTTPPORT.
ENVIRON_VAR = 'BUBBROS_METASERVER'
DEFAULT_PORT = 8055         # TCP and UDP
DEFAULT_HTTP_PORT = 8050    # the page listing the games
DEFAULT_ADDRESS = 'bubble.aiei.ch'    # public list run by Alex Myczko
CONNECT_TIMEOUT = 3.0
# Joining through the meta-server: TCP first, which carries the game
# while the frames go over UDP, directly at once and through the
# meta-server after INDIRECT_DELAY; the stream over UDP, which carries
# everything, only after UDP_STREAM_DELAY if no TCP way got through: also
# after a lost TCP connection request, which Windows sends again after
# 3 s (Linux after 1 s).  The client gives up JOIN_TIMEOUT after the
# start, where each way stops waiting (timeleft()); the stream over UDP
# listens for the server until HANDSHAKE_TIME before then, which its
# handshake has at least.
INDIRECT_DELAY = 0.75
UDP_STREAM_DELAY = 3.5
JOIN_TIMEOUT = 12.0
HANDSHAKE_TIME = 2.5
INDIRECT_WAIT = 7.5         # for each TCP way through the meta-server
# The server sends its first packets of a stream over UDP until
# UDP_SEND_TIME after the client's last request, which the client sends
# again every UDP_ASK_AGAIN while it listens.  For UDP_JOIN_MEMORY after
# the stream is made, a late request of that join is ignored.
UDP_SEND_TIME = 3.0
UDP_ASK_AGAIN = 2.0
UDP_JOIN_MEMORY = 15.0
# The client asks for its introduction every PUNCH_ASK_AGAIN until the
# meta-server answers: each request is a probe, one UDP packet from the
# server, which can be lost.
PUNCH_ASK_AGAIN = 0.5
# The client shows the meta-server its UDP port (see show_udp_port()) for
# up to UDP_SHOW_TIME at the start of a join: a join that TCP won waits
# for it, as the frames come to that port.  If the meta-server has not
# answered by then, the stream over UDP shows the same port again, for
# up to UDP_ASK_AGAIN.
UDP_SHOW_TIME = 0.5
NOT_SET = ('no meta-server is set (environment variable %s, or the '
           'Options page)' % ENVIRON_VAR)

def parse_address(text):
    """'host[:port[:httpport]]' -> (host, port, httpport); ValueError if
    malformed, None if empty."""
    text = (text or '').strip()
    if not text:
        return None
    parts = text.split(':')
    if len(parts) > 3 or not parts[0]:
        raise ValueError('bad meta-server address %r' % (text,))
    try:
        port = int(parts[1]) if len(parts) > 1 and parts[1] else DEFAULT_PORT
        httpport = (int(parts[2]) if len(parts) > 2 and parts[2]
                    else DEFAULT_HTTP_PORT)
    except ValueError:
        raise ValueError('bad meta-server address %r' % (text,))
    if not (0 < port < 65536 and 0 < httpport < 65536):
        raise ValueError('bad meta-server address %r' % (text,))
    return parts[0], port, httpport

def configured_address():
    """The text of the meta-server setting, environment first, then the
    configuration file of the web page (local options of this host), then
    DEFAULT_ADDRESS.  An empty setting means none."""
    text = os.environ.get(ENVIRON_VAR)
    if text is not None:
        return text
    try:
        from common import configfile
    except ImportError:
        import configfile
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir)
    try:
        with open(configfile.path(root)) as f:
            data = ast.literal_eval(f.read().strip() or '{}')
    except (OSError, SyntaxError, ValueError):
        data = {}
    text = data.get(gethostname(), {}).get('metaserver')
    if text is None:
        return DEFAULT_ADDRESS
    return text

def address():
    """(host, port, httpport) of the meta-server, or None if none is set
    or the setting cannot be read (a message is printed then)."""
    text = configured_address()
    try:
        return parse_address(text)
    except ValueError as e:
        print('*** %s' % e, file=sys.stderr)
        return None

def list_url(addr):
    return 'http://%s:%d/bub-n-bros.html' % (addr[0], addr[2])

def connect(failure=[], addr=None, say=None):
    if say is None:
        say = lambda line: print(line, file=sys.stderr)
    if len(failure) >= 2:
        return None
    if addr is None:
        addr = address()
    if addr is None:
        print('*** %s' % NOT_SET, file=sys.stderr)
        return None
    say('Connecting to the meta-server %s:%d...' % addr[:2])
    try:
        s = socket(AF_INET, SOCK_STREAM)
        s.settimeout(CONNECT_TIMEOUT)
        s.connect(addr[:2])
        s.settimeout(None)
    except error as e:
        say('*** cannot contact meta-server %s:%d: %s' % (addr[:2] + (e,)))
        failure.append(e)
        return None
    else:
        say('connected to the meta-server %s:%d' % addr[:2])
    return s

def reachable(addr):
    """None if the meta-server at addr accepts a connection, else the
    reason, as text."""
    try:
        s = create_connection(addr[:2], CONNECT_TIMEOUT)
    except (error, OSError) as e:
        return str(e) or e.__class__.__name__
    s.close()
    return None

# Python 2 tuned thread switching with sys.setcheckinterval(): 4096
# bytecodes normally (the game loop runs undisturbed), 64 while the
# helper threads of a connection handshake must answer quickly.  Python 3
# switches threads by time instead; the default (5 ms) plays the role
# of the normal setting and 0.5 ms that of the fast one.
def set_fast_thread_switching(fast):
    sys.setswitchinterval(0.0005 if fast else 0.005)

set_fast_thread_switching(False)


def float2str(f):
    # don't trust locale issues and write a string with a '.'
    s = str(int(f*1000000.0))
    return s[:-6] + '.' + s[-6:]

def str2float(s):
    try:
        return float(s)
    except:
        # locale issues may prevent float() from decoding the string
        s = s.strip()
        try:
            i = s.index('.')
        except ValueError:
            try:
                i = s.index(',')
            except ValueError:
                i = len(s)
        frac = s[i+1:]
        return float(s[:i] or '0') + float(frac or '0')/(10**len(frac))


# ____________________________________________________________
# Game Servers

# The ways of a join through the meta-server (back-connect, simultaneous
# SYN, stream over UDP) are named by the client's secret, which a v4
# client sends in each of its requests and over the connection that won
# (CMSG_HELLO): then the server stops the others at once.  An
# older client's join has no name, and its ways run out on their own.
JOIN_STOP_CHECK = 0.1       # how soon a way sees that its join is over

class JoinWays:
    def __init__(self):
        import _thread
        self.lock = _thread.allocate_lock()
        self.over = {}          # {secret: time}, for UDP_JOIN_MEMORY

    def is_over(self, secret):
        if secret is None:
            return False
        now = time.monotonic()
        with self.lock:
            for sec, t in list(self.over.items()):
                if now > t + UDP_JOIN_MEMORY:
                    del self.over[sec]
            return secret in self.over

    def done(self, secret):
        "The client of join 'secret' connected: the other ways stop."
        if isinstance(secret, int):
            with self.lock:
                self.over[secret] = time.monotonic()

joinways = JoinWays()

def join_secret(rest):
    # the trailing field of a v4 client's request: the secret of its join
    if rest and isinstance(rest[0], int) and 0 <= rest[0] < 65536:
        return rest[0]
    return None

def connect_unless_over(s, addr, limit, secret):
    """Connect the TCP socket 's' to 'addr' within 'limit' seconds,
    unless the join 'secret' is over first: then False.  Raise error if
    it fails."""
    import errno
    waiting = set(getattr(errno, name) for name in
                  ('EINPROGRESS', 'EWOULDBLOCK', 'EALREADY',
                   'WSAEWOULDBLOCK') if hasattr(errno, name))
    end = time.monotonic() + limit
    s.setblocking(False)
    err = s.connect_ex(addr)
    while err in waiting:
        if joinways.is_over(secret):
            return False
        left = end - time.monotonic()
        if left <= 0:
            raise timeout('timed out')
        iwtd, owtd, ewtd = select([], [s], [s], min(JOIN_STOP_CHECK, left))
        if owtd or ewtd:
            err = s.getsockopt(SOL_SOCKET, SO_ERROR)
    if err:
        raise error(err, os.strerror(err))
    s.setblocking(True)
    return True

class MetaClientSrv(MessageSocket):
    """A game server's connection to the meta-server.  Registrar reads
    it and sends on it, in a thread of its own."""

    def __init__(self, s, game):
        MessageSocket.__init__(self, s)
        self.game = game
        self.lastwakeup = None
        # the streams over UDP being made, or just made: {client address:
        # [secret, state, time, the requests logged]}, see udp_request()
        self.udpjoins = {}
        import _thread
        self.udplock = _thread.allocate_lock()
        self.closed = 0

    def close(self):
        if not self.closed:
            self.disconnect()
        try:
            self.s.close()
        except error:
            pass

    def disconnect(self):
        self.closed = 1
        print('disconnected from the meta-server', file=sys.stderr)

    def msg_wakeup(self, origin, *rest):
        print('client %s is attempting to join through the meta-server'
              % origin.decode('ascii'), file=sys.stderr)
        if self.lastwakeup is None or time.monotonic()-self.lastwakeup > 4.0:
            def fastresponses(wakeup):
                set_fast_thread_switching(True)
                time.sleep(12.01)
                if self.lastwakeup == wakeup:
                    set_fast_thread_switching(False)
            import _thread
            self.lastwakeup = time.monotonic()
            _thread.start_new_thread(fastresponses, (self.lastwakeup,))

    def msg_connect(self, origin, port, *rest):
        secret = join_secret(rest)
        if joinways.is_over(secret):
            return      # late: the client connected another way
        def connect(origin, port):
            host, _ = origin.decode('ascii').split(':')
            addr = host, port
            s = socket(AF_INET, SOCK_STREAM)
            print('TCP backconnecting to %s:%d' % addr, file=sys.stderr)
            try:
                if not connect_unless_over(s, addr, INDIRECT_WAIT, secret):
                    s.close()
                    return
            except error as e:
                s.close()
                print('TCP backconnecting to %s:%d failed: %s' % (addr + (e,)),
                      file=sys.stderr)
            else:
                self.game.newclient_threadsafe(
                    s, addr, 'TCP, back-connect (meta-server)')
        import _thread
        _thread.start_new_thread(connect, (origin, port))

    def msg_udp_conn(self, origin, secret, port, *rest):
        # the client asks us to send to it (an older client only listens:
        # see msg_punch)
        host, _ = origin.decode('ascii').split(':')
        self.udp_request((host, port), secret,
                         'client %s asks for a stream over UDP'
                         % origin.decode('ascii'))

    def msg_punch_probe(self, nonce, udpport, *rest):
        # a client asked the meta-server to introduce us: show it the
        # address of our game port from outside
        endpoint = getattr(self.game, 'udp_endpoint', lambda: None)()
        if endpoint is not None:
            try:
                endpoint.sendto(nonce, (self.s.getpeername()[0], udpport))
            except error:
                pass

    def msg_punch(self, origin, host, port, secret, *rest):
        # the meta-server introduced us to a client: both send to each
        # other, until each NAT lets in what comes from the other
        addr = host.decode('ascii'), port
        self.udp_request(addr, secret,
                         'client %s asks for a stream over UDP, introduced'
                         ' by the meta-server' % origin.decode('ascii'))

    def udp_request(self, addr, secret, asks):
        # A join of a client has one secret, and one handshake for its
        # address: its introduction and its requests keep that handshake
        # sending.  A request that comes after its stream is made is
        # ignored, as a new handshake would take the address from that
        # stream.  A request with another secret is a new join (an older
        # client asks again with a new secret).
        if not (isinstance(secret, int) and 0 <= secret < 65536 and
                isinstance(addr[1], int) and 0 < addr[1] < 65536):
            return      # from the network: not what a client sends
        if joinways.is_over(secret):
            return      # late: the client connected (another way)
        # Each kind of request is logged once per join, while the
        # handshake still waits for the client.
        now = time.monotonic()
        with self.udplock:
            for a, j in list(self.udpjoins.items()):
                if j[1] == 'connected' and now > j[2] + UDP_JOIN_MEMORY:
                    del self.udpjoins[a]
            join = self.udpjoins.get(addr)
            new = join is None or join[0] != secret
            if new:
                join = self.udpjoins[addr] = [secret, 'sending',
                                              now + UDP_SEND_TIME, set()]
            elif join[1] == 'sending':
                join[2] = now + UDP_SEND_TIME
            log = join[1] == 'sending' and asks not in join[3]
            if log:
                join[3].add(asks)
        if log:
            print(asks, file=sys.stderr)
        if new:
            import _thread
            _thread.start_new_thread(self.udp_accept, (addr, secret, join))

    def udp_state(self, addr, join, state):
        # the handshake 'join' got an answer (state 'answered'), made the
        # stream ('connected'), or failed (None)
        with self.udplock:
            if self.udpjoins.get(addr) is join:
                if state is None:
                    del self.udpjoins[addr]
                else:
                    join[1:3] = [state, time.monotonic()]

    def udp_accept(self, addr, secret, join):
        s = sock = None
        try:
            # through the game's UDP port if it has one: then the client's
            # NAT only needs to let in what comes from there
            endpoint = getattr(self.game, 'udp_endpoint', lambda: None)()
            if endpoint is not None:
                s = endpoint.open_peer(addr)
            else:
                s = socket(AF_INET, SOCK_DGRAM)
                s.connect(addr)
            print('stream over UDP: connecting to %s:%d' % addr,
                  file=sys.stderr)
            mysecret = random.randrange(0, 65536)
            packet = b'B' + bytes([  secret & 0xFF,   secret >> 8,
                                   mysecret & 0xFF, mysecret >> 8])
            from socketoverudp import SocketOverUdp
            from socketoverudp import SOU_RANGE_START, SOU_RANGE_STOP
            while time.monotonic() < join[2]:
                if joinways.is_over(secret):
                    s.close()           # the client connected another way
                    self.udp_state(addr, join, None)
                    return
                #print 'sending', repr(packet)
                s.send(packet)
                iwtd, owtd, ewtd = select([s], [], [], 0.25)
                if s in iwtd:
                    #print 'reading'
                    try:
                        inbuf = s.recv(SocketOverUdp.PACKETSIZE)
                    except error:
                        inbuf = b''
                        # try again?
                        iwtd, owtd, ewtd = select([s], [], [], 0.35)
                        if s in iwtd:
                            try:
                                inbuf = s.recv(SocketOverUdp.PACKETSIZE)
                            except error:
                                pass
                    #print 'got', repr(inbuf)
                    if (inbuf and
                        SOU_RANGE_START <= inbuf[0] < SOU_RANGE_STOP):
                        break
            else:
                print('stream over UDP to %s:%d: no answer' % addr,
                      file=sys.stderr)
                s.close()
                self.udp_state(addr, join, None)
                return
            self.udp_state(addr, join, 'answered')
            sock = SocketOverUdp(s, (mysecret, secret))
            def wait():
                # True if a packet came within 5 s, None if the join is
                # over meanwhile (another way won)
                end = time.monotonic() + 5.0
                while not joinways.is_over(secret):
                    left = end - time.monotonic()
                    if left <= 0:
                        return False
                    if sock.wait(min(JOIN_STOP_CHECK, left)):
                        return True
                return None
            data = sock._decode(inbuf)
            #print 'decoded as', repr(data)
            expected = b'[bnb c->s]' + packet[3:5]
            while len(data) < len(expected) + 2:
                #print 'waiting for more'
                got = wait()
                if got is None:
                    sock.close()
                    self.udp_state(addr, join, None)
                    return
                if not got:
                    print('stream over UDP to %s:%d: the handshake timed out'
                          % addr, file=sys.stderr)
                    sock.close()
                    self.udp_state(addr, join, None)
                    return
                #print 'decoding more'
                try:
                    data += sock.recv()
                except error as e:      # e.g. the client closed it
                    print('stream over UDP to %s:%d: %s' % (addr + (e,)),
                          file=sys.stderr)
                    sock.close()
                    self.udp_state(addr, join, None)
                    return
                #print 'now data is', repr(data)
            if data[:-2] != expected:
                print('stream over UDP to %s:%d: bad handshake data' % addr,
                      file=sys.stderr)
                sock.close()
                self.udp_state(addr, join, None)
                return
            sock.sendall(b'[bnb s->c]' + data[-2:])
            sock.flush()
            #print 'waiting for the last dot...'
            while 1:
                got = wait()
                if got is None:
                    sock.close()
                    self.udp_state(addr, join, None)
                    return
                if not got:
                    print('stream over UDP to %s:%d: the handshake timed out'
                          % addr, file=sys.stderr)
                    sock.close()
                    self.udp_state(addr, join, None)
                    return
                try:
                    data = sock.recv(200)
                except error as e:
                    print('stream over UDP to %s:%d: %s' % (addr + (e,)),
                          file=sys.stderr)
                    sock.close()
                    self.udp_state(addr, join, None)
                    return
                if data:
                    break
            if data != b'^':
                print('stream over UDP to %s:%d: bad handshake data' % addr,
                      file=sys.stderr)
                sock.close()
                self.udp_state(addr, join, None)
                return
            #print 'done!'
            self.udp_state(addr, join, 'connected')
        except error as e:
            # e.g. no way to the client: the join is over
            print('stream over UDP to %s:%d: %s' % (addr + (e,)),
                  file=sys.stderr)
            if sock is not None:
                sock.close()
            elif s is not None:
                s.close()
            self.udp_state(addr, join, None)
            return
        self.game.newclient_threadsafe(
            sock, addr, 'stream over UDP (meta-server)')

    def msg_ping(self, origin, *rest):
        # ping time1  -->  pong time2 time1
        self.s.sendall(message(MMSG_ROUTE, origin,
                               RMSG_PONG, float2str(time.monotonic()).encode('ascii'),
                               *rest))

    def msg_sync(self, origin, clientport, time3, time2, time1, *rest):
        secret = join_secret(rest)
        if joinways.is_over(secret):
            return      # late: the client connected another way
        time4 = time.monotonic()
        s = socket(AF_INET, SOCK_STREAM)
        s.bind(('', INADDR_ANY))
        _, serverport = s.getsockname()
        self.s.sendall(message(MMSG_ROUTE, origin,
                               RMSG_CONNECT, serverport, clientport))
        #print 'times:', time1, time2, time3, time4
        doubleping = (str2float(time3)-str2float(time1)) + (time4-str2float(time2))
        connecttime = time4 + doubleping / 4.0
        def connect(origin, port, connecttime, s):
            host, _ = origin.decode('ascii').split(':')
            addr = host, port
            delay = connecttime - time.monotonic()
            #print 'sleep(%r)' % delay
            if 0.0 <= delay <= 10.0:
                time.sleep(delay)
            try:
                if not connect_unless_over(s, addr, INDIRECT_WAIT, secret):
                    s.close()
                    return
            except error:
                s.close()
            else:
                self.game.newclient_threadsafe(
                    s, addr, 'TCP, simultaneous SYN (meta-server)')
        import _thread
        _thread.start_new_thread(connect, (origin, clientport, connecttime, s))

    MESSAGES = {
        RMSG_CONNECT: msg_connect,
        RMSG_WAKEUP:  msg_wakeup,
        RMSG_PING:    msg_ping,
        RMSG_SYNC:    msg_sync,
        RMSG_UDP_CONN:msg_udp_conn,
        RMSG_PUNCH_PROBE: msg_punch_probe,
        RMSG_PUNCH:   msg_punch,
        }

# The seconds before each new attempt to reach the meta-server, after a
# lost connection or a failed attempt (the last one then again): a short
# loss costs little, and an unreachable meta-server is not flooded.
RETRY_DELAYS = (2.0, 5.0, 10.0, 20.0, 40.0, 60.0)

# how long a meta-server may take to answer
ANSWER_TIMEOUT = 10.0       # MMSG_LIST
START_TIMEOUT = 30.0        # MMSG_START

# A game server sends MMSG_START first, which lists it, and goes on (its
# MMSG_INFO) only after START_OK from a meta-server of its protocol
# version or newer; else it closes the connection, which unlists it.
# After START_UNAVAILABLE, or no answer within START_TIMEOUT (a
# meta-server held up, or older than 4, which never answers), it tries
# again later, as for an unreachable meta-server.  After anything else
# (START_REFUSED, another status, an older meta-server, or not a
# meta-server at all), it is not listed there until the meta-server's
# address changes or the game registers anew (a restart, or a new game
# after a game over).
class Registrar:
    """A game server's listing on the meta-server, kept up by a thread of
    its own: the game never waits for the meta-server, and when it cannot
    be reached, or the connection is lost, the thread tries again (but
    see above)."""

    def __init__(self, game, info, start):
        import threading
        self.game = game
        self.lock = threading.Lock()
        self.info = info        # the latest MMSG_INFO
        self.info_sent = False
        self.start = start      # the latest MMSG_START
        self.outbox = []        # other messages to send
        self.stopped = False
        self.wake_r, self.wake_w = socketpair()
        threading.Thread(target=self.run, daemon=True).start()

    # ---- in the game's thread ----

    def update(self, info, start):
        with self.lock:
            self.info = info
            self.info_sent = False
            self.start = start      # for the next connection
        self.wakeup()

    def send(self, data):
        with self.lock:
            self.outbox.append(data)
        self.wakeup()

    def send_traceback(self):
        import traceback, io
        f = io.StringIO()
        print(sys.version, file=f)
        print('platform:   ', sys.platform, file=f)
        print('argv:       ', [os.path.basename(a) for a in sys.argv[:1]]
              + sys.argv[1:], file=f)
        print('version tag:', VERSION_TAG, file=f)
        print(file=f)
        traceback.print_exc(file = f)
        self.send(message(MMSG_TRACEBACK, f.getvalue().encode('utf-8')))

    def stop(self):
        self.stopped = True
        self.wakeup()

    def wakeup(self):
        try:
            self.wake_w.send(b'!')
        except error:
            pass

    # ---- in the thread ----

    def setstatus(self, status):
        if metaclisrv is self:
            self.game.metastatus = status

    def wait(self, delay):
        """Sleep, unless stopped."""
        end = time.monotonic() + delay
        while not self.stopped:
            left = end - time.monotonic()
            if left <= 0:
                break
            if select([self.wake_r], [], [], left)[0]:
                self.wake_r.recv(1024)

    def ask_start(self, s, start):
        """Send MMSG_START, and wait for the meta-server's answer: its
        (status, protocol version) and the data after it, or None if it
        does not answer within START_TIMEOUT.  Raises error if the
        connection is lost, NotAMetaServer if what comes is not our
        messages."""
        s.sendall(start)
        end = time.monotonic() + START_TIMEOUT
        buf = b''
        while not self.stopped:
            left = end - time.monotonic()
            if left <= 0:
                break
            iwtd = select([s, self.wake_r], [], [], left)[0]
            if self.wake_r in iwtd:
                self.wake_r.recv(1024)
            if s in iwtd:
                data = s.recv(2048)
                if not data:
                    if buf:
                        raise NotAMetaServer    # not a whole message
                    raise error('connection closed')
                buf += data
                while True:
                    try:
                        msg, buf = decodemessage(buf)
                    except NOT_MESSAGES:
                        raise NotAMetaServer
                    if msg is None:
                        break
                    if (msg[0] == RMSG_START and len(msg) > 2 and
                            isinstance(msg[1], int) and
                            isinstance(msg[2], int)):
                        return msg[1:3], buf
        return None, b''

    def run(self):
        failed = None           # how the last attempt failed, if it did
        failures = 0            # in a row
        given_up = None         # the address of a meta-server not to try
        next_attempt = time.monotonic()
        try:
            while not self.stopped:
                self.wait(next_attempt - time.monotonic())
                if self.stopped:
                    break
                addr = address()
                if addr != given_up:
                    given_up = None         # another address: tried
                if addr is None or addr == given_up:
                    next_attempt = time.monotonic() + RETRY_DELAYS[-1]
                    continue
                with self.lock:
                    start = self.start
                try:
                    s = create_connection(addr[:2], CONNECT_TIMEOUT)
                    s.settimeout(None)
                    keepalive(s)
                except (error, OSError) as e:
                    state = 'unreachable'
                    why = ('*** cannot reach the meta-server %s:%d: %s'
                           % (addr[:2] + (e,)))
                else:
                    try:
                        answer, rest = self.ask_start(s, start)
                    except NotAMetaServer:
                        answer, rest = 'not a meta-server', b''
                    except error:
                        # lost before it answered: as any lost connection
                        s.close()
                        failed = None
                        failures = 1
                        next_attempt = time.monotonic() + RETRY_DELAYS[0]
                        self.setstatus('unreachable')
                        continue
                    if self.stopped:
                        s.close()
                        break
                    if answer == 'not a meta-server':
                        status, version = 'notmeta', None
                    else:
                        status, version = answer or (None, None)
                    if status == START_OK and version >= PROTOCOL_VERSION:
                        state = None
                    else:
                        s.close()
                        if status == 'notmeta':
                            state = 'notmeta'
                            why = '*** %s:%d is not a meta-server' % addr[:2]
                        elif status is None:
                            state = 'noanswer'
                            why = ('*** no answer from the meta-server %s:%d'
                                   % addr[:2])
                        elif status not in (START_OK, START_UNAVAILABLE):
                            # refused, or a status this version does not
                            # know: as refused
                            state = 'refused'
                            why = ('*** refused by the meta-server %s:%d'
                                   % addr[:2])
                        elif status == START_OK:
                            state = 'outofdate'
                            why = ('*** the meta-server %s:%d is out of date'
                                   ' (protocol %d < %d)'
                                   % (addr[:2] + (version, PROTOCOL_VERSION)))
                        else:
                            state = 'unavailable'
                            why = ('*** the meta-server %s:%d is temporarily'
                                   ' unavailable' % addr[:2])
                if state in ('notmeta', 'refused', 'outofdate'):
                    # not tried again (see the comment above Registrar)
                    print(why, file=sys.stderr)
                    given_up = addr
                    failed = None
                    failures = 0
                    next_attempt = time.monotonic()
                    self.setstatus(state)
                    continue
                if state is not None:
                    delay = RETRY_DELAYS[min(failures, len(RETRY_DELAYS) - 1)]
                    if failed != state:
                        print('%s (trying again in %d seconds, then less '
                              'often)' % (why, delay), file=sys.stderr)
                    failed = state
                    failures += 1
                    next_attempt = time.monotonic() + delay
                    self.setstatus(state)
                    continue
                failed = None
                failures = 0
                print('connected to the meta-server %s:%d' % addr[:2],
                      file=sys.stderr)
                conn = MetaClientSrv(s, self.game)
                with self.lock:
                    self.info_sent = False
                try:
                    conn.handle(rest)       # what came after the answer
                    self.serve(conn)
                except Exception:
                    import traceback
                    traceback.print_exc()
                conn.close()
                next_attempt = time.monotonic() + RETRY_DELAYS[0]
                failures = 1    # that wait was the first
                if not self.stopped:
                    self.setstatus('unreachable')
        finally:
            self.wake_r.close()
            self.wake_w.close()

    def serve(self, conn):
        while not self.stopped and not conn.closed:
            with self.lock:
                data = b''.join(self.outbox)
                del self.outbox[:]
                listing = None
                if not self.info_sent:
                    listing = self.info
                    self.info_sent = True
            try:
                if listing is not None:
                    conn.s.sendall(listing)
                    self.setstatus('listed')
                if data:
                    conn.s.sendall(data)
            except error:
                conn.disconnect()
                break
            iwtd, owtd, ewtd = select([conn.s, self.wake_r], [], [])
            if self.wake_r in iwtd:
                self.wake_r.recv(1024)
            if conn.s in iwtd:
                try:
                    conn.receive()
                except error:
                    conn.disconnect()

metaclisrv = None       # the Registrar of this game server

def meta_register(game):
    """List the game on the meta-server, or update its listing.  This
    does not wait: game.metastatus becomes 'listed' or 'unreachable'."""
    global metaclisrv
    import gamesrv
    info = {}
    if game.FnDesc:
        info['desc'] = game.FnDesc or ''
        info['extradesc'] = game.FnExtraDesc() or ''

    s = gamesrv.opentcpsocket()
    hs = gamesrv.openhttpsocket()
    port = int(gamesrv.displaysockport(s))
    info['httpport'] = gamesrv.displaysockport(hs)
    # 4 and up answer RMSG_PUNCH_PROBE (see msg_punch_probe()): the
    # meta-server may introduce clients to us
    info['protocol'] = PROTOCOL_VERSION

    if joinways.done not in gamesrv.joined_hooks:
        gamesrv.joined_hooks.append(joinways.done)
    info = message(MMSG_INFO, encodedict(info))
    start = message(MMSG_START, port, PROTOCOL_VERSION)
    if metaclisrv is None:
        metaclisrv = Registrar(game, info, start)
    else:
        metaclisrv.update(info, start)

def meta_unregister(game):
    global metaclisrv
    if metaclisrv:
        metaclisrv.stop()
        metaclisrv = None


# ____________________________________________________________
# Game Clients

class Event:
    def __init__(self):
        import _thread
        self.lock = _thread.allocate_lock()
        self.lock.acquire()
    def signal(self):
        try:
            self.lock.release()
        except:
            pass
    def wait1(self):
        self.lock.acquire()


class MetaClientCli:

    def __init__(self, serverkey, backconnectport, metaserver):
        import _thread
        self.metaserver = metaserver[:2]    # (host, port), TCP and UDP
        self.resultsocket = None
        self.resulthow = None
        self.foundlock = _thread.allocate_lock()
        self.serverkey = serverkey
        self.backconnectport = backconnectport
        self.threads = {}
        self.s = None           # the connection to the meta-server
        self.udpsock = None     # the UDP socket we show the meta-server
        self.udpshown = False   # the meta-server knows its address,
        self.gotudpport = None  # which is this (host, port)
        self.metaversion = None # its protocol version, with its answer
        self.nohost = False     # the server is not on the meta-server
        self.directdone = False # the direct TCP attempt is over
        # the join's name in each request, and its secret for the stream
        # over UDP (see JoinWays)
        self.secret = random.randrange(0, 65536)
        self.joined = False     # run() returned: the threads say no more

    def run(self):
        import _thread
        print('Trying to connect to', self.serverkey, file=sys.stderr)
        self.starttime = time.monotonic()
        self.ev = Event()
        self.ev2 = Event()
        self.buffer = b""
        self.sendlock = _thread.allocate_lock()
        self.recvlock = _thread.allocate_lock()
        self.inputmsgqueue = []
        self.metatried = Event()    # the first connexion to the meta-server
        _thread.start_new_thread(self.start_meta, ())
        _thread.start_new_thread(self.bipbip, ())
        self.startthread(self.try_direct_connect)
        self.startthread(self.try_indirect_connect, INDIRECT_DELAY)
        while self.resultsocket is None:
            self.threadsleft()
            self.ev.wait1()
        if self.s is not None:
            self.ev2.wait1()        # our UDP port shown, for the frames
        with self.foundlock:
            print('connected:', self.resulthow, file=sys.stderr)
            self.joined = True
            # the sockets prepared for simultaneous SYNs that never came
            # (a SYN's thread takes its own, see try_synconnect())
            for s in getattr(self, 'socketcache', {}).values():
                s.close()
        # for the game (see pclient.py): the secret, which it says over the
        # connection that won, and the server and meta-server, for which
        # it answers the pings of the local network
        host, port = self.serverkey.split(':')
        PORTS['*join*'] = self.secret, (host, int(port)), self.metaserver
        return self.resultsocket

    def start_meta(self):
        # in a thread of its own: the direct TCP attempt does not wait for
        # the meta-server (a lost connection request costs up to
        # CONNECT_TIMEOUT)
        self.keep_meta(connect(addr=self.metaserver, say=self.say))
        self.metatried.signal()
        if self.s is not None and self.resultsocket is None:
            self.acquire_udp_port()
        else:
            # no meta-server, or a join without it: no outside UDP port
            self.ev2.signal()

    def keep_meta(self, s):
        # a connection to the meta-server that comes after the join is
        # closed at once, as done() closes the others
        with self.foundlock:
            if not self.joined:
                self.s = s
                return
        if s is not None:
            s.close()

    def say(self, line):
        # for the threads that go on after the join (the meta-server's):
        # nothing after run() returned
        with self.foundlock:
            if not self.joined:
                print(line, file=sys.stderr)

    def found(self, s, how, line):
        # the attempts run in threads of their own: only the one that wins
        # prints its line
        with self.foundlock:
            if self.resultsocket is None:
                print(line, file=sys.stderr)
                self.resulthow = how
                self.resultsocket = s
                return
        s.close()               # another way won meanwhile

    def done(self):
        set_fast_thread_switching(False)
        # the game does not use the meta-server: the thread that reads it
        # then ends (see _readnextmsg())
        with self.foundlock:
            s = self.s
        if s is not None:
            try:
                s.shutdown(SHUT_RDWR)
            except error:
                pass

    def bipbip(self):
        while self.resultsocket is None:
            time.sleep(0.31416)
            self.ev.signal()

    def startthread(self, fn, sleep=0.0, args=()):
        import _thread
        def bootstrap(fn, atom, sleep, args):
            try:
                time.sleep(sleep)
                if self.resultsocket is None:
                    fn(*args)
            finally:
                del self.threads[atom]
                self.ev.signal()
        atom = object()
        self.threads[atom] = time.monotonic()
        _thread.start_new_thread(bootstrap, (fn, atom, sleep, args))

    def threadsleft(self):
        if self.nohost and self.directdone:
            sys.exit(1)     # no way left: both said why
        if not self.threads:
            print('*** failed to connect.', file=sys.stderr)
            sys.exit(1)
        if time.monotonic() >= self.starttime + JOIN_TIMEOUT:
            print('*** time out, giving up.', file=sys.stderr)
            sys.exit(1)

    def timeleft(self, limit):
        # what a way may wait: at most 'limit', and not past JOIN_TIMEOUT
        # (a little at least: a socket time-out of 0 does not wait at all)
        return max(0.01, min(limit,
                             self.starttime + JOIN_TIMEOUT - time.monotonic()))

    def try_direct_connect(self):
        host, port = self.serverkey.split(':')
        port = int(port)
        s = socket(AF_INET, SOCK_STREAM)
        self.say('trying a direct TCP connection to %s:%d' % (host, port))
        try:
            s.settimeout(self.timeleft(JOIN_TIMEOUT))
            s.connect((host, port))
            s.settimeout(None)
        except error as e:
            self.say('direct TCP connection to %s:%d failed: %s'
                     % (host, port, e))
        else:
            self.found(s, 'direct TCP', 'direct TCP connection to %s:%d '
                       'accepted' % (host, port))
        finally:
            self.directdone = True

    def try_indirect_connect(self):
        import _thread, time
        self.metatried.wait1()
        if not self.s:
            self.keep_meta(connect(addr=self.metaserver, say=self.say))
            if self.s:
                self.start_udp_connect()
        if not self.s:
            return
        self.say('trying TCP through the meta-server: server back-connect'
                 ' and simultaneous SYN')
        self.routemsg(RMSG_WAKEUP, self.secret)
        self.startthread(self.try_backconnect)
        self.socketcache = {}
        tries = [0.6, 0.81, 1.2, 1.69, 2.6, 3.6, 4.9, 6.23]
        for delay in tries:
            self.startthread(self.send_ping, delay)
        while self.resultsocket is None:
            msg = self.inputmsg()
            now = time.monotonic()
            if self.resultsocket is not None:
                break
            if msg[0] == RMSG_CONNECT:
                # connect serverport clientport
                self.startthread(self.try_synconnect, args=msg[1:])
            if msg[0] == RMSG_PONG:
                # pong time2 time1  -->  sync port time3 time2 time1
                if len(self.socketcache) < len(tries):
                    s = socket(AF_INET, SOCK_STREAM)
                    s.bind(('', INADDR_ANY))
                    _, port = s.getsockname()
                    with self.foundlock:
                        if self.joined:
                            s.close()
                            break
                        self.socketcache[port] = s
                    self.routemsg(RMSG_SYNC, port, float2str(now).encode('ascii'),
                                  *(msg[2:4] + (self.secret,)))

    def sendmsg(self, data):
        self.sendlock.acquire()
        try:
            self.s.sendall(data)
        finally:
            self.sendlock.release()

    def routemsg(self, *rest):
        self.sendmsg(message(MMSG_ROUTE, self.serverkey.encode('ascii'), *rest))

    def _readnextmsg(self, blocking):
        # Not blocking: nothing if another thread reads, as that thread
        # takes in the answers that we wait for (gotudpport, punchreply).
        if not self.recvlock.acquire(blocking):
            return
        try:
            while 1:
                try:
                    msg, self.buffer = decodemessage(self.buffer)
                except NOT_MESSAGES:
                    # whatever answers there is not a meta-server: the ways
                    # through it stop, the direct attempt goes on
                    if not self.nohost:
                        self.say('*** %s:%d is not a meta-server'
                                 % self.metaserver[:2])
                    self.nohost = True
                    self.buffer = b''
                    if self.joined:
                        self.s.close()
                    sys.exit()
                if msg is not None:
                    if msg[0] == RMSG_UDP_ADDR:
                        if len(msg) > 3 and isinstance(msg[3], int):
                            self.metaversion = msg[3]
                        if len(msg) > 2:
                            self.gotudpport = msg[1].decode('ascii'), int(msg[2])
                        continue
                    if (msg[0] == RMSG_PUNCH and len(msg) > 1 and
                            msg[1] == self.serverkey.encode('ascii')):
                        self.punchreply = msg[2:]   # () if no introduction
                        continue
                    if (msg[0] == RMSG_NO_HOST and
                            msg[1] == self.serverkey.encode('ascii')):
                        # the ways through the meta-server stop; the
                        # direct TCP attempt goes on
                        if not self.nohost:
                            self.say('*** server %s is not registered on'
                                     ' the meta-server' % self.serverkey)
                        self.nohost = True
                        continue
                    self.inputmsgqueue.append(msg)
                    return
                iwtd, owtd, ewtd = select([self.s], [], [], 0)
                if not iwtd:
                    if self.inputmsgqueue or not blocking:
                        return
                why = ''
                try:
                    data = self.s.recv(2048)
                except error as e:      # e.g. reset
                    data, why = b'', ': %s' % e
                if not data:
                    self.say('disconnected from the meta-server' + why)
                    if self.joined:
                        self.s.close()
                    sys.exit()
                self.buffer += data
        finally:
            self.recvlock.release()

    def inputmsg(self):
        self._readnextmsg(blocking=True)
        return self.inputmsgqueue.pop(0)

    def try_backconnect(self):
        s1 = socket(AF_INET, SOCK_STREAM)
        try:
            s1.bind(('', self.backconnectport or INADDR_ANY))
            s1.listen(1)
        except error as e:
            # e.g. a fixed port that is taken: the other ways go on
            s1.close()
            self.say('cannot listen for the TCP back-connect on port %d: %s'
                     % (self.backconnectport or INADDR_ANY, e))
            return
        _, port = s1.getsockname()
        self.routemsg(RMSG_CONNECT, port, self.secret)
        self.say('waiting for a TCP back-connect to port %d' % port)
        iwtd, owtd, ewtd = select([s1], [], [], self.timeleft(INDIRECT_WAIT))
        if s1 in iwtd:
            s, addr = s1.accept()
            self.found(s, 'TCP, back-connect', 'accepted the server TCP '
                       'back-connect from %s:%d' % addr[:2])
        elif self.resultsocket is None:
            self.say('TCP back-connect to port %d: no answer' % port)

    def send_ping(self):
        if self.nohost:
            return
        sys.stderr.write('. ')
        self.routemsg(RMSG_PING, float2str(time.monotonic()).encode('ascii'))

    def try_synconnect(self, origin, remoteport, localport, *rest):
        sys.stderr.write('+ ')
        with self.foundlock:
            if self.joined:
                return
            s = self.socketcache.pop(localport, None)
        if s is None:
            return      # not one of ours, or asked twice
        remotehost, _ = origin.decode('ascii').split(':')
        remoteaddr = remotehost, remoteport
        try:
            s.settimeout(self.timeleft(INDIRECT_WAIT))
            s.connect(remoteaddr)
        except error:
            s.close()
            return
        s.settimeout(None)
        self.found(s, 'TCP, simultaneous SYN', 'simultaneous TCP SYN '
                   'connect to %s:%d succeeded' % remoteaddr)

    def try_udp_connect(self):
        # the requests go through the meta-server
        if self.s and not self.nohost:
            self.say('no TCP connection yet: trying the stream over UDP')
            try:
                self.attempt_udp_connect(
                    self.starttime + JOIN_TIMEOUT - HANDSHAKE_TIME)
            except error as e:
                # e.g. no way to the server, or none to the meta-server
                # any more: the other ways go on
                self.say('stream over UDP: %s' % e)

    def attempt_udp_connect(self, deadline):
        # One secret for the whole join, and both requests at once: the
        # introduction by the meta-server, after which both sides send to
        # the other (not asked of an older meta-server, and none comes
        # for an older server), and the plain request, where only
        # the server sends.  The plain request goes again while we
        # listen, until 'deadline', and in the handshake, so that the
        # server keeps sending: the first of its packets that gets
        # through wins.  The introduction goes again more often, until it
        # is answered.
        # the socket of the join (host '': not shown to the meta-server)
        if '*udpsock*' in PORTS:
            s, (host, port) = PORTS['*udpsock*']
        else:
            s = self.udpsock
            if s is None:
                s = socket(AF_INET, SOCK_DGRAM)
                s.bind(('', INADDR_ANY))
            host, port = '', s.getsockname()[1]
        if self.s and not host:
            # its address from outside, for the introduction
            if self.show_udp_port(s, time.monotonic() + UDP_ASK_AGAIN):
                self.udpshown = True
                host, port = self.gotudpport
        # the frames take it if another way wins (see pclient.py)
        PORTS['*udpsock*'] = s, (host, port)
        secret = originalsecret = self.secret
        self.routemsg(RMSG_UDP_CONN, secret, port, PROTOCOL_VERSION)
        nextask = time.monotonic() + UDP_ASK_AGAIN
        # the introduction is at the address the meta-server saw (see
        # show_udp_port())
        self.punchreply = None
        # (an older meta-server does not introduce, and says no version)
        introducing = bool(self.s and self.udpshown and
                           (self.metaversion or 0) >= 4)
        nextintro = 0.0
        punchaddr = None
        secret = b'B' + bytes([secret & 0xFF, secret >> 8])
        nextpunch = 0.0
        while True:
            # Stop as soon as another connection won: the game then uses
            # this UDP socket for its frames (and may close it), and
            # reading them here would leave the game waiting for them.
            if self.resultsocket is not None or self.nohost:
                return
            now = time.monotonic()
            if now >= deadline:
                self.say('stream over UDP: no answer from the server, given'
                         ' up')
                return
            timeout = deadline - now
            if introducing:
                reply = self.punchreply
                if reply is not None:
                    # the server's game port from outside, or nothing
                    introducing = False
                    if len(reply) >= 2:
                        punchaddr = reply[0].decode('ascii'), reply[1]
                        self.say('stream over UDP: introduced by the'
                                 ' meta-server, sending to %s:%d' % punchaddr)
                    else:
                        self.say('stream over UDP: no introduction by the'
                                 ' meta-server')
                else:
                    self._readnextmsg(blocking=False)
                    timeout = min(timeout, 0.05)
            if introducing:
                if now >= nextintro:
                    self.sendmsg(message(MMSG_PUNCH,
                                         self.serverkey.encode('ascii'),
                                         originalsecret, PROTOCOL_VERSION))
                    nextintro = now + PUNCH_ASK_AGAIN
                timeout = min(timeout, max(0, nextintro - now))
            if now >= nextask:
                self.routemsg(RMSG_UDP_CONN, originalsecret, port,
                              PROTOCOL_VERSION)
                nextask = now + UDP_ASK_AGAIN
            timeout = min(timeout, max(0, nextask - now))
            if punchaddr is not None:
                # our NAT then lets in what the server sends us
                if now >= nextpunch:
                    try:
                        s.sendto(datagram(message(DMSG_PUNCH)), punchaddr)
                    except error:
                        pass
                    nextpunch = now + 0.2
                timeout = min(timeout, max(0, nextpunch - now))
            try:
                iwtd, owtd, ewtd = select([s], [], [], timeout)
                if self.resultsocket is not None:
                    return
                if s not in iwtd:
                    continue
                packet, addr = s.recvfrom(200)
            except (error, ValueError):
                if s.fileno() < 0:
                    return  # the game closed it
                continue    # e.g. an ICMP error on Windows (WinError 10054)
            if packet.startswith(secret) and len(packet) == 5:
                break
        s.connect(addr)
        #print 'got', repr(packet)
        remotesecret = packet[3] | (packet[4] << 8)
        secret = random.randrange(0, 65536)
        secret = bytes([secret & 0xFF, secret >> 8])
        packet = b'[bnb c->s]' + packet[3:5] + secret
        del PORTS['*udpsock*']     # the stream's now
        from socketoverudp import SocketOverUdp
        sock = SocketOverUdp(s, (originalsecret, remotesecret))
        try:
            #print 'sending', repr(packet)
            sock.sendall(packet)
            sock.flush()
            data = b''
            expected = b'[bnb s->c]' + secret
            # The handshake may take until the join gives up, and asking
            # again keeps the server listening for it: each side repeats what
            # is lost.
            until = deadline + HANDSHAKE_TIME
            while len(data) < len(expected):
                #print 'waiting'
                if self.resultsocket is not None:
                    sock.close()    # another way won meanwhile
                    return
                now = time.monotonic()
                if now >= until:
                    self.say('stream over UDP: the handshake timed out')
                    sock.close()
                    return
                if now >= nextask:
                    self.routemsg(RMSG_UDP_CONN, originalsecret, port,
                                  PROTOCOL_VERSION)
                    nextask = now + UDP_ASK_AGAIN
                if not sock.wait(min(until, nextask) - now):
                    continue
                #print 'we get:'
                try:
                    data += sock.recv()
                except error as e:
                    self.say('stream over UDP: %s' % e)
                    sock.close()
                    return
                #print repr(data)
            if data != expected:
                self.say('stream over UDP: bad handshake data from %s:%d'
                         % addr)
                sock.close()
            else:
                sock.sendall(b'^')
                sock.flush()
                self.found(sock, 'stream over UDP', 'stream over UDP: the '
                           'handshake succeeded with %s:%d' % addr)
        except error:
            sock.close()    # the server's side then ends too
            raise

    def show_udp_port(self, s, until):
        """Show the meta-server the UDP socket 's', until it answers with
        the address it sees (self.gotudpport), which it keeps for the
        introduction.  True if it did by 'until'.  Each round sends both
        again (either can be lost or late), and an answer to any of them
        will do."""
        pattern = hex(random.randrange(0, sys.maxsize)).encode('ascii')
        while True:
            if self.gotudpport:
                return True
            if time.monotonic() >= until or self.nohost:
                return False
            try:
                s.sendto(pattern, self.metaserver)
            except error:
                pass
            time.sleep(0.05)    # so that it comes first
            self.sendmsg(message(MMSG_UDP_ADDR, pattern, PROTOCOL_VERSION))
            time.sleep(0.05)
            self._readnextmsg(blocking=False)

    def acquire_udp_port(self):
        # the UDP socket of the join, maybe the one of the fixed port that
        # Client.py bound: the meta-server says where it is seen from
        # outside, which can be another port
        try:
            if '*udpsock*' in PORTS:
                s, _ = PORTS['*udpsock*']
            else:
                s = socket(AF_INET, SOCK_DGRAM)
                s.bind(('', INADDR_ANY))
            self.udpsock = s
            if self.show_udp_port(s, time.monotonic() + UDP_SHOW_TIME):
                PORTS['*udpsock*'] = s, self.gotudpport
                self.udpshown = True
                udphost, udpport = self.gotudpport
                self.say('UDP port %d is visible from outside on %s:%d'
                         % (s.getsockname()[1], udphost, udpport))
            else:
                self.say('UDP port %d: no answer from the meta-server yet'
                         % s.getsockname()[1])
                # the frames take it all the same
                PORTS['*udpsock*'] = s, ('', s.getsockname()[1])
            self.start_udp_connect()
        finally:
            self.ev2.signal()

    def start_udp_connect(self):
        # once we have the meta-server: its requests go through it
        self.startthread(self.try_udp_connect, max(0.0,
            self.starttime + UDP_STREAM_DELAY - time.monotonic()))


def meta_connect(serverkey, backconnectport=None, metaserver=None):
    metaserver = metaserver or address()
    if metaserver is None:
        print('*** %s' % NOT_SET, file=sys.stderr)
        return None
    c = MetaClientCli(serverkey, backconnectport, metaserver)
    s = c.run()
    c.done()
    return s

def print_server_list(addr=None):
    if addr is None:
        addr = address()
    s = connect(addr=addr)
    if s is not None:
        msg = None
        try:
            s.settimeout(ANSWER_TIMEOUT)
            s.sendall(message(MMSG_LIST, PROTOCOL_VERSION))
            buffer = b""
            while msg is None:
                data = s.recv(8192)
                if not data:
                    print('disconnected from the meta-server', file=sys.stderr)
                    return
                buffer += data
                msg, buffer = decodemessage(buffer)
        except timeout:
            print('*** no answer from the meta-server %s:%d' % addr[:2],
                  file=sys.stderr)
            return
        except error as e:
            print('disconnected from the meta-server: %s' % e,
                  file=sys.stderr)
            return
        except NOT_MESSAGES:
            msg = None
        finally:
            s.close()
        if msg is None or msg[0] != RMSG_LIST or len(msg) < 2:
            print('*** %s:%d is not a meta-server' % addr[:2],
                  file=sys.stderr)
            return
        entries = decodedict(msg[1])
        if not entries:
            print('No registered server.', file=sys.stderr)
        else:
            print()
            print(' %-25s | %-30s | %s' % (
                'server', 'game', 'players'))
            print('-'*27+'+'+'-'*32+'+'+'-'*11)
            for key, value in list(entries.items()):
                if ':' in key:
                    try:
                        addr, _, _ = gethostbyaddr(key[:key.index(':')])
                    except:
                        pass
                    else:
                        addr = '%-27s' % (addr,)
                        if len(addr) < 28: addr += '|'
                        addr = '%-60s' % (addr,)
                        if len(addr) < 61: addr += '|'
                        print(addr)
                value = decodedict(value)
                print(' %-25s | %-30s | %s' % (
                    key, totext(value.get('desc', '<no description>')),
                    totext(value.get('extradesc', ''))))
            print()

if __name__ == '__main__':
    print_server_list()
