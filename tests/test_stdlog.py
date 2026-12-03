"""The game server's log file keeps only its last part.  No network."""

import os
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir)
sys.path[:0] = [ROOT, os.path.join(ROOT, 'common')]

import stdlog


class LogSize(unittest.TestCase):

    def test_a_full_log_is_cut_not_fatal(self):
        d = tempfile.mkdtemp()
        name = os.path.join(d, 'BubBob.log')
        self.addCleanup(os.rmdir, d)
        self.addCleanup(os.unlink, name)
        with open(name, 'w') as f:
            f.write('old line é\n' * 4000)      # more than the limit
        log = stdlog.LogFile(name, limitsize=32768)
        print('new line', file=log)
        log.close()
        with open(name, encoding='utf-8') as f:
            data = f.read()
        self.assertTrue(data.startswith('(...)'))
        self.assertTrue(data.endswith('new line\n'))
        self.assertLess(len(data.encode()), 32768)


class TimeStamps(unittest.TestCase):

    def test_lines_get_the_time_and_stay_whole(self):
        import io, threading
        out = io.StringIO()
        log = stdlog.TimeStamps(out)
        def talk(n):
            for i in range(200):
                print('thread', n, 'line', i, file=log)
        threads = [threading.Thread(target=talk, args=(n,)) for n in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        print('no end yet', end='', file=log)
        lines = out.getvalue().split('\n')
        self.assertEqual(lines.pop(), '')       # what is not ended waits
        self.assertEqual(len(lines), 800)
        for line in lines:
            self.assertRegex(line, r'^\[\d\d:\d\d:\d\d\] thread \d line \d+$')
        print('', file=log)
        self.assertTrue(out.getvalue().endswith('] no end yet\n'))


if __name__ == '__main__':
    unittest.main()
