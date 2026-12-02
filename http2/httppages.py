import os, sys, random, re, ast
from io import StringIO
import socket, time

PLAYERNAMES = ['Bub', 'Bob', 'Boob', 'Beb',
               'Biob', 'Bab', 'Bib',
               'Baub', 'Beab', 'Biab']

try:
    FILE = __file__
except NameError:
    FILE = sys.argv[0]
LOCALDIR = os.path.abspath(os.path.dirname(FILE))

sys.path.insert(0, os.path.abspath(os.path.join(LOCALDIR, os.pardir)))
sys.path.insert(0, os.path.abspath(os.path.join(LOCALDIR, os.pardir,'common')))
import gamesrv, httpserver, hostchooser, configfile
from metaserver import metaclient
from httpserver import HTTPRequestError, htmlquote


class Options:
    def __init__(self, dict={}):
        self.update(dict)
    def dict(self):
        return self.__dict__.copy()
    def update(self, dict):
        self.__dict__.update(dict)
    def copy(self):
        return Options(self.__dict__)
    def clear(self):
        self.__dict__.clear()
    def __getattr__(self, attr):
        if not attr.startswith('_'):
            return None
        else:
            raise AttributeError(attr)


HOST_RE = re.compile(r'[A-Za-z0-9.-]+$|\[[0-9A-Fa-f:.]+\]$')


class PageServer:
    localservers = None

    def __init__(self, Game):
        self.Game = Game
        # in every URL of the control page: not guessable
        self.seed = '0x' + os.urandom(8).hex()
        #self.unique_actions = {}
        self.localhost = gamesrv.HOSTNAME
        self.filename = configfile.path(os.path.join(LOCALDIR, os.pardir))
        data = self.loadoptionfile()
        self.globaloptions = Options(data.get('*', {}))
        self.localoptions  = Options(data.get(self.localhost, {}))
        if self.localoptions.datachannel == 'ucp':
            self.localoptions.datachannel = 'udp'   # as an older page saved it
        # bb.py --port NAME=#: these win over the saved options
        import msgstruct
        self.cmdlineports = dict(msgstruct.PORTS)
        try:
            self.reloadports()
        except HTTPRequestError as e:
            # said again on the page when a game starts
            print('Options page: %s (not used)' % e, file=sys.stderr)
        #self.inetserverlist = None
        #self.inetservers = {}
        #self.has_been_published = 0

    def registerpages(self):
        prefix = '%s/' % self.seed
        #httpserver.register('controlcenter.html',  self.controlcenterloader)
        httpserver.register(prefix,                self.indexloader)
        httpserver.register(prefix+'index.html',   self.indexloader)
        #httpserver.register(prefix+'list.html',    self.listloader)
        httpserver.register(prefix+'new.html',     self.newloader)
        httpserver.register(prefix+'run.html',     self.runloader)
        httpserver.register(prefix+'stop.html',    self.stoploader)
        httpserver.register(prefix+'join.html',    self.joinloader)
        httpserver.register(prefix+'meta.html',    self.metaloader)
        #httpserver.register(prefix+'register.html',self.registerloader)
        httpserver.register(prefix+'options.html', self.optionsloader)
        httpserver.register(prefix+'name.html',    self.nameloader)
        for fn in os.listdir(os.path.join(LOCALDIR, 'data')):
            path = prefix + fn
            if not httpserver.is_registered(path):
                httpserver.register(path, httpserver.fileloader(
                    os.path.join(LOCALDIR, 'data', fn)))

    def opensocket(self):
        hs = gamesrv.openhttpsocket()
        if hs is None:
            return 0
        self.httpport = port = gamesrv.displaysockport(hs)
        self.indexurl = 'http://127.0.0.1:%d/%s/' % (port, self.seed)
        if self.Game:
            print(self.Game.FnDesc, end=' ')
        print('server is ready at', self.indexurl)
        return 1

    def getlocalservers(self):
        if self.localservers is None:
            self.searchlocalservers()
        return self.localservers

    def searchlocalservers(self):
        servers = list(hostchooser.find_servers().items())
        servers = list(filter(self.filterserver, servers))
        servers.sort()
        self.localservers = servers

