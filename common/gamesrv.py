
from socket import *
from select import select
from struct import pack, unpack
import zlib, os, random, struct, sys
from hashlib import md5
from time import time, ctime, monotonic
from msgstruct import *
from errno import EWOULDBLOCK
from transport import gettransport, UdpEndpoint


SERVER_TIMEOUT = 7200   # 2 hours without any connection or port activity


def protofilepath(filename):
  dirpath = filename
  path = []
  while dirpath:
    dirpath, component = os.path.split(dirpath)
    assert component, "invalid file path %r" % (filename,)
    path.insert(0, component)
  path.insert(0, game.FnBasePath)
  return '/'.join(path).encode('utf-8')   # sent in MSG_MD5_FILE


class Icon:
  count = 0

  def __init__(self, bitmap, code, x,y,w,h, alpha=255):
    self.w = w
    self.h = h
    self.origin = (bitmap, x, y)
    self.code = code
    if alpha == 255:
      self.msgdef = message(MSG_DEF_ICON, bitmap.code, code, x,y,w,h)
    else:
      self.msgdef = message(MSG_DEF_ICON, bitmap.code, code, x,y,w,h, alpha)
    framemsgappend(self.msgdef)

  def getimage(self):
    import pixmap
    bitmap, x, y = self.origin
    image = pixmap.decodepixmap(bitmap.read())
    return pixmap.cropimage(image, (x, y, self.w, self.h))

  def getorigin(self):
    bitmap, x, y = self.origin
    return bitmap, (x, y, self.w, self.h)


class DataChunk:
  
  def __init__(self):
    for c in clients:
      if c.initialized == 2:
        self.defall(c)
    if recording and game:
      self.defall(recording)

  def read(self, slice=None):
    f = open(self.filename, "rb")
    data = f.read()
    f.close()
    if slice:
      start, length = slice
      data = data[start:start+length]
    return data

  def defall(self, client):
    if client.proto == 1 or not self.filename:
      # protocol 1
      try:
        msgdef = self.msgdef
      except AttributeError:
        data = zlib.compress(self.read())
        msgdef = self.msgdef = self.getmsgdef(data)
    else:
      # protocol >= 2
      try:
        msgdef = self.sendmsgdef
      except AttributeError:
        fileid = len(filereaders)
        filereaders[fileid] = self.read
        data = self.read()
        msgdef = self.sendmsgdef = (self.getmd5def(fileid, data) +
                                    self.getmsgdef(fileid))
    client.msgl.append(msgdef)

  def getmd5def(self, fileid, data, offset=0):
    checksum = md5(data).digest()
    return message(MSG_MD5_FILE, fileid, protofilepath(self.filename),
                   offset, len(data), checksum)


class Bitmap(DataChunk):

  def __init__(self, code, filename, colorkey=None):
    self.code = code
    self.filename = filename
    self.icons = {}
    self.colorkey = colorkey
    DataChunk.__init__(self)

  def geticon(self, x,y,w,h, alpha=255):
    rect = (x,y,w,h)
    try:
      return self.icons[rect]
    except:
      ico = Icon(self, Icon.count, x,y,w,h, alpha)
      Icon.count += 1
      self.icons[rect] = ico
      return ico

  def geticonlist(self, w, h, count):
    return list(map(lambda i, fn=self.geticon, w=w, h=h: fn(i*w, 0, w, h), list(range(count))))

  def getmsgdef(self, data):
    if self.colorkey is not None:
      return message(MSG_DEF_BITMAP, self.code, data, self.colorkey)
    else:
      return message(MSG_DEF_BITMAP, self.code, data)

  def defall(self, client):
    DataChunk.defall(self, client)
    for i in list(self.icons.values()):
      client.msgl.append(i.msgdef)


class MemoryBitmap(Bitmap):
  
  def __init__(self, code, data, colorkey=None):
    self.data = data
    Bitmap.__init__(self, code, None, colorkey)

  def read(self, slice=None):
    data = self.data
    if slice:
      start, length = slice
      data = data[start:start+length]
    return data


class Sample(DataChunk):

  def __init__(self, code, filename, freqfactor=1, path=None):
    self.code = code
    self.filename = filename       # the name clients know the file by
    self.path = path or filename   # where the server reads it
    self.freqfactor = freqfactor
    DataChunk.__init__(self)

  def defall(self, client):
    if client.has_sound > 0:
      DataChunk.defall(self, client)

  def getmsgdef(self, data):
    return message(MSG_DEF_SAMPLE, self.code, data)

  def read(self, slice=None):
    f = open(self.path, "rb")
    data = f.read()
    f.close()
    if self.freqfactor != 1:
      freq, = unpack("<i", data[24:28])
      freq = int(freq * self.freqfactor)
      data = data[:24] + pack("<i", freq) + data[28:]
    if slice:
      start, length = slice
      data = data[start:start+length]
    return data

  def getmd5def(self, fileid, data):
    if self.freqfactor == 1:
      return DataChunk.getmd5def(self, fileid, data)
    else:
      datahead = data[:28]
      datatail = data[28:]
      return (message(MSG_PATCH_FILE, fileid, 0, datahead) +
              DataChunk.getmd5def(self, fileid, datatail, offset=28))

  def play(self, lvolume=1.0, rvolume=None, pad=0.5, singleclient=None):
    if sounds_muted:
      return    # e.g. while the game recomputes the past (timeline.py)
    if rvolume is None:
      rvolume = lvolume
    lvolume *= 2.0*(1.0-pad)
    rvolume *= 2.0*pad
    if lvolume < 0.0:
      lvolume = 0.0
    elif lvolume > 1.0:
      lvolume = 1.0
    if rvolume < 0.0:
      rvolume = 0.0
    elif rvolume > 1.0:
      rvolume = 1.0
    message = pack("!hBBh", self.code, int(lvolume*255.0),
                                       int(rvolume*255.0), -1)
    if singleclient is None:
      clist = clients[:]
    else:
      clist = [singleclient]
    for c in clist:
      if c.has_sound:
        c.sounds.setdefault(message, 4)


