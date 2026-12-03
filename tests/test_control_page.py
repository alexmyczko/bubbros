"""The game's control page (http2/httppages.py): who may use it and what
it accepts.  No network."""

import os
import stat
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir)
sys.path[:0] = [ROOT, os.path.join(ROOT, 'common'), os.path.join(ROOT, 'http2'),
                os.path.join(ROOT, 'display')]

import httpserver
import httppages
from httpserver import HTTPRequestError


class Requests(unittest.TestCase):

    def test_local_requests(self):
        ok = httpserver.is_local_request
        self.assertTrue(ok(('127.0.0.1', 1), {'host': '127.0.0.1:8000'}))
        self.assertTrue(ok(('127.0.0.1', 1), {'host': 'localhost:8000'}))
        self.assertTrue(ok(('::1', 1), {'host': '[::1]:8000'}))

    def test_other_requests(self):
        ok = httpserver.is_local_request
        # from another computer
        self.assertFalse(ok(('192.168.1.5', 1), {'host': '127.0.0.1:8000'}))
        # a web page whose name now points at 127.0.0.1 (DNS rebinding)
        self.assertFalse(ok(('127.0.0.1', 1), {'host': 'evil.example:8000'}))
        self.assertFalse(ok(('127.0.0.1', 1), {}))


class FakeMode:
    def __init__(self, name, options):
        self.name, self.options = name, options
    def unique_id(self):
        return 'dpy_' + self.name
    def getmodule(self):
        return self


class FakePages:
    """What PageServer's loaders use, without sockets."""
    filename = '/tmp/config.txt'
    def __init__(self, options):
        self.localoptions = httppages.Options(options)
        self.globaloptions = httppages.Options(options)
        self.Game = None
    def localmodes(self):
        return (FakeMode('pygame', {'fullscreen': 'no'}),
                FakeMode('off', {}))
    def buildclientoptions(self):
        return httppages.PageServer.buildclientoptions(self)
    def reloadports(self):
        pass


class Launch(unittest.TestCase):

    def test_only_known_driver_options_reach_the_client(self):
        pages = FakePages({'dpy_pygame_fullscreen': 'yes',
                           'dpy_pygame_cfg': '/home/x/other.txt'})
        args = pages.buildclientoptions()
        self.assertIn('--fullscreen=yes', args)
        self.assertFalse([a for a in args if a.startswith('--cfg=/home')])

    def test_join_checks_the_server_address(self):
        pages = FakePages({})
        for host in ('--cfg=/tmp/x', 'a b', 'x;y', ''):
            self.assertRaises(HTTPRequestError, httppages.PageServer.joinloader,
                              pages, {}, host=[host])
        self.assertRaises(HTTPRequestError, httppages.PageServer.joinloader,
                          pages, {}, host=['example.org'], port=['80x'])

    def test_options_page_shows_the_meta_server(self):
        # unset: the default; set: the value; emptied on purpose: empty
        for saved, shown in ((None, 'bubble.aiei.ch'), ('', ''),
                             ('meta.example.org', 'meta.example.org')):
            pages = FakePages({} if saved is None else {'metaserver': saved})
            pages.graphicmodeslist = lambda: \
                httppages.PageServer.graphicmodeslist(pages)
            pages.soundmodeslist = lambda: \
                httppages.PageServer.soundmodeslist(pages)
            f, ctype = httppages.PageServer.optionsloader(pages, {})
            page = ''.join(iter(f.read, ''))  # the page comes in pieces
            self.assertIn('name="metaserver" value="%s"' % shown, page)

    def test_command_line_ports_win_over_saved_options(self):
        # bb.py --port HTTP=18100: the control page must not fall back to
        # the default 8000 when the saved options are loaded
        import msgstruct
        saved = dict(msgstruct.PORTS)
        self.addCleanup(lambda: (msgstruct.PORTS.clear(),
                                 msgstruct.PORTS.update(saved)))
        msgstruct.PORTS.clear()
        msgstruct.PORTS['HTTP'] = 18100
        pages = FakePages({'port_HTTP': '18200', 'port_LISTEN': '18300'})
        pages.cmdlineports = dict(msgstruct.PORTS)
        httppages.PageServer.reloadports(pages)
        self.assertEqual(msgstruct.PORTS, {'HTTP': 18100, 'LISTEN': 18300})

    def test_host_names(self):
        for host in ('example.org', '192.168.1.5', 'my-host', '[::1]'):
            self.assertTrue(httppages.HOST_RE.match(host), host)

    def test_only_level_files_of_the_game(self):
        class Game:
            def FnListBoards():
                return [('Levels', 'levels/Levels.bin')]
            FnListBoards = staticmethod(FnListBoards)
        pages = FakePages({'file': '/tmp/anything.py'})
        pages.Game = Game
        self.assertRaises(HTTPRequestError, httppages.PageServer.startgame,
                          pages)

    def test_game_port_taken(self):
        # the page says why the game cannot start (see opengamesockets())
        class Game:
            def FnListBoards():
                return [('Levels', 'levels/Levels.bin')]
            FnListBoards = staticmethod(FnListBoards)
            def __init__(self, *args, **kwds):
                raise OSError('cannot open the game port 8001 for UDP')
        pages = FakePages({'file': 'levels/Levels.bin'})
        pages.Game = Game
        with self.assertRaisesRegex(HTTPRequestError, 'game port 8001'):
            httppages.PageServer.startgame(pages)