##    def parse_inetserv(self, s):
##        try:
##            host, port, udpport, httpport = s.split(':')
##            return host, int(port), int(udpport)
##        except (ValueError, IndexError):
##            return None, None, None

##    def getinetservers(self):
##        if self.inetserverlist is None:
##            return None
##        result = []
##        for s in self.inetserverlist:
##            host, port, udpport = self.parse_inetserv(s)
##            addr = host, port
##            if addr in self.inetservers:
##                result.append((addr, self.inetservers[addr]))
##        return result

##    def setinetserverlist(self, lst):
##        self.inetserverlist = lst

##    def checkinetserverlist(self):
##        ulist = []
##        for s in self.inetserverlist:
##            host, port, udpport = self.parse_inetserv(s)
##            if host is not None:
##                ulist.append((host, udpport))
##        srvs = hostchooser.find_servers(ulist, delay=0.8)
##        self.inetservers = {}
##        for srv in srvs.items():
##            if not self.filterserver(srv):
##                continue
##            (host, port), info = srv
##            try:
##                host = socket.gethostbyaddr(host)[0]
##            except socket.error:
##                pass
##            self.inetservers[host, port] = info
##        #print 'hostchooser:', self.inetserverlist, '->', self.inetservers

    def filterserver(self, xxx_todo_changeme):
        ((host, port), info) = xxx_todo_changeme
        for c in host+str(port):
            if c not in "-.0123456789:@ABCDEFGHIJKLMNOPQRSTUVWXYZ^_abcdefghijklmnopqrstuvwxyz":
                return 0
        return 1