class Music(DataChunk):

  def __init__(self, filename, filerate=44100, path=None):
    self.filename = filename
    self.filerate = filerate
    self.f = open(path or filename, 'rb')
    self.f.seek(0, 2)
    filesize = self.f.tell()
    self.endpos = max(self.filerate, filesize - self.filerate)
    self.fileid = len(filereaders)
    filereaders[self.fileid] = self.read
    self.md5msgs = {}
    DataChunk.__init__(self)

  def read(self, xxx_todo_changeme):
    (start, length) = xxx_todo_changeme
    self.f.seek(start)
    return self.f.read(length)

  def msgblock(self, position, limited=1):
    blocksize = self.filerate
    if limited and position+blocksize > self.endpos:
      blocksize = self.endpos-position
      if blocksize <= 0:
        return b''
    #self.f.seek(position)
    #return message(MSG_DEF_MUSIC, self.code, position, self.f.read(blocksize))
    try:
      msg = self.md5msgs[position]
    except KeyError:
      data = self.read((position, blocksize))
      checksum = md5(data).digest()
      msg = message(MSG_MD5_FILE, self.fileid, protofilepath(self.filename),
                    position, blocksize, checksum)
      self.md5msgs[position] = msg
    return msg

  def clientsend(self, clientpos):
    msg = self.msgblock(clientpos)
    #print 'clientsend:', self.code, len(msg), clientpos
    if msg:
      return [msg], clientpos + self.filerate
    else:
      return [], None

  def initialsend(self, c):
    return [self.msgblock(0), self.msgblock(self.endpos, 0)], self.filerate

  def defall(self, client):
    pass


def clearsprites():
  # the sprites are gone from the screen: mark them so, so that a later
  # kill() of one of them does nothing
  for s in list(sprites_by_n.values()):
    s.alive = 0
  sprites_by_n.clear()
  sprites[:] = [b'']

def compactsprites(insert_new=None, insert_before=None):
  global sprites, sprites_by_n
  if insert_before is not None:
    if insert_new.alive:
      insert_before = insert_before.alive
    else:
      insert_before = None
  newsprites = [b'']
  newd = {}
  l = list(sprites_by_n.items())
  l.sort()
  for n, s in l:
    if n == insert_before:
      prevn = insert_new.alive
      newn = insert_new.alive = len(newsprites)
      newsprites.append(sprites[prevn])
      newd[newn] = insert_new
      l.remove((prevn, insert_new))
    newn = s.alive = len(newsprites)
    newsprites.append(sprites[n])
    newd[newn] = s
  sprites = newsprites
  sprites_by_n = newd


class Sprite:

##  try:
##    import psyco.classes
##  except ImportError:
##    pass
##  else:
##    __slots__ = ['x', 'y', 'ico', 'alive']
##    __metaclass__ = psyco.classes.psymetaclass

  def __init__(self, ico, x,y):
    self.x = x
    self.y = y
    self.ico = ico
    self.alive = len(sprites)
    if (-ico.w < x < game.width and
        -ico.h < y < game.height):
      sprites.append(pack("!hhh", x, y, ico.code))
    else:
      sprites.append(b'')  # starts off-screen
    sprites_by_n[self.alive] = self

  def move(self, x,y, ico=None):
    self.x = x
    self.y = y
    if ico is not None:
      self.ico = ico
    sprites[self.alive] = pack("!hhh", x, y, self.ico.code)

  def setdisplaypos(self, x, y):
    # special use only (self.x,y are not updated)
    s = sprites[self.alive]
    if len(s) == 6:
      sprites[self.alive] = pack("!hh", x, y) + s[4:]

  def setdisplayicon(self, ico):
    # special use only (self.ico is not updated)
    s = sprites[self.alive]
    if len(s) == 6:
      sprites[self.alive] = s[:4] + pack("!h", ico.code)

  #sizeof_displaypos = struct.calcsize("!hh")
  def getdisplaypos(self):
    # special use only (normally, read self.x,y,ico directly)
    s = sprites[self.alive]
    if self.alive and len(s) == 6:
      return unpack("!hh", s[:4])
    else:
      return None, None

  def step(self, dx,dy):
    x = self.x = self.x + dx
    y = self.y = self.y + dy
    sprites[self.alive] = pack("!hhh", x, y, self.ico.code)

  def seticon(self, ico):
    self.ico = ico
    sprites[self.alive] = pack("!hhh", self.x, self.y, ico.code)

  def hide(self):
    sprites[self.alive] = b''

  def kill(self):
    if self.alive:
      del sprites_by_n[self.alive]
      sprites[self.alive] = b''
      self.alive = 0

  def prefix(self, n, m=0):
    pass #sprites[self.alive] = pack("!hhh", n, m, 32767) + sprites[self.alive]

  def to_front(self):
    if self.alive and self.alive < len(sprites)-1:
      self._force_to_front()

  def _force_to_front(self):
    info = sprites[self.alive]
    sprites[self.alive] = b''
    del sprites_by_n[self.alive]
    self.alive = len(sprites)
    sprites_by_n[self.alive] = self
    sprites.append(info)

  def to_back(self, limit=None):
    assert self is not limit
    if limit:
      n1 = limit.alive + 1
    else:
      n1 = 1
    if self.alive > n1:
      if n1 in sprites_by_n:
        keys = list(sprites_by_n.keys())
        keys.remove(self.alive)
        keys.sort()
        keys = keys[keys.index(n1):]
        reinsert = [sprites_by_n[n] for n in keys]
        for s1 in reinsert:
          s1._force_to_front()
        assert n1 not in sprites_by_n
      info = sprites[self.alive]
      sprites[self.alive] = b''
      del sprites_by_n[self.alive]
      self.alive = n1
      sprites_by_n[n1] = self
      sprites[n1] = info

  def __repr__(self):
    if self.alive:
      return "<sprite %d at %d,%d>" % (self.alive, self.x, self.y)
    else:
      return "<killed sprite>"


