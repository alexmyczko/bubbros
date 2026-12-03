#! /usr/bin/env python3

import sys, os, ast
from socket import *
from select import select
import struct, zlib, hashlib
import time
from common.msgstruct import *
from common.pixmap import decodepixmap, cliprect
from common import hostchooser, configfile
from common.transport import NativeTransport
import modes
from modes import KeyPressed, KeyReleased
import caching

#import psyco; psyco.full()

# switch to udp_over_tcp if the udp socket didn't receive at least 60% of
# the packets sent by the server, three pings in a row (the server pings
# once it sent a kbyte, then 0.8 s later, 0.2 s more each time, up to
# 2.4 s): counted from the start for 12 pings (~19.5 s), then over the
# last 10, 9, and from then on 8 pings (19.2 s); 90% received since the
# last ping is a recovery, and a ping without anything new sent says
# nothing
UDP_EXPECTED_RATIO = 0.60
UDP_RECOVERED_RATIO = 0.90
UDP_WINDOW = (12, 10, 9, 8)


def loadpixmap(dpy, data, colorkey=None):
    """The display's pixmap and the image size (w, h)."""
    w, h, data = decodepixmap(data)     # checks the size
    if colorkey is None:
        colorkey = -1
    elif colorkey < 0:
        r, g, b = struct.unpack("BBB", data[:3])
        colorkey = b | (g<<8) | (r<<16)
    return dpy.pixmap(w, h, data, colorkey), (w, h)

class Icon:
    alpha = 255
    def __init__(self, playfield):
        self.playfield = playfield
        self.size = 0, 0
    def __getattr__(self, attr):
        if attr == 'pixmap':
            self.pixmap = self.playfield.getpixmap(self.bmpcode)
            self.rect = cliprect(self.rect,
                                 self.playfield.pixmapsizes[self.bmpcode])
            if hasattr(self.playfield.dpy, 'getopticon'):
                ico = self.playfield.dpy.getopticon(
                    self.pixmap, self.originalrect, self.alpha)
                if ico is not None:
                    self.pixmap = ico
                    self.rect = None
            return self.pixmap
        elif attr in ('bmpcode', 'rect'):
            raise KeyError(attr)
        elif attr == 'originalrect':
            self.originalrect = self.rect
            return self.originalrect
        raise AttributeError(attr)
    def clear(self):
        if 'pixmap' in self.__dict__:
            del self.pixmap

class DataChunk(caching.Data):
    SOURCEDIR = os.path.abspath(os.path.join(os.path.dirname(caching.__file__),
                                             os.pardir))
    CACHEDIR  = os.path.join(SOURCEDIR, 'cache')
    TOTAL = 0

    def __init__(self, fileid):
        caching.Data.__init__(self)
        self.fileid = fileid
        self.pending = []
        self.progresshook = None

    def server_md5(self, playfield, filename, position, length, checksum):
        if (0, position) in self.pending:
            return    # already requested (by the music prefetcher)
        if self.content is not None and position in self.content:
            block = self.content[position]
            if (isinstance(block, caching.MemoryBlock) and
                len(block.data) == length and
                hashlib.md5(block.data).digest() == checksum):
                return    # already received
        if not self.loadfrom(filename, position, length, checksum):
            self.pending.append((0, position))
            playfield.transport.sendall_tcp(message(CMSG_DATA_REQUEST, self.fileid,
                                        position, length))

    def server_patch(self, position, data, lendata):
        #print 'server_patch', self.fileid, position, len(data)
        prev = DataChunk.TOTAL >> 10
        DataChunk.TOTAL += lendata
        total = DataChunk.TOTAL >> 10
        if total != prev:
            print("downloaded %dkb of data from server" % total)
        self.store(position, data)
        try:
            self.pending.remove((0, position))
        except ValueError:
            pass
        else:
            while self.pending and self.pending[0][0]:
                callback = self.pending[0][1]
                del self.pending[0]
                callback(self)

    MUSIC_BLOCK = 44100      # gamesrv.Music filerate: one second of music

    def wav_size(self):
        # size of the whole file, from the WAV header in the first block
        if self.content is None or 0 not in self.content:
            return None
        block = self.content[0]
        if isinstance(block, caching.FileBlock) and not block.complete:
            return None
        head = block.read()[:12]
        if len(head) < 12 or head[:4] != b'RIFF' or head[8:12] != b'WAVE':
            return None
        return struct.unpack('<I', head[4:8])[0] + 8

    def music_complete(self):
        # True when the whole music file can be played
        if self.content is None:
            return True     # frozen into a file already
        block = self.content.get(0)
        if (isinstance(block, caching.FileBlock) and block.readonly and
            block.complete):
            return True     # the client has the game's own copy of the file
        size = self.wav_size()
        if size is None:
            return False
        return not self.missing_music_blocks(size, 1)

    def missing_music_blocks(self, size, limit):
        covered = []
        for pos, block in self.content.items():
            if isinstance(block, caching.MemoryBlock):
                covered.append((pos, pos + len(block.data)))
            elif block.complete:
                covered.append((pos, pos + block.length))
        covered.sort()
        result = []
        for pos in range(0, size, self.MUSIC_BLOCK):
            end = min(pos + self.MUSIC_BLOCK, size)
            ok = False
            for a, b in covered:
                if a <= pos and end <= b:
                    ok = True
                    break
            if not ok:
                result.append((pos, end - pos))
                if len(result) >= limit:
                    break
        return result

    def prefetch_music(self, playfield, in_flight=12):
        # The server streams music at playing speed (a 10 MB tune takes
        # minutes).  Ask for the rest of the file ourselves instead.
        if self.music_complete():
            return
        size = self.wav_size()
        if size is None:
            return
        pending = len([p for p in self.pending if p[0] == 0])
        for pos, length in self.missing_music_blocks(size, 100):
            if pending >= in_flight:
                break
            if (0, pos) in self.pending:
                continue
            self.pending.append((0, pos))
            playfield.transport.sendall_tcp(message(CMSG_DATA_REQUEST, self.fileid,
                                        pos, length))
            pending += 1

    def when_ready(self, callback):
        if self.pending:
            self.pending.append((1, callback))
        else:
            callback(self)