##    def statusservers(self):
##        result = [], []
##        for s in self.inetserverlist:
##            host, port, udpport = self.parse_inetserv(s)
##            addr = host, port
##            found = addr in self.inetservers
##            result[found].append(s)
##        return result

    def loadoptionfile(self):
        try:
            f = open(self.filename, 'r')
            data = f.read().strip()
            f.close()
        except IOError:
            data = None
        try:
            return ast.literal_eval(data or '{}')
        except (ValueError, SyntaxError):
            print('! Ignoring the config file, which is not valid',
                  file=sys.stderr)
            return {}

    def saveoptions(self):
        data = self.loadoptionfile()
        data['*'] = self.globaloptions.dict()
        data[self.localhost] = self.localoptions.dict()
        try:
            os.makedirs(os.path.dirname(self.filename), exist_ok=True)
            f = open(self.filename, 'w')
            print(repr(data), file=f)
            f.close()
        except OSError as e:
            print("! Cannot save config file: " + str(e), file=sys.stderr)

    def reloadports(self):
        # the game server's ports of the Options page (the others are the
        # client's, see buildclientoptions())
        import msgstruct
        msgstruct.PORTS.clear()
        bad = None
        for key, what in (('LISTEN', 'game server'), ('HTTP', 'HTTP server')):
            value = getattr(self.localoptions, 'port_' + key)
            if value:
                if str(value).isdigit() and 0 < int(value) < 65536:
                    msgstruct.PORTS[key] = int(value)
                else:
                    bad = "Bad %s port: %s" % (what, value)
        msgstruct.PORTS.update(self.cmdlineports)
        if bad:
            raise HTTPRequestError(bad)

    def startgame(self):
        self.reloadports()
        options = self.globaloptions
        # only a level file of the game: a .py level file is executed
        if options.file not in [path for name, path
                                in self.Game.FnListBoards()]:
            raise HTTPRequestError("Unknown level file.")
        kwds = {}
        if options.beginboard is not None:
            kwds['beginboard'] = int(options.beginboard)
        if options.lvlend is not None and options.lvlend.startswith('n'):
            kwds['finalboard'] = int(options.finalboard)
        if options.stepboard is not None:
            kwds['stepboard'] = int(options.stepboard)
        if options.limit is not None and options.limit.startswith('y'):
            kwds['limitlives'] = int(options.lives)
        if options.limitlifegain is not None:
            kwds['lifegainlimit'] = int(options.lifegainlimit)
        if options.extralife is not None:
            kwds['extralife'] = int(options.extralife)
        if options.autoreset is not None:
            kwds['autoreset'] = options.autoreset.startswith('y')
        if options.metapublish is not None:
            kwds['metaserver'] = options.metapublish.startswith('y')
        try:
            self.Game(options.file, **kwds)
        except socket.error as e:      # e.g. a fixed port that is taken
            raise HTTPRequestError(str(e))

    ### loaders ###

    def metaserverpage(self, headers, addr=None):
        addr = addr or metaclient.address()
        myhost = my_host(headers)
        joinurl = quote_plus('%s/%s' % (myhost, self.seed))
        return metaclient.list_url(addr) + '?join=%s&time=%s' % (joinurl,
                                                                 time.time())

    def metaserverbox(self):
        """The 'Internet games' box of the main page.  No network access:
        the meta-server is only contacted when the player clicks."""
        addr = metaclient.address()
        if addr is None:
            return ('<p>No Internet server list is set. You can still join a '
                    'game by its address, above.</p>'
                    '<p><font size=-1>To use a server list, enter its address '
                    'in the <a href="options.html">Options</a> (Network '
                    'options), or set %s.</font></p>' % metaclient.ENVIRON_VAR)
        return ('<p><a href="meta.html?time=%s">Go to the Internet servers '
                'page</a> (%s:%d)</p>'
                '<p><font size=-1>Don\'t forget to <a href="name.html">give a '
                'name</a> to your dragons before you join a server!</font></p>'
                % (time.time(), addr[0], addr[1]))

    def metastatusline(self):
        """Whether the running game is on the Internet server list."""
        status = getattr(gamesrv.game, 'metastatus', None)
        addr = metaclient.address()
        where = addr and '%s:%d' % addr[:2] or ''
        return {
            'listed': '<p>Listed on the Internet server list %s.</p>' % where,
            'unreachable': '<p>Not listed: cannot reach the Internet server '
                           'list %s.</p>' % where,
            'unavailable': '<p>Not listed: the Internet server list %s is '
                           'temporarily unavailable.</p>' % where,
            'noanswer': '<p>Not listed: no answer from the Internet server '
                        'list %s.</p>' % where,
            'notmeta': '<p>Not listed: %s is not an Internet server '
                       'list.</p>' % where,
            'refused': '<p>Not listed: refused by the Internet server list '
                       '%s.</p>' % where,
            'outofdate': '<p>Not listed: the Internet server list %s is out '
                         'of date.</p>' % where,
            'unset': '<p>Not listed: no Internet server list is set.</p>',
            }.get(status, '')

    def metaloader(self, headers, **options):
        addr = metaclient.address()
        if addr is None:
            text = 'No Internet server list is set.'
        else:
            reason = metaclient.reachable(addr)
            if reason is None:
                return None, self.metaserverpage(headers, addr)
            text = ('Cannot reach the Internet server list at %s:%d: %s.'
                    % (addr[0], addr[1], htmlquote(reason)))
        return StringIO(
            '<html><head><title>Internet games</title></head><body>'
            '<p>%s</p><p>Check its address in the <a href="options.html">'
            'Options</a> (Network options), or join a game by its address '
            'on the <a href="index.html">main page</a>.</p></body></html>'
            % text), 'text/html'

    def mainpage(self, headers, juststarted=0, justconnected=0, note=''):
        running = my_server()
        count = len(gamesrv.clients)
        tim = time.time()
        #if running:
        #    metapublish = my_server_meta_address()
        #    fndesc = quote_plus(gamesrv.game.FnDesc)
        #else:
        #    metapublish = None
        return httpserver.load(os.path.join(LOCALDIR, 'data', 'index.html'),
                               'text/html', locals=locals())

    def indexloader(self, headers, cheat=[], note=[], **options):
        if cheat:
            import builtins
            fn = getattr(builtins, '__cheat', None)
            if fn is not None:
                for c in cheat:
                    fn(c)
        else:
            self.localservers = None
        return self.mainpage(headers, juststarted=('juststarted' in options),
                             note=note and note[0] or '')

    def controlcenterloader(self, headers, **options):
        host = headers['X-Remote-Host']
        host = socket.gethostbyname(host)
        if host != '127.0.0.1':
            raise HTTPRequestError("Access denied")
        return None, self.indexurl