class Player:
  standardplayericon = None

  def playerjoin(self):
    pass

  def playerleaves(self):
    pass

  def _playerleaves(self):
    if self.isplaying():
      self._client.killplayer(self)
      del self._client
    self.playerleaves()

  def isplaying(self):
    return hasattr(self, "_client")


class Client:
  SEND_BOUND_PER_FRAME = 0x6000   # bytes
  MAX_PING_DELAY       = 2.4      # seconds
  # the ping when no frame can be sent: the largest the message holds,
  # the same on every architecture (sys.maxsize is 2**31-1 on 32-bit)
  NEVER_SENT = (0x7FFFFFFF << 10) | 1023

  def __init__(self, conn, addr):
    # 'conn' is a Transport (see transport.py) or a connected socket
    self.transport = gettransport(conn, endpoint=findsocket('UDP'))
    self.addr = addr
    self.sendframe = None     # sends one frame, returns the byte count
    self.udpsockcounter = 0
    self.initialdata = MSG_WELCOME
    self.initialized = 0
    self.msgl = [message(MSG_PING)]
    self.buf = b""
    self.players = { }
    self.sounds = None
    self.has_sound = 0
    self.has_music = 0
    self.musicpos = { }
    self.musiclist = [0]
    self.proto = 1
    self.dyncompress = None
    self.udp_token = None
    self.udp_trial = None       # [until, port, bytes sent], see udp_trial_start
    self.how = None           # how it connected (see newclient())
    self.logged = False       # 'connected' is logged with its first data
    addsocket('CLIENT', self.transport, self.input_handler)
    clients.append(self)
    self.send_buffer(self.initialdata)

  def opengame(self, game):
    if self.initialized == 0:
      self.initialdata += (game.FnDesc + '\n').encode('utf-8')
      self.initialized = 1
    if self.initialized == 1:
      self.initialdata += game.deffieldmsg()
    else:
      self.msgl.append(game.deffieldmsg())
    #self.activity = time()
    self.last_ping = monotonic()
    self.ping_delay = 0.6
    for c in clients:
      for id in list(c.players.keys()):
        self.msgl.append(message(MSG_PLAYER_JOIN, id, c is self))

  def emit(self, udpdata):
    # a stream over UDP (see socketoverudp.py) does not notice by itself
    # that its peer is gone
    check_silence = getattr(self.transport, 'check_silence', None)
    if check_silence is not None:
      try:
        check_silence()
      except error as e:
        self.disconnect(e, 'emit')
        return
    if self.initialdata:
      self.send_buffer(self.initialdata)
    elif self.initialized == 2:
      buffer = b''.join(self.msgl)
      if buffer:
        self.send_buffer(buffer)
      if self.sendframe is not None:
        if self.sounds:
          udpdata = b''.join(list(self.sounds.keys()) + [udpdata])
          for key, value in list(self.sounds.items()):
            if value:
              self.sounds[key] = value-1
            else:
              del self.sounds[key]
        if self.dyncompress is not None:
          udpdatas = self.dynamic_compress(udpdata)
        else:
          udpdatas = [udpdata]
        for udpdata in udpdatas:
          try:
            self.udpsockcounter += self.sendframe(udpdata)
          except error as e:
            # a frame that cannot go now is dropped: the next one
            # replaces it
            print('frame for %s:%d dropped: %s'
                  % (tuple(self.addr[:2]) + (e,)), file=sys.stderr)
        if self.udp_trial is not None:
          self.udp_trial_frame(udpdata)
      if self.has_music > 1 and NOW >= self.musicstreamer:
        self.musicstreamer += 0.99
        self.sendmusicdata()
      # a ping once the first kbyte of frames is sent, then 0.8 s later,
      # 0.2 s more each time, up to 2.4 s, with the bytes of frames sent
      # to this client as kbytes and the bytes left over (see msg_ping()
      # in pclient.py)
      if not self.msgl and abs(NOW - self.last_ping) > self.ping_delay:
        if self.udpsockcounter >= 1024:
          # (the counter is NEVER_SENT when the frames cannot be sent)
          self.msgl.append(message(MSG_PING,
                                   min(self.udpsockcounter>>10, 0x7FFFFFFF),
                                   self.udpsockcounter & 1023))
        else:
          return
        self.last_ping = NOW
        self.ping_delay = min(self.ping_delay + 0.2, self.MAX_PING_DELAY)

  def setup_dyncompress(self):
    def dyncompress():
      # See comments in pclient.Playfield.dynamic_decompress().
      threads = []
      for t in range(3):
        co = zlib.compressobj(6)
        threads.append((bytes([0x88 + t, t]), co))
      frame = 0
      globalsync = 0

      while 1:
        # write three normal packets, one on each thread
        for t in range(3):
          head, co = threads.pop(0)
          yield head + bytes([frame]), co
          threads.append((bytes([head[0] & 0x87, frame]), co))
          yield None, None
          frame = (frame + 1) & 0xFF

        # sync frame, write two packets (on two threads)
        # and restart compression at the current frame for these threads
        head, co = threads.pop(0)
        yield head + bytes([frame]), co
        co1 = zlib.compressobj(6)
        co2 = zlib.compressobj(6)
        globalsync += 1
        if globalsync == 4:
          # next on this thread will be a global sync packet
          nextframe = (frame + 2) & 0xFF
          globalsync = 0
        else:
          # next of this thread will be a local sync packet
          yield None, co1
          nextframe = frame
        threads.append((bytes([head[0] | 8, nextframe]), co1))

        # 2nd packet of the current frame
        head, co = threads.pop(0)
        yield head + bytes([frame]), co
        yield None, co2
        threads.append((bytes([head[0] | 8, frame]), co2))
        
        yield None, None
        frame = (frame + 1) & 0xFF
    
    self.dyncompress = dyncompress()

  def dynamic_compress(self, framedata):
    result = []
    for head, co in self.dyncompress:
      if not co:
        return result
      data = [head, co.compress(framedata), co.flush(zlib.Z_SYNC_FLUSH)]
      if head:
        result.append(b''.join(data))

  def send_can_mix(self):
    return not self.msgl and self.transport is not None

  def send_buffer(self, buffer):
    try:
      count = self.transport.send_tcp(buffer[:self.SEND_BOUND_PER_FRAME])
    except error as e:
      if e.args[0] != EWOULDBLOCK:
        self.msgl = []
        self.initialdata = b""
        self.disconnect(e, 'emit')
        return
    else:
      #g = open('log', 'ab'); g.write(buffer[:count]); g.close()
      buffer = buffer[count:]
      #self.activity = NOW
    if self.initialdata:
      self.initialdata = buffer
    elif buffer:
      self.msgl = [buffer]
    else:
      self.msgl = []

  def receive(self, data):
    #print "receive:", `data`
    try:
      data = self.buf + data
      while data:
        values, data = decodemessage(data)
        if not values:
          break  # incomplete message
        fn = self.MESSAGES.get(values[0])
        if fn:
          fn(self, *values[1:])
        else:
          print("unknown message from %s:%d:" % self.addr[:2], values)
      self.buf = data
    except Exception:
      # any message that we cannot take: only this client goes
      import traceback
      traceback.print_exc()
      try:
        self.transport.send_tcp(b'\n\n<h1>Protocol Error</h1>\n')
        hs = findsocket('HTTP')
        if hs is not None:
          url = 'http://%s:%s' % (HOSTNAME, displaysockport(hs))
          self.transport.send_tcp(('''
If you meant to point your web browser to this server,
then use the following address:

<a href="%s">%s</a>
''' % (url, url)).encode('utf-8'))
      except error:
        pass
      self.disconnect('protocol error', 'receive')

  def input_handler(self):
    try:
      data = self.transport.recv_tcp(2048)
    except error as e:
      self.disconnect(e, "socket.recv")
    else:
      if data:
        #self.activity = NOW
        if not self.logged:
          # only now: a way of a join that another one won is closed by
          # the client before it sends anything
          self.log('connected: %s' % self.how)
          self.logged = True
        self.receive(data)
      elif self.transport.at_eof():
        self.disconnect('end of data', 'socket.recv')

  def disconnect(self, err=None, infn=None):
    removesocket('CLIENT', self.transport)
    if err:
      extra = ": " + str(err)
    else:
      extra = ""
    if infn:
      extra += " in " + infn
    if self.logged:
      self.log('disconnected' + extra)
    for p in list(self.players.values()):
      p._playerleaves()
    clients.remove(self)
    udp_tokens.pop(self.udp_token, None)
    self.sendframe = None
    try:
      self.transport.close()
    except:
      pass
    self.transport = None
    if not clients and game is not None:
      game.FnDisconnected()

  def killplayer(self, player):
    for id, p in list(self.players.items()):
      if p is player:
        framemsgappend(message(MSG_PLAYER_KILL, id))
        del self.players[id]
        if game:
          game.updateplayers()

  def joinplayer(self, id, *rest):
    if id in self.players:
      print("Note: player %d of %s:%d is already playing" % ((id,) + self.addr[:2]))
      return
    if game is None:
      return   # refusing new player before the game starts
    p = game.FnPlayers()[id]
    if p is None:
      print("Too many players. New player %d of %s:%d refused." % ((id,) + self.addr[:2]))
      self.msgl.append(message(MSG_PLAYER_KILL, id))
    elif p.isplaying():
      print("Note: player %d of %s:%d is already played by another client" % ((id,) + self.addr[:2]))
    else:
      print("New player %d of %s:%d" % ((id,) + self.addr[:2]))
      p._client = self
      p.playerjoin()
      p.setplayername('')
      self.players[id] = p
      game.updateplayers()
      for c in clients:
        c.msgl.append(message(MSG_PLAYER_JOIN, id, c is self))

  def remove_player(self, id, *rest):
    try:
      p = self.players[id]
    except KeyError:
      print("Note: player %d of %s:%d is not playing" % ((id,) + self.addr[:2]))
    else:
      p._playerleaves()

  def set_player_name(self, id, name, *rest):
    p = game.FnPlayers()[id]
    p.setplayername(name.decode('utf-8', 'replace'))

  def udp_trial_start(self, port, *rest):
    # The frames go in the TCP stream, after too much loss over UDP: for
    # UDP_TRIAL_TIME they go over UDP to 'port' too, then the client is
    # told the bytes sent (MSG_UDP_TRIAL), and it asks for the frames
    # over UDP again if enough came in.
    endpoint = getattr(self.transport, 'endpoint', None)
    if (endpoint is None or not isinstance(port, int) or
        not 0 < port < 65536):
      self.msgl.append(message(MSG_UDP_TRIAL, 0))   # no trial
      return
    # the client's token (see udp_datagram()) says where they go
    self.transport.learned_udppeer = None
    self.udp_trial = [NOW + UDP_TRIAL_TIME, port, 0]

  def udp_trial_frame(self, udpdata):
    until, port, sent = self.udp_trial
    if NOW >= until:
      self.msgl.append(message(MSG_UDP_TRIAL, sent))
      self.udp_trial = None
      return
    dest = (self.transport.learned_udppeer or
            (self.transport.getpeername()[0], port))
    try:
      self.udp_trial[2] += self.transport.endpoint.sendto(udpdata, dest)
    except error:
      pass

  def set_udp_port(self, port, *rest):
    # (an older client may send a host too: the frames go to its address)
    if port == MSG_INLINE_FRAME or port == 0:
      # client requests data in-line on the TCP stream
      self.dyncompress = None
      self.transport.close_udp()
      import udpovertcp
      self.sendframe = udpovertcp.SocketMarshaller(self.transport, self).send
      self.log('frames: in the TCP stream')
    else:
      try:
        self.transport.open_udp(port)
      except error as e:
        self.log('frames: none, cannot send to UDP port %d: %s' % (port, e))
        self.sendframe = None
        self.udpsockcounter = self.NEVER_SENT
      else:
        self.sendframe = self.transport.send_udp
        if self.proto >= 3:
          self.setup_dyncompress()
        else:
          self.dyncompress = None
        if self.transport.udp_kind == 'udp-over-udp':
          self.log('frames: in the stream over UDP')
        else:
          dest = getattr(self.transport, 'udppeer', None) or (None, port)
          if dest[0] in (None, self.addr[0]):
            self.log('frames: over UDP to port %d' % dest[1])
          else:
            self.log('frames: over UDP to %s:%d' % dest)

  def enable_sound(self, sound_mode=1, *rest):
    if sound_mode != self.has_sound:
      self.sounds = {}
      self.has_sound = sound_mode
      if self.has_sound > 0:
        for snd in list(samples.values()):
          snd.defall(self)
      #self.log('enable_sound %s' % sound_mode)

  def enable_music(self, mode, *rest):
    if mode != self.has_music:
      self.has_music = mode
      self.startmusic()
      #self.log('enable_music')

  def startmusic(self):
    if self.has_music:
      self.musicstreamer = monotonic()
      for cde in currentmusics[1:]:
        if cde not in self.musicpos:
          msgl, self.musicpos[cde] = music_by_id[cde].initialsend(self)
          self.msgl += msgl
      if self.has_music > 1:
        self.musiclist = currentmusics[:]
        self.sendmusicdata()
        self.msgl.append(message(MSG_PLAY_MUSIC, *currentmusics))

  def sendmusicdata(self):
    for cde in self.musiclist[1:]:
      if self.musicpos[cde] is not None:
        msgl, self.musicpos[cde] = music_by_id[cde].clientsend(self.musicpos[cde])
        self.msgl += msgl
        return

  def ping(self, *rest):
    if self.initialized < 2:
      # send all current bitmap data
      self.initialized = 2
      for b in list(bitmaps.values()):
        b.defall(self)
      self.finishinit(game)
      for id, p in list(game.FnPlayers().items()):
        if p.standardplayericon is not None:
          self.msgl.append(message(MSG_PLAYER_ICON, id, p.standardplayericon.code))
    self.msgl.append(message(MSG_PONG, *rest))

  def finishinit(self, game):
    pass

  def pong(self, *rest):
    pass

  def log(self, message):
    print('%s:%d' % self.addr[:2], message)

  def hello(self, version, *rest):
    self.proto = version
    if version >= 4 and rest:
      # the secret of its join through the meta-server: its other ways
      # stop (see JoinWays in metaserver/metaclient.py)
      for fn in joined_hooks:
        fn(rest[0])
    if version >= 4:
      self.msgl.append(message(MSG_HELLO, PROTOCOL_VERSION))
    endpoint = getattr(self.transport, 'endpoint', None)
    if version >= 4 and endpoint is not None and self.udp_token is None:
      # the client sends this token to our UDP port, and we learn from
      # where: its NAT lets in the frames from there (see udp_datagram)
      self.udp_token = os.urandom(4)
      udp_tokens[self.udp_token] = self
      self.msgl.append(message(MSG_UDP_TOKEN, endpoint.getsockname()[1],
                               self.udp_token))

  def md5_data_request(self, fileid, position, size, *rest):
    data = filereaders[fileid]((position, size))
    data = zlib.compress(data)
    self.msgl.append(message(MSG_ZPATCH_FILE, fileid, position, data))

