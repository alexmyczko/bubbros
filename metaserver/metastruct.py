import sys, os
LOCALDIR = __file__
LOCALDIR = os.path.abspath(os.path.dirname(LOCALDIR))
sys.path.insert(0, os.path.dirname(LOCALDIR))

from common.msgstruct import *
from socket import error

MMSG_INFO     = b'I'    # the description shown in the list
MMSG_START    = b'+'    # port, protocol version (older: port): list me
                        # (from 4: answered with RMSG_START)
MMSG_STOP     = b'-'
MMSG_LIST     = b'L'    # protocol version (older: nothing)
MMSG_ROUTE    = b'R'
MMSG_TRACEBACK= b'T'
MMSG_UDP_ADDR = b'U'    # pattern, protocol version (older: pattern)
MMSG_PUNCH    = b'H'    # serverkey, secret, protocol version: introduce
                        # me to this server (UDP), at the address
                        # MMSG_UDP_ADDR showed

RMSG_WAKEUP   = b'w'
RMSG_PING     = b'p'
RMSG_PONG     = b'o'
RMSG_SYNC     = b'y'
RMSG_CONNECT  = b'c'
RMSG_LIST     = b'l'    # the list, protocol version of the
                        # meta-server (older: the list)
RMSG_UDP_ADDR = b'u'    # host, port, protocol version of the
                        # meta-server (older: host, port), or nothing
RMSG_UDP_CONN = b'd'    # secret, port, protocol version (older:
                        # secret, port)
RMSG_NO_HOST  = b'?'
RMSG_PUNCH_PROBE = b'q' # nonce, udpport: send nonce to this UDP port
RMSG_PUNCH    = b'h'    # to the server: client key, host, port, secret,
                        # protocol version of the client
                        # to the client: server key, host, port (or
                        # nothing: no introduction)
RMSG_START    = b's'    # status, protocol version of the meta-server:
                        # the answer to the MMSG_START of a server of 4
                        # and up

# RMSG_START's status: a server sends its MMSG_INFO only after START_OK
# from a meta-server of its protocol version or newer; it tries again
# later only after START_UNAVAILABLE (e.g. the list is full), not after
# START_REFUSED or another status
START_OK = 0
START_UNAVAILABLE = 1
START_REFUSED = 2


# A listed server and the meta-server say nothing while nobody joins:
# TCP keepalive probes keep a NAT from forgetting their connection, and
# end one whose other side is gone, in KEEPALIVE_IDLE + KEEPALIVE_COUNT *
# KEEPALIVE_INTERVAL seconds (2 minutes; more where the system does not
# take the count).
KEEPALIVE_IDLE = 60
KEEPALIVE_INTERVAL = 15
KEEPALIVE_COUNT = 4

def keepalive(s):
    import socket
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        # (macOS names the idle time TCP_KEEPALIVE)
        names = [('TCP_KEEPIDLE', KEEPALIVE_IDLE),
                 ('TCP_KEEPALIVE', KEEPALIVE_IDLE),
                 ('TCP_KEEPINTVL', KEEPALIVE_INTERVAL),
                 ('TCP_KEEPCNT', KEEPALIVE_COUNT)]
        names = [(getattr(socket, name), value) for name, value in names
                 if hasattr(socket, name)]
        if names:
            for option, value in names:
                s.setsockopt(socket.IPPROTO_TCP, option, value)
        elif hasattr(socket, 'SIO_KEEPALIVE_VALS'):     # older Windows
            s.ioctl(socket.SIO_KEEPALIVE_VALS,
                    (1, KEEPALIVE_IDLE * 1000, KEEPALIVE_INTERVAL * 1000))
    except (OSError, ValueError):
        pass    # the system's own times, or none

# A dict travels as one '#' message per item.  Keys are text; values are
# ints, text or binary data (e.g. a PNG icon).  Text is sent as UTF-8.
# The receiver cannot tell text from binary, so decodedict() returns str
# keys and leaves the values as bytes: the reader decodes what it shows.

def _tobytes(value):
    if isinstance(value, str):
        return value.encode('utf-8')
    return value

def encodedict(dict):
    data = []
    for key, value in list(dict.items()):
        data.append(message(b'#', _tobytes(key), _tobytes(value)))
    return b''.join(data)

def encodelist(list):
    return message(b'[', *[_tobytes(x) for x in list])

def decodedict(buffer):
    result = {}
    while 1:
        msg, buffer = decodemessage(buffer)
        if msg is None or len(msg) < 3 or msg[0] != b'#':
            break
        result[msg[1].decode('utf-8', 'replace')] = msg[2]
    return result

def decodelist(buffer):
    msg, buffer = decodemessage(buffer)
    assert msg[0] == b'['
    return list(msg[1:])

def totext(value):
    """Show a value from decodedict() as text."""
    if isinstance(value, bytes):
        return value.decode('utf-8', 'replace')
    return str(value)


class MessageSocket:
    
    def __init__(self, s):
        self.s = s
        self.buffer = b""

    def receive(self):
        try:
            data = self.s.recv(2048)
        except error:
            data = b''
        if not data:
            self.disconnect()
            return
        self.handle(data)

    def handle(self, data):
        self.buffer += data
        while 1:
            msg, self.buffer = decodemessage(self.buffer)
            if msg is None:
                break
            if msg[0] not in self.MESSAGES:
                print('unknown message %r' % (msg[0],), file=sys.stderr)
            else:
                fn = self.MESSAGES[msg[0]]
                fn(self, *msg[1:])