##    def listloader(self, headers, s=[], **options):
##        self.setinetserverlist(s)
##        self.checkinetserverlist()
##        query = []
##        missing, found = self.statusservers()
##        for s in missing:
##            query.append('d=' + s)
##        for s in found:
##            query.append('a=' + s)
##        return self.mainpage(headers, query)

    def newloader(self, headers, **options):
        if not self.Game:
            raise HTTPRequestError("Complete bub-n-bros installation needed")
        locals = {
            'Game': self.Game,
            'options': self.globaloptions,
            'running': gamesrv.game is not None,
            }
        return httpserver.load(os.path.join(LOCALDIR, 'data', 'new.html'),
                               'text/html', locals=locals)

    def runloader(self, headers, **options):
        self.globaloptions.metapublish = 'n'
        self.globaloptions.autoreset = 'n'
        for key, value in list(options.items()):
            if len(value) == 1:
                setattr(self.globaloptions, key, value[0])
        self.saveoptions()
        self.startgame()
        return None, 'index.html?juststarted=%s' % time.time()

    def stoploader(self, headers, really=[], **options):
        count = len(gamesrv.clients)
        if count == 0 or really:
            locals = {
                'self': self,
                #'metaserver': METASERVER,
                #'metapublish': gamesrv.game and my_server_meta_address(),
                #'localdir': LOCALDIR,
                }
            close_client()
            gamesrv.closeeverything()
            return httpserver.load(os.path.join(LOCALDIR, 'data', 'stop.html'),
                                   'text/html', locals=locals)
        else:
            locals = {
                'count': count,
                }
            return httpserver.load(os.path.join(LOCALDIR, 'data', 'confirm.html'),
                                   'text/html', locals=locals)