##  def def_file(self, filename, md5sum):
##    fnp = []
##    while filename:
##      filename, tail = os.path.split(filename)
##      fnp.insert(0, tail)
##    if fnp[:len(FnBasePath)] == FnBasePath:
##      filename = os.path.join(*fnp[len(FnBasePath):])
##      self.known_files[filename] = md5sum

  MESSAGES = {
    CMSG_HELLO        : hello,
    CMSG_ADD_PLAYER   : joinplayer,
    CMSG_REMOVE_PLAYER: remove_player,
    CMSG_UDP_PORT     : set_udp_port,
    CMSG_ENABLE_SOUND : enable_sound,
    CMSG_ENABLE_MUSIC : enable_music,
    CMSG_PING         : ping,
    CMSG_PONG         : pong,
    CMSG_DATA_REQUEST : md5_data_request,
    CMSG_PLAYER_NAME  : set_player_name,
    CMSG_UDP_TRIAL    : udp_trial_start,
##    CMSG_DEF_FILE     : def_file,
    }


class SimpleClient(Client):

  def finishinit(self, game):
    num = 0
    for keyname, icolist, fn in game.FnKeys:
      self.msgl.append(message(MSG_DEF_KEY, keyname.encode('utf-8'), num,
                               *[ico.code for ico in icolist]))
      num += 1
  
  def cmsg_key(self, pid, keynum, *rest):
    if game is not None:
      try:
        player = self.players[pid]
        fn = game.FnKeys[keynum][2]
      except (KeyError, IndexError):
        game.FnUnknown()
      else:
        getattr(player, fn) ()

  MESSAGES = Client.MESSAGES.copy()
  MESSAGES.update({
    CMSG_KEY: cmsg_key,
    })


