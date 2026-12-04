#! /usr/bin/env python3

# __________
import os, sys
if __name__ == '__main__':
    LOCALDIR = sys.argv[0]
else:
    LOCALDIR = __file__
try:
    LOCALDIR = os.readlink(LOCALDIR)
except:
    pass
LOCALDIR = os.path.dirname(os.path.abspath(LOCALDIR))
# ----------

sys.path.insert(0, os.path.dirname(LOCALDIR))
sys.path.insert(0, LOCALDIR)
import common
import pclient
import modes


UdpLookForServer = [
    '127.0.0.1',
    '<broadcast>',
    ]

def parse_cmdline(argv):
    # parse command-line
    def usage():
        os.environ['PYGAME_HIDE_SUPPORT_PROMPT'] = '1'
        print('usage:', file=sys.stderr)
        print('  python Client.py [-d#] [-s#] [extra options] [host[:port]]', file=sys.stderr)
        print(file=sys.stderr)
        print('options:', file=sys.stderr)
        print('  host              search for a game on the given machine', file=sys.stderr)
        print('  host:port         connect to the given game server', file=sys.stderr)
        print('                      (default search for any local server)', file=sys.stderr)
        print('  -d#  --display=#  graphic driver (see below)', file=sys.stderr)
        print('  -s#  --sound=#    sound driver (see below)', file=sys.stderr)
        print('       --music=no   disable background music', file=sys.stderr)
        print('  -h   --help       display this text', file=sys.stderr)
        print('  -m   --metaserver connect with the help of the Internet server list (set', file=sys.stderr)
        print('                    it with BUBBROS_METASERVER=host[:port[:httpport]])', file=sys.stderr)
        print('                      (list servers with Client.py -m)', file=sys.stderr)
        print('       --metaserver=host[:port[:httpport]]', file=sys.stderr)
        print('                    the same, with this meta-server', file=sys.stderr)
        print('  -t   --tcp        for slow or proxy connections', file=sys.stderr)
        print('  -u   --udp        for fast direct connections', file=sys.stderr)
        print('                      (default is to autodetect tcp or udp)', file=sys.stderr)
        print('  --port UDP=#          fixed udp port (sends and receives)', file=sys.stderr)
        print('  --port TCP=#          fixed tcp port for back-connections (-m only)', file=sys.stderr)
        print(file=sys.stderr)
        print('keys while playing (pygame driver):', file=sys.stderr)
        print('  F7 / F8           volume down / up', file=sys.stderr)
        print('  F9                mute / unmute', file=sys.stderr)
        print(file=sys.stderr)
        print('graphic drivers:', file=sys.stderr)
        for info in modes.graphicmodeslist():
            info.printline(sys.stderr)
        print(file=sys.stderr)
        print('sound drivers:', file=sys.stderr)
        for info in modes.soundmodeslist():
            info.printline(sys.stderr)
        print(file=sys.stderr)
        sys.exit(2)

    # --metaserver=ADDRESS: -m, with this meta-server instead of the one
    # set (the environment variable or the Options page)
    metaaddr = None
    for i, arg in enumerate(argv):
        if arg == '--':
            break
        if arg.startswith('--metaserver='):
            from metaserver import metaclient
            try:
                metaaddr = metaclient.parse_address(arg.split('=', 1)[1])
            except ValueError as e:
                print('Client.py: %s' % e, file=sys.stderr)
                print(file=sys.stderr)
                usage()
            if metaaddr is None:
                usage()
            argv = argv[:i] + ['-m'] + argv[i+1:]
            break

    shortopts = 'd:s:htum'
    longopts = ['display=', 'sound=', 'music=', 'help', 'tcp', 'udp',
                'cfg=', 'metaserver', 'port=']
    for info in modes.graphicmodeslist() + modes.soundmodeslist():
        short, longopt = info.getformaloptions()
        shortopts += short
        longopts += longopt
    try:
        from getopt import gnu_getopt as getopt
    except ImportError:
        from getopt import getopt
    from getopt import error
    try:
        opts, args = getopt(argv, shortopts, longopts)
    except error as e:
        print('Client.py: %s' % str(e), file=sys.stderr)
        print(file=sys.stderr)
        usage()

    metaserver = 0
    driver = sound = None
    extraopts = {}
    for key, value in opts:
        if key in ('-d', '--display'):
            driver = value
        elif key in ('-s', '--sound'):
            sound = value
        elif key in ('-t', '--tcp'):
            extraopts['udp_over_tcp'] = 1
        elif key in ('-u', '--udp'):
            extraopts['udp_over_tcp'] = 0
        elif key in ('-m', '--metaserver'):
            metaserver = 1
        elif key == '--port':
            import common.msgstruct
            portname, sep, portvalue = value.partition('=')
            if not sep:
                portname, portvalue = 'UDP', value
            if portname not in ('UDP', 'TCP'):
                print('Client.py: unknown port type in --port %s (UDP or TCP)'
                      % value, file=sys.stderr)
                sys.exit(2)
            if not portvalue.isdigit() or not 0 < int(portvalue) < 65536:
                print('Client.py: bad port number in --port %s' % value,
                      file=sys.stderr)
                sys.exit(2)
            portname = {'UDP': 'CLIENT', 'TCP': 'BACK'}[portname]
            common.msgstruct.PORTS[portname] = int(portvalue)
        elif key == '--cfg':
            extraopts['cfgfile'] = value
        elif key in ('-h', '--help'):
            usage()
        else:
            extraopts[key] = value
    mode = driver, sound, extraopts

    import common.msgstruct
    if common.msgstruct.PORTS.get('CLIENT'):
        bindudpport(common.msgstruct.PORTS['CLIENT'])

    if metaserver:
        if len(args) == 0:
            metalist(metaaddr)
            sys.exit(0)
        elif len(args) != 1 or ':' not in args[0]:
            usage()
        return metaconnect(args[0], metaaddr), mode

    if args:
        if len(args) > 1:
            usage()
        hosts = args[0].split(':')
        if len(hosts) == 1:
            host, = hosts
            from common import hostchooser
            return lanconnect(hostchooser.pick([host] * 5)), mode
        elif len(hosts) == 2:
            host, port = hosts
            try:
                port = int(port)
            except ValueError:
                usage()
            server = host, port
        else:
            usage()
        return directconnect(server), mode

    from common import hostchooser
    return lanconnect(hostchooser.pick(UdpLookForServer * 3)), mode