##    def registerloader(self, headers, a=[], d=[], **options):
##        if a:  # the lists 'a' and 'd' contain dummies !!
##            self.globaloptions.metapublish = 'y'
##            self.has_been_published = 1
##            kwd = 'a'
##        else:
##            self.globaloptions.metapublish = 'n'
##            kwd = 'd'
##        url = "%s?cmd=register&%s=%s" % (METASERVER,
##                                         kwd, my_server_meta_address())
##        if a and gamesrv.game:
##            url += '&desc=' + quote_plus(gamesrv.game.FnDesc)
##        return None, url

    def joinloader(self, headers, host=[], port=[], httpport=[],
                   m=[], meta=[], **options):
        args = self.buildclientoptions()
        if len(host) != 1:
            raise HTTPRequestError("Which server?")
        host = host[0]
        if len(port) == 1:
            port = port[0]
        else:
            try:
                host, port = host.split(':')
            except ValueError:
                port = None
        # they become arguments of Client.py
        if not HOST_RE.match(host):
            raise HTTPRequestError("Bad server name.")
        if port:
            try:
                port = int(port)
            except ValueError:
                raise HTTPRequestError("Bad port number.")
        if args is None:
            # redirect to the Java applet
            try:
                httpport = int(httpport[0])
            except (ValueError, IndexError):
                if port:
                    raise HTTPRequestError("This server is not running HTTP.")
                else:
                    raise HTTPRequestError("Sorry, I cannot connect the Java applet to a server using this field.")
            return None, 'http://%s:%s/' % (host, httpport)

        if port:
            address = '%s:%s' % (host, port)
        else:
            address = host
        script = os.path.join(LOCALDIR, os.pardir, 'display', 'Client.py')
        script = no_quote_worries(script)
        if len(meta) == 1:
            # a local game that its client joined through this meta-server
            metahost, _, metaport = meta[0].partition(':')
            if not HOST_RE.match(metahost) or not metaport.isdigit():
                raise HTTPRequestError("Bad meta-server address.")
            args.insert(0, '--metaserver=%s:%s' % (metahost, metaport))
        elif m:
            args.insert(0, '-m')
        args = [script] + args + ['--', address]
        if client_running():
            # one game window is enough, also for several players at this
            # computer: each one clicks on a free dragon in it
            s = ('The game window is already open (see your taskbar).  '
                 'Close it to join another game.')
            raise_client()
        else:
            schedule_launch(args)
            s = 'Connecting to %s.' % address
        # back to this page, where "Stop this program" is, and not to a
        # page that joins again when reloaded
        return None, 'index.html?time=%s&note=%s' % (time.time(),
                                                      quote_plus(s))

    def optionsloader(self, headers, reset=[], savetime=[], **options):
        if reset:
            self.localoptions.clear()
            self.globaloptions.clear()
            self.saveoptions()
        elif savetime:
            self.localoptions.port_CLIENT = None
            self.localoptions.port_LISTEN = None
            self.localoptions.port_HTTP = None
            for key, value in list(options.items()):
                setattr(self.localoptions, key, value[0])
            self.saveoptions()
        locals = {
            'self'   : self,
            'options': self.localoptions,
            'DEFAULT_METASERVER': metaclient.DEFAULT_ADDRESS,
            }
        return httpserver.load(os.path.join(LOCALDIR, 'data', 'options.html'),
                               'text/html', locals=locals)

    def nameloader(self, headers, **options):
        MAX = len(PLAYERNAMES)
        if options:
            anyname = None
            for id in range(MAX):
                keyid = 'player%d' % id
                if keyid in options:
                    value = options[keyid][0]
                    anyname = anyname or value
                    teamid = 'team%d' % id
                    if teamid in options:
                        team = options[teamid][0]
                        if len(team) == 1:
                            value = '%s (%s)' % (value, team)
                    setattr(self.localoptions, keyid, value)
            if 'c' in options:
                for id in range(MAX):
                    keyid = 'player%d' % id
                    try:
                        delattr(self.localoptions, keyid)
                    except AttributeError:
                        pass
            if 'f' in options:
                for id in range(MAX):
                    keyid = 'player%d' % id
                    if not getattr(self.localoptions, keyid):
                        setattr(self.localoptions, keyid,
                                anyname or PLAYERNAMES[id])
                    else:
                        anyname = getattr(self.localoptions, keyid)
            self.saveoptions()
            if 's' in options:
                return self.mainpage(headers)
        locals = {
            'options': self.localoptions.dict(),
            }
        return httpserver.load(os.path.join(LOCALDIR, 'data', 'name.html'),
                               'text/html', locals=locals)

    def graphicmodeslist(self):
        try:
            return self.GraphicModesList
        except AttributeError:
            import display.modes
            self.GraphicModesList = display.modes.graphicmodeslist()
            javamode = display.modes.GraphicMode(
                'java', 'Java Applet (for Java browsers)', [])
            javamode.low_priority = 1
            javamode.getmodule = lambda : None
            self.GraphicModesList.insert(0, javamode)
            return self.GraphicModesList

    def soundmodeslist(self):
        try:
            return self.SoundModesList
        except AttributeError:
            import display.modes
            self.SoundModesList = display.modes.soundmodeslist()
            return self.SoundModesList

    def localmodes(self):
        import display.modes
        currentmodes = []
        options = self.localoptions
        for name, lst in [(options.dpy_, self.graphicmodeslist()),
                          (options.snd_, self.soundmodeslist())]:
            try:
                mode = display.modes.findmode(name, lst)
            except KeyError:
                try:
                    mode = display.modes.findmode(None, lst)
                except KeyError as e:
                    print(str(e), file=sys.stderr)  # no mode!
                    mode = None
            currentmodes.append(mode)
        return currentmodes

    def buildclientoptions(self):
        dpy, snd = self.localmodes()
        if dpy.getmodule() is None:
            return None  # redirect to the Java applet
        if dpy is None or snd is None:
            raise HTTPRequestError("No installed graphics or sounds drivers. See the settings page.")
        options = self.localoptions
        result = ['--cfg='+no_quote_worries(self.filename)]
        # the client's own ports (the others are the server's)
        for key, name in (('port_CLIENT', 'UDP'), ('port_BACK', 'TCP')):
            value = getattr(options, key, None)
            if value:
                if not (str(value).isdigit() and 0 < int(value) < 65536):
                    raise HTTPRequestError("Bad client %s port: %s"
                                           % (name, value))
                result.append('--port')
                result.append('%s=%s' % (name, value))
        if options.datachannel == 'tcp': result.append('--tcp')
        if options.datachannel == 'udp': result.append('--udp')
        if options.music       == 'no':  result.append('--music=no')
        for optname, mode in [('--display', dpy),
                              ('--sound',   snd)]:
            result.append(optname + '=' + mode.name)
            uid = mode.unique_id() + '_'
            for key, value in list(options.dict().items()):
                # only the options this driver has (zoom, shm...): the
                # saved options come from forms, and a key like "cfg"
                # would become another option of Client.py
                if key.startswith(uid) and key[len(uid):] in mode.options:
                    result.append('--%s=%s' % (key[len(uid):], value))
        return result