MAX_CLIENTS = 32
UDP_TRIAL_TIME = 5.0    # see Client.udp_trial_start()

clients = []
FnClient = SimpleClient
filereaders = {}
bitmaps = {}
memorybitmaps = {}   # {(data, colorkey): MemoryBitmap}
samples = {}
music_by_id = {}
currentmusics = [0]
sprites = [b'']
sprites_by_n = {}
recording = None
game = None
sounds_muted = 0
serversockets = {}
udp_tokens = {}         # {token: Client}
joined_hooks = []       # called with a client's join secret

def udp_datagram(data, addr):
  """A datagram on the game's UDP port."""
  if data == b'.':
    # an older client opens its NAT: if it is the only client from this
    # address, its datagrams come from 'addr'
    found = [c for c in clients
             if c.udp_token is None and c.transport is not None
             and getattr(c.transport, 'endpoint', None) is not None
             and c.transport.getpeername()[0] == addr[0]]
    if len(found) == 1:
      udp_learn(found[0], addr)
  elif data[:1] == b'.':
    for values in decodedatagram(data):
      fn = UDP_MESSAGES.get(values[0])
      if fn is not None:
        fn(addr, *values[1:])
  # anything else: reserved

def udp_learn(c, addr):
  # the client's datagrams come from 'addr', where its NAT lets in the
  # replies: send its frames there
  if c.transport is not None and c.transport.learned_udppeer != addr:
    if c.transport.udppeer not in (None, addr):
      if addr[0] == c.addr[0]:
        c.log('frames: over UDP to port %d' % addr[1])
      else:
        c.log('frames: over UDP to %s:%d' % addr)
    c.transport.learn_udp_peer(addr)