def lanconnect(picked):
    # a game found on the local network: directly, or through the
    # meta-server that the client which answered for it joined through
    server, meta = picked
    if meta is None:
        return directconnect(server)
    return metaconnect('%s:%d' % server, meta)

def buildcolors():
    # the colored images, as the server builds them: the client finds
    # them here instead of downloading them (not in a read-only folder)
    file = os.path.join(os.path.dirname(LOCALDIR), 'bubbob', 'images',
                        'buildcolors.py')
    if os.path.exists(file):
        try:
            g = {'__name__': '__auto__', '__file__': file}
            exec(compile(open(file, "rb").read(), file, 'exec'), g)
        except Exception as e:
            print('cannot build the colored images:', e, file=sys.stderr)

def bindudpport(port):
    # the fixed UDP port, bound now: the join and then the frames use
    # this socket (see PORTS['*udpsock*'] in metaclient.py and pclient.py)
    from socket import socket, AF_INET, SOCK_DGRAM, error
    import common.msgstruct
    s = socket(AF_INET, SOCK_DGRAM)
    try:
        s.bind(('', port))
    except error as e:
        s.close()
        print("*** cannot use UDP port %d: %s" % (port, e), file=sys.stderr)
        sys.exit(1)
    common.msgstruct.PORTS['*udpsock*'] = s, ('', port)

def directconnect(sockaddr):
    buildcolors()
    print("connecting to %s:%d..." % sockaddr, file=sys.stderr)
    from socket import socket, AF_INET, SOCK_STREAM, error
    from metaserver.metaclient import JOIN_TIMEOUT
    s = socket(AF_INET, SOCK_STREAM)
    try:
        # as long as a join through the meta-server, not the system's
        # time-out (about 127 s on Linux, 21 s on Windows)
        s.settimeout(JOIN_TIMEOUT)
        s.connect(sockaddr)
        s.settimeout(None)
    except error as e:
        print("*** cannot connect to %s:%d: %s" % (sockaddr + (e,)),
              file=sys.stderr)
        sys.exit(1)
    print("connected: direct TCP", file=sys.stderr)
    return s, s.getpeername()

def metaconnect(serverkey, metaserver=None):
    buildcolors()
    from metaserver import metaclient
    import common.msgstruct
    port = common.msgstruct.PORTS.get('BACK')
    s = metaclient.meta_connect(serverkey, port, metaserver)
    if s is None:
        sys.exit(1)        # meta_connect() said why
    sockaddr = s.getpeername()
    return s, sockaddr

def metalist(metaaddr=None):
    from metaserver import metaclient
    metaclient.print_server_list(metaaddr)

def main():
    (s, sockaddr), mode = parse_cmdline(sys.argv[1:])
    pclient.run(s, sockaddr, mode)

if __name__ == '__main__':
    main()