class Playfield:
    TASKBAR_HEIGHT = 48
    udp_token = None            # (port, token) from MSG_UDP_TOKEN
    udp_punch_next = udp_punch_until = 0.0
    
    def __init__(self, s, sockaddr):
        self.s = s
        self.sockaddr = sockaddr
        # everything sent to the server goes through the transport layer
        # (see common/transport.py); self.s is kept for select()
        self.transport = NativeTransport(s, blocking=True)
        self.transport.set_low_delay()

        initialbuf = b""
        while 1:
            t = self.transport.recv_tcp(200)
            if not t and not hasattr(self.s, 'RECV_CAN_RETURN_EMPTY'):
                raise error("connexion closed")
            initialbuf += t
            if len(initialbuf) >= len(MSG_WELCOME):
                head = initialbuf[:len(MSG_WELCOME)]
                tail = initialbuf[len(MSG_WELCOME):]
                if head != MSG_WELCOME:
                    raise error("connected to something not a game server")
                if b'\n' in tail:
                    break
        n = tail.index(b'\n')
        line2 = tail[:n]
        self.initialbuf = tail[n+1:]

        self.gameident = line2.strip().decode('utf-8', 'replace')
##        self.datapath = None
##        if self.gameident.endswith(']'):
##            i = self.gameident.rfind('[')
##            if i >= 0:
##                self.gameident, self.datapath = (self.gameident[:i].strip(),
##                                                 self.gameident[i+1:-1])
        print("connected to %r." % self.gameident)
        self.transport.sendall_tcp(message(CMSG_PROTO_VERSION, 4))

    def setup(self, mode, udp_over_tcp):
        self.playing = {}   # 0, 1, or 'l' for local
        self.keys = {}
        self.keycodes = {}
        self.last_key_event = (None, None)
        self.dpy = None
        self.snd = None
        self.pixmaps = {}   # {bmpcode: dpy_pixmap}
        self.pixmapsizes = {}   # {bmpcode: (w, h)}
        self.bitmaps = {}   # {bmpcode: (fileid_or_data, colorkey)}
        self.icons = {}
        self.sounds = {}
        self.currentmusic = None
        self.fileids = {}
        self.sprites = []
        self.playingsounds = {}
        self.playericons = {}
        self.screenmode = mode
        self.initlevel = 0
        if 'udp_over_tcp' in mode[-1]:
            udp_over_tcp = mode[-1]['udp_over_tcp']
        self.trackcfgmtime = None
        if 'cfgfile' in mode[-1]:
            self.trackcfgfile = mode[-1]['cfgfile']
        else:
            self.trackcfgfile = configfile.path(DataChunk.SOURCEDIR)
        self.udpsock = None
        self.udpsock_low = None
        self.udpsock2 = None
        self.accepted_broadcast = 0
        self.tcpbytecounter = 0
        self.udpbytecounter = 0
        # (sent by the server, received) at the start and at the pings
        self.udpwindow = [(0, 0)]
        self.udppings = 0
        if udp_over_tcp == 1:
            self.start_udp_over_tcp()
        else:
            self.pending_udp_data = None
            if udp_over_tcp == 'auto':
                self.udpsock_low = 0
        self.dyndecompress = [[None, None, None, None] for i in range(8)]
        self.dynnorepeat = None

    def run(self, mode, udp_over_tcp='auto'):
        self.setup(mode, udp_over_tcp)
        # the control page sends SIGUSR1 when the player asks to join
        # again while this window is open: bring it to the front
        self.raise_requested = False
        import signal
        if hasattr(signal, 'SIGUSR1'):
            signal.signal(signal.SIGUSR1, self.request_raise)
        try:
            self.mainloop()
        finally:
            if self.dpy:
                self.dpy.close()
            try:
                self.s.close()
            except:
                pass

    def request_raise(self, *ignored):
        self.raise_requested = True

    def raise_window(self):
        self.raise_requested = False
        if hasattr(self.dpy, 'raise_window'):
            self.dpy.raise_window()

    def mainloop(self):
        pss = hostchooser.serverside_ping()
        self.initial_iwtd = [self.s, pss]
        self.iwtd = self.initial_iwtd[:]
        self.animdelay = 0.0
        inbuf = self.process_inbuf(self.initialbuf)
        self.initialbuf = b""
        errors = 0
        while 1:
            if self.dpy:
                self.processkeys()
            iwtd, owtd, ewtd = select(self.iwtd, [], [], self.animdelay)
            self.animdelay = 0.5
            if self.udp_token:
                self.udp_punch()
            if self.raise_requested and self.dpy:
                self.raise_window()
            if self.dpy:
                self.processkeys()
            if self.s in iwtd:
                inputdata = self.transport.recv_tcp(0x6000)
                if not inputdata and self.transport.at_eof():
                    print("Disconnected by the server.")
                    return
                self.tcpbytecounter += len(inputdata)
                inbuf += inputdata
                inbuf = self.process_inbuf(inbuf)
            if self.dpy:
                if self.udpsock in iwtd:
                    udpdata1 = None
                    while self.udpsock in iwtd:
                        try:
                            udpdata = self.transport.recv_udp(65535)
                        except BlockingIOError:
                            break       # nothing there after all
                        except error as e:
                            print(e, file=sys.stderr)
                            errors += 1
                            if errors > 10:
                                raise
                            break
                        if udpdata[:1] == b'.':
                            # a control datagram, not a frame
                            self.udp_control(udpdata)
                            iwtd, owtd, ewtd = select(self.iwtd, [], [], 0)
                            continue
                        self.udpbytecounter += len(udpdata)
                        if len(udpdata) > 3 and 0x80 <= udpdata[0] < 0x90:
                            udpdata = self.dynamic_decompress(udpdata)
                        if udpdata is not None:
                            udpdata1 = udpdata
                        iwtd, owtd, ewtd = select(self.iwtd, [], [], 0)
                    if udpdata1 is not None:
                        self.update_sprites(udpdata1)
                if self.udpsock2 in iwtd:
                    while self.udpsock2 in iwtd:
                        udpdata = self.udpsock2.recv(65535)
                        self.udpbytecounter += len(udpdata)
                        if udpdata == BROADCAST_MESSAGE:
                            if not self.accepted_broadcast:
                                self.transport.sendall_tcp(message(CMSG_UDP_PORT, MSG_BROADCAST_PORT))
                                self.accepted_broadcast = 1
                                #self.udpsock_low = None
                            udpdata = b''
                        iwtd, owtd, ewtd = select(self.iwtd, [], [], 0)
                    if udpdata and self.accepted_broadcast:
                        self.update_sprites(udpdata)
                if self.pending_udp_data:
                    self.update_sprites(self.pending_udp_data)
                    self.pending_udp_data = b''
                self.update_music()
                erasetb = self.taskbarmode and self.draw_taskbar()
                eraseov = self.draw_overlay()
                d = self.dpy.flip()
                if d:
                    self.animdelay = min(self.animdelay, d)
                if self.snd:
                    d = self.snd.flop()
                    if d:
                        self.animdelay = min(self.animdelay, d)
                if eraseov:
                    self.erase_overlay(eraseov)
                if erasetb:
                    self.erase_taskbar(erasetb)
            if pss in iwtd:
                hostchooser.answer_ping(pss, self.gameident, self.sockaddr)

    def process_inbuf(self, inbuf):
        while inbuf:
            values, inbuf = decodemessage(inbuf)
            if not values:
                break  # incomplete message
            fn = Playfield.MESSAGES.get(values[0], self.msg_unknown)
            fn(self, *values[1:])
        return inbuf

    def dynamic_decompress(self, udpdata):
        # Format of a UDP version 3 packet:
        #    header byte:     0x80 - 0x87    packet from thread 0 - 7
        #                  or 0x88 - 0x8F    reset packet from thread 0 - 7
        #    previous frame in same thread (1 byte)
        #    frame number (1 byte)
        thread = self.dyndecompress[udpdata[0] & 7]
        # thread==[decompress, lastframenumber, recompressed, lastframedata]
        prevframe = udpdata[1]
        thisframe = udpdata[2]
        #print '---'
        #for t in self.dyndecompress:
        #    print repr(t)[:120]
        #print
        #print `udpdata[:3]`

        if udpdata[0] >= 0x88:
            # reset
            d = caching.stream_inflater()
            if prevframe != thisframe:  # if not global sync point
                # sync point from a previous frame
                # find all threads with the same prevframe
                threads = [t for t in self.dyndecompress if prevframe == t[1]]
                if not threads:
                    return None   # lost
                # find a thread with already-recompressed data
                for t in threads:
                    if t[2]:
                        data = t[3]
                        break
                else:
                    # recompress and cache the prevframe data
                    t = threads[0]
                    data = t[3]
                    co = zlib.compressobj(6)
                    data = co.compress(data) + co.flush(zlib.Z_SYNC_FLUSH)
                    t[2] = 1
                    t[3] = data
                d(data)  # use it to initialize the state of the decompressobj
                #print d
            thread[0] = d
        elif prevframe != thread[1]:
            #print 'lost'
            return None   # lost
        else:
            d = thread[0]
        # go forward in thread
        try:
            framedata = d(udpdata[3:])
            #print d
            thread[1] = thisframe
            thread[2] = 0
            thread[3] = framedata
            if thisframe == self.dynnorepeat:
                return None
            self.dynnorepeat = thisframe
            return framedata
        except zlib.error:
            #print 'crash'
            return None

    def geticon(self, icocode):
        try:
            return self.icons[icocode]
        except KeyError:
            ico = self.icons[icocode] = Icon(self)
            return ico

    def getpixmap(self, bmpcode):
        try:
            return self.pixmaps[bmpcode]
        except KeyError:
            data, colorkey = self.bitmaps[bmpcode]
            if isinstance(data, bytes):     # inline data, else a DataChunk
                data = caching.inflate(data)
            else:
                if data.pending:
                    raise KeyError
                data = data.read()
            pixmap, self.pixmapsizes[bmpcode] = loadpixmap(self.dpy, data,
                                                           colorkey)
            self.pixmaps[bmpcode] = pixmap
            return pixmap

    def update_sprites(self, udpdata):
        sprites = self.sprites
        unpack = struct.unpack

        currentsounds = {}
        base = 0
        while udpdata[base+4:base+6] == b'\xFF\xFF':
            key, lvol, rvol = struct.unpack("!hBB", udpdata[base:base+4])
            try:
                snd = self.sounds[key]
            except KeyError:
                pass  # ignore sounds with bad code  (probably not defined yet)
            else:
                n = self.playingsounds.get(key)
                if n:
                    currentsounds[key] = n-1
                elif self.snd:
                    self.snd.play(snd,
                                  lvol / 255.0,
                                  rvol / 255.0)
                    currentsounds[key] = 4
            base += 6
        self.playingsounds = currentsounds
        
        for j in range(len(sprites)):
            if sprites[j][0] != udpdata[base:base+6]:
                removes = sprites[j:]
                del sprites[j:]
                removes.reverse()
                eraser = self.dpy.putppm
                for reserved, eraseargs in removes:
                    eraser(*eraseargs)
                break
            base += 6
        #print "%d sprites redrawn" % (len(udpdata)/6-j)
        try:
            overlayer = self.dpy.overlayppm
        except AttributeError:
            getter = self.dpy.getppm
            setter = self.dpy.putppm
            for j in range(base, len(udpdata)-5, 6):
                info = udpdata[j:j+6]
                x, y, icocode = unpack("!hhh", info[:6])
                try:
                    ico = self.icons[icocode]
                    sprites.append((info, (x, y, getter((x, y) + ico.size))))
                    setter(x, y, ico.pixmap, ico.rect)
                except KeyError:
                    #print "bad ico code", icocode
                    pass  # ignore sprites with bad ico (probably not defined yet)
        else:
            for j in range(base, len(udpdata)-5, 6):
                info = udpdata[j:j+6]
                x, y, icocode = unpack("!hhh", info[:6])
                try:
                    ico = self.icons[icocode]
                    overlay = overlayer(x, y, ico.pixmap, ico.rect, ico.alpha)
                    sprites.append((info, overlay))
                except KeyError:
                    #print "bad ico code", icocode
                    pass  # ignore sprites with bad ico (probably not defined yet)

        t0, n = self.painttimes
        n = n + 1
        if n == 50:
            t = time.time()
            t, t0 = t-t0, t
            if t:
                print("%.2f images per second,  %.1f kbytes per second" % (
                    float(n)/t,
                    float(self.tcpbytecounter+self.udpbytecounter)/1024/t))
                self.tcpbytecounter = -self.udpbytecounter
            n = 0
        self.painttimes = t0, n

    def get_taskbar(self):
        y0 = self.height - self.TASKBAR_HEIGHT
        iconlist = []
        f = 1.5 * time.time()
        f = f-int(f)
        pi = list(self.playericons.items())
        pi.sort()
        xpos = 0
        for id, ico in pi:
            if self.playing.get(id) != 'l':
                w, h = ico.size
                xpos += w * 5 // 3
                if not self.playing.get(id):
                    y = self.height - h
                    if self.keydefinition and id == self.keydefinition[0]:
                        num, icons = self.keys[self.nextkeyname()]
                        ico = icons[int(f*len(icons))-1]
                        y = y0 + (self.TASKBAR_HEIGHT-ico.size[1]) // 2
                        self.animdelay = 0.04
                    iconlist.append((xpos-w, y, ico, id))
        pi.reverse()
        f = f * (1.0-f) * 4.0
        xpos = self.width
        for id, ico in pi:
            if self.playing.get(id) == 'l':
                w, h = ico.size
                xpos -= w * 5 // 3
                dy = self.TASKBAR_HEIGHT - h - 1
                y = self.height - h - int(dy*f)
                iconlist.append((xpos, y, ico, id))
                self.animdelay = 0.04
        return y0, iconlist

    def clic_taskbar(self, xxx_todo_changeme):
        (cx,cy) = xxx_todo_changeme
        y0, icons = self.get_taskbar()
        if cy >= y0:
            for x, y, ico, id in icons:
                if x <= cx < x+ico.size[0]:
                    return id
        return None

    def draw_taskbar(self):
        y0, icons = self.get_taskbar()
        rect = (0, y0, self.width, self.TASKBAR_HEIGHT)
        bkgnd = self.dpy.getppm(rect)
        self.dpy.taskbar(rect)
        for x, y, ico, id in icons:
            try:
                self.dpy.putppm(x, y, ico.pixmap, ico.rect)
            except KeyError:
                pass
        return y0, bkgnd

    def erase_taskbar(self, xxx_todo_changeme1):
        (y0, bkgnd) = xxx_todo_changeme1
        self.dpy.putppm(0, y0, bkgnd)

    # ---- on-screen help and volume messages (rows of overlay.ppm) ----
    OVERLAY_W, OVERLAY_H = 440, 22
    OV_HELP1, OV_HELP2, OV_VOLUME0, OV_MUTED, OV_NOSOUND = 0, 1, 2, 8, 9

    def draw_overlay(self):
        rows = []
        if ('l' not in list(self.playing.values()) and
            getattr(self.dpy, 'controlkey', None)):
            rows.append(self.OV_HELP2)   # until somebody plays
        if time.time() < self.overlay_until:
            rows.append(self.overlay_message)
        if not rows:
            return None
        if self.overlay_pixmap is None:
            path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                'overlay.ppm')
            try:
                f = open(path, 'rb')
                data = f.read()
                f.close()
                self.overlay_pixmap, _ = loadpixmap(self.dpy, data)
            except (IOError, OSError):
                self.overlay_pixmap = False
        if not self.overlay_pixmap:
            return None
        w, h = self.OVERLAY_W, self.OVERLAY_H
        x = (self.width - w) // 2
        y = 8
        rect = (x, y, w, h * len(rows))
        bkgnd = self.dpy.getppm(rect)
        for i, row in enumerate(rows):
            self.dpy.putppm(x, y + i*h, self.overlay_pixmap, (0, row*h, w, h))
        self.animdelay = min(self.animdelay, 0.1)
        return x, y, bkgnd

    def erase_overlay(self, info):
        x, y, bkgnd = info
        self.dpy.putppm(x, y, bkgnd)

    def show_message(self, row):
        self.overlay_message = row
        self.overlay_until = time.time() + 2.0

    def control(self, what):
        # the client's own keys: volume and mute
        snd = self.snd
        if snd is None or not hasattr(snd, 'set_volume'):
            self.show_message(self.OV_NOSOUND)
            return
        if what == 'mute':
            snd.set_muted(not snd.muted)
        else:
            step = (what == 'volume-up') and 0.2 or -0.2
            snd.set_volume(min(1.0, max(0.0, round((snd.volume + step) * 5) / 5.0)))
            snd.set_muted(False)
        if snd.muted:
            self.show_message(self.OV_MUTED)
        else:
            self.show_message(self.OV_VOLUME0 + int(round(snd.volume * 5)))

    def nextkeyname(self):
        pid, df = self.keydefinition
        undef = [(num, keyname) for keyname, (num, icons) in list(self.keys.items())
                 if keyname not in df and icons]
        if undef:
            num, keyname = min(undef)
            return keyname
        else:
            return None

    def startplaying(self):
        if hasattr(self.s, 'udp_over_udp_mixer'):
            # for SocketOverUdp: reuse the UDP address
            port = self.s.getsockname()[1]
            self.udpsock_low = None
            self.s.udp_over_udp_decoder = self.udp_over_udp_decoder
            self.start_udp_over_tcp()
        elif self.pending_udp_data is not None:
            port = MSG_INLINE_FRAME
        else:
            peer = None
            if self.udp_token:
                peer = self.transport.getpeername()[0], self.udp_token[0]
            if '*udpsock*' in PORTS:
                # the port seen from outside by the meta-server
                udpsock, (_, port) = PORTS['*udpsock*']
                self.transport.bind_udp(sock=udpsock, peer=peer)
            else:
                _, port = self.transport.bind_udp(
                    PORTS.get('CLIENT', INADDR_ANY), peer=peer)
            self.udpsock = self.transport.udpsock
            # Send a datagram to the server: our NAT then lets in what
            # comes from there.  A server that gave us a token learns
            # from where it came, and sends the frames there.
            if self.udp_token:
                self.udp_punch_until = time.time() + 5.0
                self.udp_punch()
            else:
                self.transport.send_udp(b'.')
            self.iwtd.append(self.udpsock)
            self.initial_iwtd.append(self.udpsock)
        # the server sends the frames to this port at our address
        outbound = []
        outbound.append(message(CMSG_UDP_PORT, port))
        if self.snd and self.snd.has_music:
            outbound.append(message(CMSG_ENABLE_MUSIC, 1))
            outbound.append(message(CMSG_PING))
        self.transport.sendall_tcp(b''.join(outbound))

    def udp_punch(self):
        # several times a second until the first frame comes (a datagram
        # can be lost), then now and then: some NATs forget the way in
        # if nothing goes out
        t = time.time()
        if self.udpsock is None or t < self.udp_punch_next:
            return
        try:
            self.transport.send_udp(datagram(message(DMSG_TOKEN,
                                                     self.udp_token[1])))
        except error:
            pass
        if t < self.udp_punch_until and not self.udpbytecounter:
            self.udp_punch_next = t + 0.25
            self.animdelay = min(self.animdelay, 0.25)
        else:
            self.udp_punch_next = t + 15.0

    def msg_udp_token(self, port, token, *rest):
        self.udp_token = port, token

    def udp_control(self, data):
        # none known yet: the types this client does not know are ignored
        for values in decodedatagram(data):
            fn = self.UDP_MESSAGES.get(values[0])
            if fn is not None:
                fn(self, *values[1:])

    UDP_MESSAGES = {}

    def start_udp_over_tcp(self):
        self.pending_udp_data = b''
        self.udp_over_tcp_decompress = caching.stream_inflater()
        self.udpsock_low = None
        for name in ('udpsock', 'udpsock2'):
            sock = getattr(self, name)
            if sock is not None:
                try:
                    self.iwtd.remove(sock)
                except ValueError:
                    pass
                try:
                    self.initial_iwtd.remove(sock)
                except ValueError:
                    pass
                sock.close()
                setattr(self, name, None)
        self.transport.close_udp()

    def udp_over_udp_decoder(self, udpdata):
        if len(udpdata) > 3 and 0x80 <= udpdata[0] < 0x90:
            data = self.dynamic_decompress(udpdata)
            if data:
                self.pending_udp_data = data

    def processkeys(self):
        keyevents = self.dpy.keyevents()
        if keyevents:
            now = time.time()
            pending = {}
            controlkey = getattr(self.dpy, 'controlkey', None)
            for keysym, event in keyevents:
                what = controlkey and controlkey(keysym)
                if what:
                    # the client's own keys (volume...): every press counts
                    if event == KeyPressed:
                        self.control(what)
                    continue
                pending[keysym] = event
            for keysym, event in list(pending.items()):
                code = self.keycodes.get((keysym, event))
                if code and self.playing.get(code[0]) == 'l':
                    if (code == self.last_key_event[0] and
                        now - self.last_key_event[1] < 0.77):
                        continue   # don't send too much events for auto-repeat
                    self.last_key_event = code, now
                    self.transport.sendall_tcp(code[1])
                elif self.keydefinition:
                    self.define_key(keysym)
        pointermotion = self.dpy.pointermotion()
        if pointermotion:
            x, y = pointermotion
            self.settaskbar(y >= self.height - 2*self.TASKBAR_HEIGHT)
        mouseevents = self.dpy.mouseevents()
        if mouseevents:
            self.settaskbar(1)
            self.keydefinition = None
            for clic in mouseevents:
                clic_id = self.clic_taskbar(clic)
                if clic_id is not None:
                    if self.playing.get(clic_id) == 'l':
                        self.transport.sendall_tcp(message(CMSG_REMOVE_PLAYER, clic_id))
                    else:
                        self.keydefinition = clic_id, {}
        if self.taskbartimeout is not None and time.time() > self.taskbartimeout:
            self.settaskbar(0)

    def settaskbar(self, nmode):
        self.taskbartimeout = None
        if self.taskbarfree:
            self.taskbarmode = (nmode or
                                'l' not in list(self.playing.values()) or
                                (self.keydefinition is not None))
            if nmode:
                self.taskbartimeout = time.time() + 5.0
            if hasattr(self.dpy, 'settaskbar'):
                self.dpy.settaskbar(self.taskbarmode)

    def define_key(self, keysym):
        clic_id, df = self.keydefinition
        if keysym in list(df.values()):
            return
        df[self.nextkeyname()] = keysym
        if self.nextkeyname() is not None:
            return
        self.keydefinition = None
        self.transport.sendall_tcp(message(CMSG_ADD_PLAYER, clic_id))
        for keyname, (num, icons) in list(self.keys.items()):
            if keyname[:1] == '-':
                event = KeyReleased
                keyname = keyname[1:]
            else:
                event = KeyPressed
            if keyname in df:
                keysym = df[keyname]
                self.keycodes[keysym, event] = \
                                      clic_id, message(CMSG_KEY, clic_id, num)

    def msg_unknown(self, *rest):
        print("?", file=sys.stderr)

    def msg_player_join(self, id, local, *rest):
        if local:
            self.playing[id] = 'l'
            self.settaskbar(0)
            self.checkcfgfile(1)
        else:
            self.playing[id] = 1

    def msg_player_kill(self, id, *rest):
        self.playing[id] = 0
        for key, (pid, msg) in list(self.keycodes.items()):
            if pid == id:
                del self.keycodes[key]

    def msg_broadcast_port(self, port):
        if self.pending_udp_data is not None:
            return
        if self.udpsock2 is not None:
            try:
                self.iwtd.remove(self.udpsock2)
            except ValueError:
                pass
            try:
                self.initial_iwtd.remove(self.udpsock2)
            except ValueError:
                pass
            self.udpsock2.close()
            self.udpsock2 = None
            self.accepted_broadcast = 0
        try:
            self.udpsock2 = socket(AF_INET, SOCK_DGRAM)
            self.udpsock2.bind(('', port))
            self.udpsock2.setsockopt(SOL_SOCKET, SO_BROADCAST, 1)
        except error as e:
            print("Cannot listen on the broadcast port %d" % port, str(e))
            self.udpsock2 = None
        else:
            self.iwtd.append(self.udpsock2)
            self.initial_iwtd.append(self.udpsock2)

    def msg_def_playfield(self, width, height, backcolor=None,
                          gameident=None, *rest):
        #if self.snd is not None:
        #    self.snd.close()
        if self.dpy is not None:
            # clear all pixmaps
            for ico in list(self.icons.values()):
                ico.clear()
            self.pixmaps.clear()
            self.pixmapsizes.clear()
            self.dpy.close()
            del self.sprites[:]
        self.width = width
        self.height = height
        if gameident:
            self.gameident = gameident.decode('utf-8', 'replace')
        self.dpy = modes.open_dpy(self.screenmode, width, height, self.gameident)
        self.snd = self.snd or modes.open_snd(self.screenmode)
        if self.snd:
            self.transport.sendall_tcp(message(CMSG_ENABLE_SOUND))
        self.iwtd = self.dpy.selectlist() + self.initial_iwtd
        self.dpy.clear()   # backcolor is ignored
        self.painttimes = (time.time(), 0)
        self.overlay_pixmap = None
        self.overlay_until = 0.0
        self.transport.sendall_tcp(message(CMSG_PING))
        self.taskbarmode = 0
        self.taskbarfree = 0
        self.taskbartimeout = None
        self.keydefinition = None

    def msg_def_key(self, name, num, *icons):
        name = name.decode('utf-8')    # key names like "right", "-fire"
        self.keys[name] = num, [self.geticon(ico) for ico in icons]

    def msg_def_icon(self, bmpcode, icocode, x, y, w, h, alpha=255, *rest):