def udp_token(addr, token, *rest):
  c = udp_tokens.get(token)
  if c is not None:
    udp_learn(c, addr)

UDP_MESSAGES = {
  DMSG_TOKEN: udp_token,
  }
socketsbyrole = {}
socketports   = {}

def framemsgappend(msg):
  for c in clients:
    c.msgl.append(msg)
  if recording:
    recording.write(msg)

##def sndframemsgappend(msg):
##  for c in clients:
##    if c.has_sound:
##      c.msgl.append(msg)

def set_udp_port(port):
  hostchooser.UDP_PORT = port

def has_loop_music():
  return currentmusics[0] < len(currentmusics)-1

def finalsegment(music1, music2):
  intro1 = music1[1:1+music1[0]]
  intro2 = music2[1:1+music2[0]]
  loop1 = music1[1+music1[0]:]
  loop2 = music2[1+music2[0]:]
  return loop1 == loop2 and intro1 == intro2[len(intro2)-len(intro1):]

def set_musics(musics_intro, musics_loop, reset=1):
  # a missing music file gives None (see getmusic()): play the others
  musics_intro = [m for m in musics_intro if m is not None]
  musics_loop = [m for m in musics_loop if m is not None]
  mlist = []
  loop_from = len(musics_intro)
  mlist.append(loop_from)
  for m in musics_intro + musics_loop:
    mlist.append(m.fileid)
  reset = reset or not finalsegment(mlist, currentmusics)
  currentmusics[:] = mlist
  if reset:
    for c in clients:
      c.startmusic()

def fadeout(time=1.0):
  msg = message(MSG_FADEOUT, int(time*1000))
  for c in clients:
    if c.has_music > 1:
      c.msgl.append(msg)
      c.musiclist = [0]
  currentmusics[:] = [0]


def getbitmap(filename, colorkey=None):
  try:
    return bitmaps[filename]
  except:
    bmp = Bitmap(len(bitmaps), filename, colorkey)
    bitmaps[filename] = bmp
    return bmp

NONFREE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(
  __file__))), 'nonfree')

def soundpath(filename):
  """Where to read a sound: the same path under nonfree/ if that folder is
  installed (the original sounds, not free, see nonfree/README.md), else
  its own path (a free replacement, or the sound itself), else None."""
  rel = os.path.relpath(os.path.abspath(filename), os.path.dirname(NONFREE))
  path = os.path.join(NONFREE, rel)
  if not rel.startswith(os.pardir) and os.path.exists(path):
    return path
  if os.path.exists(filename):
    return filename
  return None

class NoSample:
  """A sound whose file is missing: playing it does nothing."""
  def play(self, *args, **kwds):
    pass

def getsample(filename, freqfactor=1):
  try:
    return samples[filename, freqfactor]
  except:
    path = soundpath(filename)
    if path is None:
      return NoSample()
    snd = Sample(len(samples), filename, freqfactor, path)
    samples[filename, freqfactor] = snd
    return snd

def getmusic(filename, filerate=44100):
  """A Music, or None if the file is missing (set_musics() skips None)."""
  try:
    return samples[filename]
  except:
    path = soundpath(filename)
    if path is None:
      return None
    mus = Music(filename, filerate, path)
    samples[filename] = mus
    music_by_id[mus.fileid] = mus
    return mus

def newbitmap(data, colorkey=None):
  key = data, colorkey
  if key not in memorybitmaps:
    bmp = MemoryBitmap(len(bitmaps), data, colorkey)
    bitmaps[bmp] = memorybitmaps[key] = bmp
  return memorybitmaps[key]


def addsocket(role, socket, handler=None, port=None):
  if port is None:
    host, port = socket.getsockname()
  if handler is not None:
    serversockets[socket] = handler
  socketsbyrole.setdefault(role, []).append(socket)
  socketports[socket] = port

def findsockets(role):
  return socketsbyrole.get(role, [])

def findsocket(role):
  l = findsockets(role)
  if l:
    return l[-1]
  else:
    return None

def removesocket(role, socket=None):
  if socket is None:
    for socket in socketsbyrole.get(role, [])[:]:
      removesocket(role, socket)
    return
  try:
    del serversockets[socket]
  except KeyError:
    pass
  try:
    socketsbyrole.get(role, []).remove(socket)
  except ValueError:
    pass
  try:
    del socketports[socket]
  except KeyError:
    pass

