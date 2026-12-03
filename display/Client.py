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
            try:
                portname, value = value.split('=')
                if portname == 'UDP':
                    portname = 'CLIENT'
                elif portname == 'TCP':
                    portname = 'BACK'
            except ValueError:
                portname = 'CLIENT'
            try:
                common.msgstruct.PORTS[portname] = int(value)
            except ValueError:
                usage()
        elif key == '--cfg':
            extraopts['cfgfile'] = value
        elif key in ('-h', '--help'):
            usage()
        else:
            extraopts[key] = value
    mode = driver, sound, extraopts

    if metaserver:
        if len(args) == 0:
            metalist()
            sys.exit(0)
        elif len(args) != 1 or ':' not in args[0]:
            usage()
        return metaconnect(args[0]), mode

    if args:
        if len(args) > 1:
            usage()
        hosts = args[0].split(':')
        if len(hosts) == 1:
            host, = hosts
            from common import hostchooser
            server = hostchooser.pick([host] * 5)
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
    server = hostchooser.pick(UdpLookForServer * 3)
    return directconnect(server), mode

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

def directconnect(sockaddr):
    buildcolors()
    print("connecting to %s:%d..." % sockaddr)
    from socket import socket, AF_INET, SOCK_STREAM
    s = socket(AF_INET, SOCK_STREAM)
    s.connect(sockaddr)
    return s, s.getpeername()

def metaconnect(metaaddr):
    buildcolors()
    from metaserver import metaclient
    import common.msgstruct
    port = common.msgstruct.PORTS.get('BACK')
    s = metaclient.meta_connect(metaaddr, port)
    if s is None:
        sys.exit(1)        # meta_connect() said why
    sockaddr = s.getpeername()
    return s, sockaddr

def metalist():
    from metaserver import metaclient
    metaclient.print_server_list()

def main():
    (s, sockaddr), mode = parse_cmdline(sys.argv[1:])
    pclient.run(s, sockaddr, mode)

if __name__ == '__main__':
    main()