##        if h<0:
##            try:
##                bitmap, height = self.flippedbitmaps[bmpcode]
##            except KeyError:
##                bitmap, height = self.dpy.vflipppm(self.bitmaps[bmpcode])
##                self.flippedbitmaps[bmpcode] = bitmap, height
##            y = height - y
##            h = - h
##        else:
        ico = self.geticon(icocode)
        ico.bmpcode = bmpcode
        ico.rect = x, y, w, h
        ico.size = w, h
        if alpha < 255:
            ico.alpha = alpha

    def msg_def_bitmap(self, bmpcode, data, colorkey=None, *rest):
        if not isinstance(data, bytes):     # a file id, not inline data
            data = self.fileids[data]
        self.bitmaps[bmpcode] = data, colorkey

    def msg_def_sample(self, smpcode, data, *rest):
        def ready(f, self=self, smpcode=smpcode):
            if self.snd:
                self.sounds[smpcode] = self.snd.sound(f)
            f.clear()
        if isinstance(data, bytes):     # inline data, else a file id
            data = caching.inflate(data)
            f = DataChunk(None)
            f.store(0, data)
            ready(f)
        else:
            f = self.fileids[data]
            f.when_ready(ready)

    def msg_patch_file(self, fileid, position, data, lendata=None, *rest):
        if not caching.valid_range(position, len(data)):
            print('ignoring file data out of range', file=sys.stderr)
            return
        if fileid in self.fileids:
            f = self.fileids[fileid]
        else:
            f = self.fileids[fileid] = DataChunk(fileid)
        f.server_patch(position, data, lendata or len(data))

    def msg_zpatch_file(self, fileid, position, data, *rest):
        data1 = caching.inflate(data)
        self.msg_patch_file(fileid, position, data1, len(data), *rest)

    def msg_md5_file(self, fileid, filename, position, length, checksum, *rest):
        if not caching.valid_range(position, length):
            print('ignoring file data out of range', file=sys.stderr)
            return
        if fileid in self.fileids:
            f = self.fileids[fileid]
        else:
            f = self.fileids[fileid] = DataChunk(fileid)
        f.server_md5(self, filename.decode('utf-8'), position, length, checksum)

    def msg_play_music(self, loop_from, *codes):
        codes = [self.fileids[c] for c in codes]
        self.currentmusic = loop_from, codes, False
        self.update_music()

    def update_music(self):
        # start the music once all of its files are complete, fetching
        # them faster than the server streams them
        if not self.currentmusic or self.currentmusic[2]:
            return
        if not (self.snd and self.snd.has_music):
            return
        loop_from, codes, started = self.currentmusic
        for f in codes:
            f.prefetch_music(self)
        if all([f.music_complete() for f in codes]):
            self.currentmusic = loop_from, codes, True
            self.snd.play_musics(codes, loop_from)

    def msg_fadeout(self, time, *rest):
        if self.snd:
            self.snd.fadeout(time)

    def msg_player_icon(self, pid, icocode, *rest):
        self.playericons[pid] = self.geticon(icocode)

    def checkcfgfile(self, force=0):
        if self.trackcfgfile:
            try:
                st = os.stat(self.trackcfgfile)
            except OSError:
                pass
            else:
                if force or (st.st_mtime != self.trackcfgmtime):
                    self.trackcfgmtime = st.st_mtime
                    try:
                        f = open(self.trackcfgfile, 'r')
                        data = f.read().strip()
                        f.close()
                        d = ast.literal_eval(data or '{}')
                    except:
                        print('Invalid config file format', file=sys.stderr)
                    else:
                        d = d.get(gethostname(), {})
                        namemsg = b''
                        for id, local in list(self.playing.items()):
                            keyid = 'player%d' % id
                            if local == 'l' and keyid in d:
                                namemsg = namemsg + message(
                                    CMSG_PLAYER_NAME, id, d[keyid].encode('utf-8'))
                        if namemsg:
                            self.transport.sendall_tcp(namemsg)

    def msg_ping(self, *rest):
        self.transport.sendall_tcp(message(CMSG_PONG, *rest))
        self.checkcfgfile()
        if rest and self.udpsock_low is not None:
            udpkbytes = rest[0]
            if not udpkbytes:
                return
            # the bytes sent, as kbytes and the bytes left over (whole
            # kbytes only from an older server)
            if len(rest) > 1:
                total = (udpkbytes << 10) | rest[1]
            else:
                total = udpkbytes << 10
            window = self.udpwindow
            window.append((total, self.udpbytecounter))
            self.udppings += 1
            if self.udppings >= UDP_WINDOW[0]:
                keep = UDP_WINDOW[min(self.udppings - UDP_WINDOW[0],
                                      len(UDP_WINDOW) - 1)]
                del window[:-keep-1]
            sent = window[-1][0] - window[0][0]
            received = window[-1][1] - window[0][1]
            lastsent = window[-1][0] - window[-2][0]
            lastreceived = window[-1][1] - window[-2][1]
            recovered = (lastsent > 0 and
                         lastreceived >= lastsent * UDP_RECOVERED_RATIO)
            if lastsent <= 0 and received:
                pass        # nothing new sent: says nothing, unless
                            # nothing came in at all (as when the server
                            # cannot send the frames)
            elif sent * UDP_EXPECTED_RATIO > received and not recovered:
                # too many packets were dropped (including, maybe, all of them)
                self.udpsock_low += 1
                if self.udpsock_low >= 3 and self.initlevel >= 1:
                    # third time now -- that's too much
                    print("Note: routing UDP traffic over TCP", end=' ')
                    print("(%d%% packet loss)" % int(100*(1.0-received/sent)))
                    self.start_udp_over_tcp()
                    self.transport.sendall_tcp(message(CMSG_UDP_PORT, MSG_INLINE_FRAME))
            else:
                # enough packets received
                self.udpsock_low = 0

    def msg_pong(self, *rest):
        if self.initlevel == 0:
            self.startplaying()
            self.initlevel = 1
        elif self.initlevel == 1:
            if self.snd and self.snd.has_music:
                self.transport.sendall_tcp(message(CMSG_ENABLE_MUSIC, 2))
            self.initlevel = 2
        if not self.taskbarfree and not self.taskbarmode:
            self.taskbarfree = 1
            self.settaskbar(1)

    def msg_inline_frame(self, data, *rest):
        if self.pending_udp_data is not None:
            try:
                self.pending_udp_data = self.udp_over_tcp_decompress(data)
            except zlib.error:
                self.pending_udp_data = b''    # a lost frame
    
    MESSAGES = {
        MSG_BROADCAST_PORT:msg_broadcast_port,
        MSG_DEF_PLAYFIELD: msg_def_playfield,
        MSG_DEF_KEY      : msg_def_key,
        MSG_DEF_ICON     : msg_def_icon,
        MSG_DEF_BITMAP   : msg_def_bitmap,
        MSG_DEF_SAMPLE   : msg_def_sample,
        MSG_PLAY_MUSIC   : msg_play_music,
        MSG_FADEOUT      : msg_fadeout,
        MSG_PLAYER_JOIN  : msg_player_join,
        MSG_PLAYER_KILL  : msg_player_kill,
        MSG_PLAYER_ICON  : msg_player_icon,
        MSG_PING         : msg_ping,
        MSG_PONG         : msg_pong,
        MSG_INLINE_FRAME : msg_inline_frame,
        MSG_PATCH_FILE   : msg_patch_file,
        MSG_ZPATCH_FILE  : msg_zpatch_file,
        MSG_MD5_FILE     : msg_md5_file,
        MSG_UDP_TOKEN    : msg_udp_token,
##        MSG_LOAD_PREFIX  : msg_load_prefix,
        }


def run(s, sockaddr, *args, **kw):
    try:
        import psyco
    except ImportError:
        pass
    else:
        psyco.bind(Playfield.update_sprites)
    Playfield(s, sockaddr).run(*args, **kw)