class OneWindow(unittest.TestCase):

    def setUp(self):
        self.launched = []
        self.addCleanup(setattr, httppages, 'schedule_launch',
                        httppages.schedule_launch)
        httppages.schedule_launch = self.launched.append
        self.addCleanup(setattr, httppages, 'client_pid', None)

    def join(self):
        pages = FakePages({})
        pages.metaserverpage = lambda headers: 'http://meta.example/?x=1'
        return httppages.PageServer.joinloader(
            pages, {}, host=['example.org'], port=['1234'], m=['1'])

    def test_second_click_opens_no_second_window(self):
        import subprocess
        # a window that writes 'raised' when asked to come to the front
        window = subprocess.Popen(
            [sys.executable, '-c',
             'import os, signal, sys, time\n'
             # os.write: a print() here could interrupt the print below
             # and fail with "reentrant call" (seen on one CPU)
             'signal.signal(signal.SIGUSR1, lambda *a: os.write(1, b"raised\\n"))\n'
             'print("ready", flush=True)\n'
             'time.sleep(30)\n'], stdout=subprocess.PIPE, text=True)
        self.addCleanup(window.wait)
        self.addCleanup(window.kill)
        self.assertEqual(window.stdout.readline(), 'ready\n')
        httppages.client_pid = window.pid
        f, url = self.join()
        self.assertEqual(self.launched, [])
        self.assertIn('already+open', url)
        self.assertEqual(window.stdout.readline(), 'raised\n')
        window.stdout.close()

    def test_closed_window_is_collected(self):
        import subprocess
        window = subprocess.Popen([sys.executable, '-c', 'pass'])
        os.waitid(os.P_PID, window.pid, os.WEXITED | os.WNOWAIT)
        httppages.client_pid = window.pid
        f, url = self.join()
        self.assertEqual(len(self.launched), 1)
        self.assertIsNone(httppages.client_pid)   # no zombie left
        self.assertRaises(ChildProcessError, os.waitpid, window.pid, 0)


class JoinThroughMetaServer(unittest.TestCase):
    """A local game that a client here joined through a meta-server (its
    answer to the ping says which): joined through that meta-server."""

    setUp = OneWindow.setUp

    def test_meta_server_of_the_answer(self):
        pages = FakePages({})
        pages.metaserverpage = lambda headers: 'http://meta.example/?x=1'
        httppages.PageServer.joinloader(
            pages, {}, host=['203.0.113.7'], port=['8000'],
            meta=['meta.example.org:8055'])
        args, = self.launched
        self.assertEqual(args[1:2], ['--metaserver=meta.example.org:8055'])
        self.assertNotIn('-m', args)
        self.assertEqual(args[-1], '203.0.113.7:8000')

    def test_bad_meta_server(self):
        pages = FakePages({})
        for bad in ('x y:8055', 'meta.example.org', 'meta.example.org:x'):
            self.assertRaises(HTTPRequestError, httppages.PageServer.joinloader,
                              pages, {}, host=['203.0.113.7'], port=['8000'],
                              meta=[bad])
        self.assertEqual(self.launched, [])


class StopClosesWindow(unittest.TestCase):

    def test_stop_closes_the_game_window(self):
        import subprocess
        window = subprocess.Popen([sys.executable, '-c',
                                   'import time; time.sleep(30)'])
        self.addCleanup(window.wait)
        httppages.client_pid = window.pid
        self.addCleanup(setattr, httppages, 'client_pid', None)
        httppages.close_client()
        self.assertIsNone(httppages.client_pid)
        self.assertRaises(ChildProcessError, os.waitpid, window.pid, 0)

    def test_nothing_to_close(self):
        httppages.client_pid = None
        httppages.close_client()          # no error