def my_host(headers):
    return headers.get('host') or httpserver.my_host()

def my_server():
    if gamesrv.game:
        s = gamesrv.opentcpsocket()
        return ((gamesrv.HOSTNAME, gamesrv.displaysockport(s)),
                gamesrv.game.FnDesc)
    else:
        return None

def my_server_address():
    running = my_server()
    if running:
        (host, port), info = running
        return '%s:%d' % (host, port)
    else:
        return None

##def my_server_meta_address():
##    s = gamesrv.opentcpsocket()
##    ps = gamesrv.openpingsocket()
##    hs = gamesrv.openhttpsocket()
##    fullname = gamesrv.HOSTNAME
##    try:
##        fullname = socket.gethostbyaddr(fullname)[0]
##    except socket.error:
##        pass
##    return '%s:%s:%s:%s' % (fullname,
##                            gamesrv.displaysockport(s),
##                            gamesrv.displaysockport(ps),
##                            gamesrv.displaysockport(hs))

##def meta_register():
##    # Note: this tries to open a direct HTTP connection to the meta-server
##    #       which may not work if the proxy is not configured in $http_proxy
##    try:
##        import urllib
##    except ImportError:
##        print >> sys.stderr, "cannot register with the meta-server: Python's urllib missing"
##        return
##    print "registering with the meta-server...",
##    sys.stdout.flush()
##    addr = my_server_meta_address()
##    try:
##        f = urllib.urlopen('%s?a=%s&desc=%s' % (
##            METASERVER, addr, quote_plus(gamesrv.game.FnDesc)))
##        f.close()
##    except Exception, e:
##        print
##        print >> sys.stderr, "cannot contact the meta-server (check $http_proxy):"
##        print >> sys.stderr, "%s: %s" % (e.__class__.__name__, e)
##    else:
##        print "ok"
##        unregister_at_exit(addr)

##def meta_unregister(addr):
##    import urllib
##    print "unregistering from the meta-server...",
##    sys.stdout.flush()
##    try:
##        f = urllib.urlopen(METASERVER + '?d=' + addr)
##        f.close()
##    except Exception, e:
##        print "failed"
##    else:
##        print "ok"

##def unregister_at_exit(addr, firsttime=[1]):
##    if firsttime:
##        import atexit
##        atexit.register(meta_unregister, addr)
##        del firsttime[:]

QuoteTranslation = {}
for c in ('ABCDEFGHIJKLMNOPQRSTUVWXYZ'
          'abcdefghijklmnopqrstuvwxyz'
          '0123456789' '_.-'):
    QuoteTranslation[c] = c
del c
QuoteTranslation[' '] = '+'

def quote_plus(s):
    """Quote the query fragment of a URL; replacing ' ' with '+'"""
    getter = QuoteTranslation.get
    # quote the UTF-8 bytes, one %XX per byte
    return ''.join([getter(chr(b), '%%%02X' % b) for b in s.encode('utf-8')])


def main(Game, save_url_to=None, quiet=0):
    #gamesrv.openpingsocket(0)  # try to reserve the standard UDP port
    srv = PageServer(Game)
    srv.registerpages()
    if not srv.opensocket():
        print("server aborted.", file=sys.stderr)
        sys.exit(1)
    if quiet:
        if Game:
            Game.Quiet = 1
        import stdlog
        f = stdlog.LogFile()
        if f:
            print("Logging to", f.filename)
            sys.stdout = sys.stderr = f
    if save_url_to:
        # the URL, and where this copy of the game is (BubBob.py says so
        # when it reuses this server)
        data = (srv.indexurl + '\n' +
                os.path.abspath(os.path.join(LOCALDIR, os.pardir)) +
                '\n').encode('utf-8')
        def try_to_unlink(fn):
            try:
                os.unlink(fn)
            except OSError:
                pass
        import atexit
        atexit.register(try_to_unlink, save_url_to)
        # a new file of ours: not through a link someone else put there
        try_to_unlink(save_url_to)
        try:
            fno = os.open(save_url_to, os.O_CREAT | os.O_EXCL | os.O_WRONLY |
                          getattr(os, 'O_NOFOLLOW', 0), 0o600)
            try:
                os.write(fno, data)
            finally:
                os.close(fno)
        except OSError as e:
            print('cannot write %s: %s' % (save_url_to, e), file=sys.stderr)
    #if webbrowser:
    #    srv.launchbrowser()