def opengamesockets(port):
  """The game's TCP socket, and its UDP socket (UdpEndpoint) on the same
  port number.  A fixed 'port' must be free for both, else this raises
  error.  Otherwise the first number found free for both; if none is,
  any TCP port, and None for the UDP socket."""
  if port != INADDR_ANY:
    s = socket(AF_INET, SOCK_STREAM)
    try:
      s.bind(('', port))
      s.listen(1)
    except error as e:
      s.close()
      raise error("cannot open the game port %d for TCP: %s" % (port, e))
    try:
      return s, UdpEndpoint(port)
    except error as e:
      s.close()
      raise error("cannot open the game port %d for UDP: %s" % (port, e))
  for port in [INADDR_ANY] * 5 + random.sample(range(8000, 12000), 10):
    s = socket(AF_INET, SOCK_STREAM)
    try:
      s.bind(('', port))
      s.listen(1)
    except error:
      s.close()
      continue
    try:
      return s, UdpEndpoint(s.getsockname()[1])
    except error:
      s.close()         # try another port number, free for both
  # the frames then go from a socket per client, as in v1
  s = socket(AF_INET, SOCK_STREAM)
  try:
    s.bind(('', INADDR_ANY))
    s.listen(1)
  except error as e:
    s.close()
    raise error("server cannot find a free TCP socket port: %s" % e)
  print("no port number free for both TCP and UDP: the game runs without"
        " its UDP port", file=sys.stderr)
  return s, None

def opentcpsocket(port=None):
  port = port or PORTS.get('LISTEN', INADDR_ANY)
  s = findsocket('LISTEN')
  if s is None:
    s, u = opengamesockets(port)

    def tcpsocket_handler(s=s):
      conn, addr = s.accept()
      game.newclient(conn, addr, 'direct TCP')

    addsocket('LISTEN', s, tcpsocket_handler)
    if u is not None:
      def udpsocket_handler(u=u):
        try:
          for data, addr in u.datagrams():
            udp_datagram(data, addr)
        except error as e:
          print("UDP socket error:", e, file=sys.stderr)
          removesocket('UDP', u)
          u.close()
      addsocket('UDP', u, udpsocket_handler)
  return s

def openpingsocket(only_port=None):
  only_port = only_port or PORTS.get('PING', None)
  s = findsocket('PING')
  if s is None:
    import hostchooser
    s = hostchooser.serverside_ping(only_port)
    if s is None:
      return None
    def pingsocket_handler(s=s):
      global game
      import hostchooser
      if game is not None:
        args = game.FnDesc, ('', game.address[1]), game.FnExtraDesc()
      else:
        ts = findsocket('LISTEN')
        if ts:
          address = '', displaysockport(ts)
        else:
          address = '', ''
        args = 'Not playing', address, ''
      hs = findsocket('HTTP')
      args = args + (displaysockport(hs),)
      hostchooser.answer_ping(s, *args)
    addsocket('PING', s, pingsocket_handler)
  return s

def openhttpsocket(ServerClass=None, HandlerClass=None,
                   port=None):
  port = port or PORTS.get('HTTP', None)
  s = findsocket('HTTP')
  if s is None:
    if ServerClass is None:
      from httpserver import ThreadedServer as ServerClass
    if HandlerClass is None:
      import javaserver
      from httpserver import MiniHandler as HandlerClass
    # The server listens on all interfaces: the web client of the game
    # (the Java applet) is for everybody.  The control page is not: see
    # httpserver.register().
    server_address = ('', port or 8000)
    try:
      httpd = ServerClass(server_address, HandlerClass)
    except error:
      if port is None:
        server_address = ('', INADDR_ANY)
        try:
          httpd = ServerClass(server_address, HandlerClass)
        except error as e:
          print("cannot start HTTP server", str(e), file=sys.stderr)
          return None
      else:
        raise
    s = httpd.socket
    addsocket('HTTP', s)
    import httpserver
    caller = httpserver.serve_in_threads(httpd)
    addsocket('HTTPLOOP', caller.wakesock, caller.run_pending, port=0)
  return s

def displaysockport(s):
  return socketports.get(s, 'off')


class Game:
  width     = 640
  height    = 480
  backcolor = 0x000000

  FnDesc    = "NoName"
  FnFrame   = lambda self: 1.0
  FnExcHandler=lambda self, k: 0
  FnServerInfo=lambda self, s: None
  FnPlayers = lambda self: {}
  FnKeys    = []
  FnUnknown = lambda self: None
  FnDisconnected = lambda self: None

  def __init__(self):
    global game
    import stdlog
    stdlog.timestamps()
    s = opentcpsocket()
    self.address = HOSTNAME, socketports[s]
    self.nextframe = monotonic()
    clearsprites()
    game = self
    if recording:
      for b in list(bitmaps.values()):
        b.defall(recording)
    self.pendingclients = []

  def openserver(self):
    ps = openpingsocket()
    print('%s server at %s:%d, Ping %s' % (
      self.FnDesc, self.address[0], self.address[1], displaysockport(ps)))

    hs = openhttpsocket()
    if hs:
      print('HTTP server: http://%s:%d' % (
        self.address[0], displaysockport(hs)))

    try:
      from localmsg import autonotify
    except ImportError:
      pass
    else:
      autonotify(self.FnDesc, *self.address)

    if clients:
      for c in clients:
        c.opengame(self)
    if recording:
      recording.start()
      recording.write(self.deffieldmsg())

  def deffieldmsg(self):
    return message(MSG_DEF_PLAYFIELD,
                   self.width, self.height, self.backcolor,
                   self.FnDesc.encode("utf-8"))

  def socketerrors(self, ewtd):
    for c in clients[:]:
      if c.transport in ewtd:
        ewtd.remove(c.transport)
        c.disconnect("error", "select")

  def mainstep(self):
    global NOW
    if self.pendingclients:
      self.newclient(*self.pendingclients.pop())
    NOW = monotonic()   # a clock that does not jump: frames, pings, music
    delay = self.nextframe - NOW
    if delay<=0.0:
      self.nextframe += self.FnFrame()
      self.sendudpdata()
      NOW = monotonic()
      delay = self.nextframe - NOW
      if delay<0.0:
        self.nextframe = NOW
        delay = 0.0
    return delay

  def sendudpdata(self):
    sprites[0] = b''
    udpdata = b''.join(sprites)
    for c in clients[:]:
      c.emit(udpdata)
    if recording:
      recording.udpdata(udpdata)

  def FnExtraDesc(self):
    players = 0
    for c in clients:
      players += len(c.players)
    if players == 0:
      return 'no player'
    elif players == 1:
      return 'one player'
    else:
      return '%d players' % players

  def updateplayers(self):
    pass

  def updateboard(self):
    pass

  def newclient(self, conn, addr, how):
    if len(clients)==MAX_CLIENTS:
      print("Too many connections; refusing new connection from %s:%d"
            % addr[:2])
      conn.close()
    else:
      try:
        c = FnClient(conn, addr)
      except error as e:
        print('Connexion already lost!', e)
      else:
        c.how = how
        if game is not None:
          c.opengame(game)

  def newclient_threadsafe(self, conn, addr, how):
    self.pendingclients.insert(0, (conn, addr, how))

  def udp_endpoint(self):
    "The game's UDP socket (UdpEndpoint), or None."
    return findsocket('UDP')