class ConfigFile(unittest.TestCase):

    def test_config_file_is_data_not_code(self):
        fd, name = tempfile.mkstemp()
        os.close(fd)
        self.addCleanup(os.unlink, name)
        marker = name + '.ran'
        with open(name, 'w') as f:
            f.write("__import__('os').system('touch %s')" % marker)
        pages = FakePages({})
        pages.filename = name
        self.assertEqual(httppages.PageServer.loadoptionfile(pages), {})
        self.assertFalse(os.path.exists(marker))
        with open(name, 'w') as f:
            f.write(repr({'*': {'lives': '3'}}))
        self.assertEqual(httppages.PageServer.loadoptionfile(pages),
                         {'*': {'lives': '3'}})


class TempFiles(unittest.TestCase):

    def test_private_temp_directory(self):
        import caching
        path = caching.mktemp('.wav')
        mode = stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode)
        self.assertEqual(mode, 0o700)
        self.assertTrue(os.path.basename(os.path.dirname(path))
                        .startswith('bub-n-bros-'))


class Ports(unittest.TestCase):
    """--port: a port type that does not exist, or a bad number, is an
    error that says so, on the command line and on the Options page."""

    def run_script(self, script, *args):
        import subprocess
        return subprocess.run([sys.executable, os.path.join(ROOT, *script)]
                              + list(args), capture_output=True, text=True,
                              timeout=30)

    def test_server(self):
        for arg, says in [('BROADCAST=18000', 'unknown port type'),
                          ('LISTEN=x', 'bad port number'),
                          ('HTTP=70000', 'bad port number'),
                          ('PING=0', 'bad port number')]:
            p = self.run_script(('bubbob', 'bb.py'), '--port', arg,
                                'levels/Levels.bin')
            self.assertEqual(p.returncode, 1, arg)
            self.assertIn('bb.py: %s in --port %s' % (says, arg), p.stderr)
            self.assertNotIn('Traceback', p.stderr)

    def test_client(self):
        for arg, says in [('LISTEN=8000', 'unknown port type'),
                          ('UDP=x', 'bad port number'),
                          ('TCP=0', 'bad port number'), ('99999', 'bad port number')]:
            p = self.run_script(('display', 'Client.py'), '--port', arg,
                                '127.0.0.1:1')
            self.assertEqual(p.returncode, 2, arg)
            self.assertIn('Client.py: %s in --port %s' % (says, arg),
                          p.stderr)
            self.assertNotIn('connecting to', p.stderr)

    def test_page_gives_the_client_its_ports_only(self):
        pages = FakePages({'port_CLIENT': '40123', 'port_BACK': '40124',
                           'port_LISTEN': '8000', 'port_HTTP': '8001'})
        args = pages.buildclientoptions()
        ports = [args[i + 1] for i, a in enumerate(args) if a == '--port']
        self.assertEqual(sorted(ports), ['TCP=40124', 'UDP=40123'])

    def test_page_bad_client_port(self):
        for value in ('abc', '0', '70000'):
            with self.subTest(value=value):
                pages = FakePages({'port_CLIENT': value})
                self.assertRaises(HTTPRequestError, pages.buildclientoptions)

    def test_page_server_ports(self):
        import msgstruct
        saved = dict(msgstruct.PORTS)
        def restore():
            msgstruct.PORTS.clear()
            msgstruct.PORTS.update(saved)
        self.addCleanup(restore)
        pages = FakePages({'port_LISTEN': '8100', 'port_HTTP': 'x',
                           'port_CLIENT': '40123'})
        pages.cmdlineports = {}
        self.assertRaises(HTTPRequestError,
                          httppages.PageServer.reloadports, pages)
        self.assertEqual(msgstruct.PORTS, {'LISTEN': 8100})


class DataChannel(unittest.TestCase):
    """The Options page's choice for the frames: always over UDP (-u),
    always in the game's connection (-t), or autodetected."""

    def test_choices(self):
        for value, option in [('udp', ['--udp']), ('tcp', ['--tcp']),
                              ('auto', [])]:
            args = FakePages({'datachannel': value}).buildclientoptions()
            self.assertEqual([a for a in args if a in ('--udp', '--tcp')],
                             option, value)

    def test_page_saves_what_it_reads(self):
        with open(os.path.join(ROOT, 'http2', 'data', 'options.html')) as f:
            page = f.read()
        for value in ('udp', 'tcp', 'auto'):
            self.assertIn('"datachannel", "%s"' % value, page)
        self.assertNotIn('ucp', page)


if __name__ == '__main__':
    unittest.main()