# ____________________________________________________________
# Hack hack hack - workaround for the fact that on Windows
# the socket is inherited by the subprocess, which is quite
# bad because it keeps the browser-server connexion alive
# and the browser gets confused


client_pid = None    # the game window we started, while it runs

def client_running():
    """Is the game window we started still open?  Also collects it when
    it has ended, so that it does not stay behind as a zombie."""
    global client_pid
    if client_pid is None:
        return False
    try:
        pid, status = os.waitpid(client_pid, os.WNOHANG)
    except (ChildProcessError, AttributeError):
        pid = client_pid
    if pid == 0:
        return True
    client_pid = None
    return False

def raise_client():
    """Ask the game window we started to come to the front."""
    import signal
    if client_pid is not None and hasattr(signal, 'SIGUSR1'):
        try:
            os.kill(client_pid, signal.SIGUSR1)
        except OSError:
            pass

def close_client():
    """Close the game window we started, so that it does not outlive
    the page that opened it."""
    global client_pid
    if client_running():
        import signal
        try:
            os.kill(client_pid, signal.SIGTERM)
            os.waitpid(client_pid, 0)
        except OSError:
            pass
        client_pid = None

def schedule_launch(args):
    httpserver.actions_when_finished.append(lambda args=args: launch(args))

def launch(args):
    global client_pid
    print('Running client ->  ', ' '.join(args))
    args.insert(0, sys.executable)
    if hasattr(os, 'posix_spawn'):
        client_pid = os.posix_spawn(sys.executable, args, os.environ)
        return
    # fall-back
    if sys.platform == 'win32':
        # (quoting sucks on Windows) ** 42
        args[0] = '"%s"' % (args[0],)
    if hasattr(os, 'P_DETACH'):
        os.spawnv(os.P_DETACH, sys.executable, args)
        return
    if hasattr(os, 'P_NOWAITO'):
        mode = os.P_NOWAITO
    else:
        mode = os.P_NOWAIT
    client_pid = os.spawnv(mode, sys.executable, args)

if sys.platform != "win32":
    def no_quote_worries(s):
        return s
else:
    def no_quote_worries(s):      # quoting !&?+*:-(
        s = os.path.normpath(os.path.abspath(s))
        absroot = os.path.join(LOCALDIR, os.pardir)
        absroot = os.path.normpath(os.path.abspath(absroot))
        ROOTDIR = os.curdir
        while os.path.normpath(os.path.abspath(ROOTDIR)) != absroot:
            if ROOTDIR == os.curdir:
                ROOTDIR = os.pardir
            else:
                ROOTDIR = os.path.join(ROOTDIR, os.pardir)
            if len(ROOTDIR) > 200:
                # cannot find relative path!  try with absolute one anyway
                ROOTDIR = absroot
                break
        assert s.startswith(absroot)
        if absroot.endswith(os.sep):    #  'C:\'
            absroot = absroot[:-1]
        assert s[len(absroot)] == os.sep
        relpath = s[len(absroot)+1:]
        result = os.path.join(ROOTDIR, relpath)
        print("no_quote_worries %r => %r" % (s, result))
        return result


if __name__ == '__main__':
    if (len(sys.argv) != 3 or sys.argv[1] != '--quiet' or
        not sys.argv[2].startswith('--saveurlto=')):
        print("This script should only be launched by BubBob.py.", file=sys.stderr)
        sys.exit(2)
    main(None, sys.argv[2][len('--saveurlto='):], quiet=1)
    gamesrv.mainloop()