def recursiveloop(endtime, extra_sockets):
  global game
  timediff = 1
  while timediff:
    if game is not None:
      delay = game.mainstep()
    else:
      delay = 5.0
    iwtd = extra_sockets + list(serversockets.keys())
    timediff = max(0.0, endtime - monotonic())   # see find_servers()
    iwtd, owtd, ewtd = select(iwtd, [], iwtd, min(delay, timediff))
    if ewtd:
      if game:
        game.socketerrors(ewtd)
      if ewtd:
        print("Unexpected socket error reported", file=sys.stderr)
    for s in iwtd:
      if s in serversockets:
        serversockets[s]()    # call handler
      elif s in extra_sockets:
        return s
    if not extra_sockets and timediff:
      return 1
  return None

SERVER_SHUTDOWN = 0.0

def mainloop():
  global game, SERVER_SHUTDOWN
  servertimeout = None
  interrupted = False
  try:
    while serversockets:
      try:
        if game is not None:
          delay = game.mainstep()
        else:
          delay = SERVER_SHUTDOWN or 5.0
        iwtd = list(serversockets.keys())
        try:
          iwtd, owtd, ewtd = select(iwtd, [], iwtd, delay)
        except Exception as e:
          from select import error as select_error
          if not isinstance(e, select_error):
            raise
          iwtd, owtd, ewtd = [], [], []
        if ewtd:
          if game:
            game.socketerrors(ewtd)
          if ewtd:
            print("Unexpected socket error reported", file=sys.stderr)
          servertimeout = None
        if iwtd:
          for s in iwtd:
            if s in serversockets:
              serversockets[s]()    # call handler
          servertimeout = None
        elif SERVER_SHUTDOWN and not ewtd and not owtd:
          SERVER_SHUTDOWN -= delay
          if SERVER_SHUTDOWN <= 0.001:
            raise SystemExit("Server shutdown requested.")
        elif clients or getattr(game, 'autoreset', 0):
          servertimeout = None
        elif servertimeout is None:
          servertimeout = monotonic() + SERVER_TIMEOUT
        elif monotonic() > servertimeout:
          raise SystemExit("No more server activity, timing out.")
      except KeyboardInterrupt:
        if game is None or not game.FnExcHandler(1):
          interrupted = True
          raise
      except SystemExit:
        raise
      except:
        if game is None or not game.FnExcHandler(0):
          raise
  finally:
    for u in findsockets('UDP'):
      u.close()
    removesocket('UDP')
    removesocket('LISTEN')
    removesocket('PING')
    if interrupted:
      # Ctrl-C: stop now, the clients see that the server is gone
      for c in clients[:]:
        c.disconnect('server stopped')
    if clients:
      print("Server crash -- waiting for clients to terminate...")
      while clients:
        iwtd = [c.transport for c in clients]
        try:
          iwtd, owtd, ewtd = select(iwtd, [], iwtd, 120.0)
        except KeyboardInterrupt:
          break
        if not (iwtd or owtd or ewtd):
          break   # timeout - give up
        for c in clients[:]:
          if c.transport in ewtd:
            c.disconnect("select reported an error")
          elif c.transport in iwtd:
            try:
              data = c.transport.recv_tcp(2048)
            except error as e:
              c.disconnect(e)
            else:
              if not data and c.transport.at_eof():
                c.disconnect("end of data")
    print("Server closed.")

def closeeverything():
  global SERVER_SHUTDOWN
  SERVER_SHUTDOWN = 2.5
  if game is not None:
    game.FnServerInfo("Server is stopping!")

# ____________________________________________________________

try:
  from localmsg import recordfilename
except ImportError:
  pass
else:

  class RecordFile:
    proto = 2
    has_sound = 0

    def __init__(self, filename, sampling=1/7.77):
      self.filename = filename
      self.f = None
      self.sampling = sampling
      self.msgl = []
      self.write = self.msgl.append

    def start(self):
      if not self.f:
        import gzip, atexit
        self.f = gzip.open(self.filename, 'wb')
        atexit.register(self.f.close)
        self.recnext = monotonic() + self.sampling

    def udpdata(self, udpdata):
      if self.f:
        now = monotonic()
        if now >= self.recnext:
          while now >= self.recnext:
            self.recnext += self.sampling
          self.write(message(MSG_RECORDED, udpdata))
          self.f.write(b''.join(self.msgl))
          del self.msgl[:]
  
  recording = RecordFile(recordfilename)
  del recordfilename
