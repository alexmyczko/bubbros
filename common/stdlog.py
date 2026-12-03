import sys, os, threading
from time import localtime, ctime, strftime


class LogFile:
    
    def __init__(self, filename=None, limitsize=32768):
        if filename is None:
            filename = sys.argv[0]
            if filename.endswith('.py'):
                filename = filename[:-3]
            filename += '.log'
        self.limitsize = limitsize
        if not self._open(filename):
            import tempfile
            filename = os.path.join(tempfile.gettempdir(),
                                    os.path.basename(filename))
            if not self._open(filename):
                self.f = self.filename = None
        self.lasttime = None

    def close(self):
        if self.f is not None:
            self.f.close()
            self.f = None

    def __bool__(self):
        return self.f is not None

    def _open(self, filename):
        try:
            self.f = open(filename, 'r+', 1)
            self.f.seek(0, 2)
        except IOError:
            # The open r+ might have failed simply because the file
            # does not exist. Try to create it.
            try:
                self.f = open(filename, 'w+', 1)
            except (OSError, IOError):
                return 0
        except OSError:
            return 0
        self.filename = filename
        if self.f.tell() > 0:
            print(file=self.f)
            print('='*44, file=self.f)
        return 1

    def _check(self):
        if self.f is None:
            return 0
        lt = localtime()
        if lt[:4] != self.lasttime:
            self.lasttime = lt[:4]
            if self.f.tell() >= self.limitsize:
                # keep the second half.  A text file cannot seek back from
                # where it is, so read that half in binary
                self.f.flush()
                with open(self.filename, 'rb') as g:
                    g.seek(-(self.limitsize>>1), 2)
                    data = g.read().decode('utf-8', 'replace')
                self.f.seek(0)
                self.f.write('(...)' + data)
                self.f.truncate()
            self.f.write('========= %s =========\n' % ctime())
        return 1

    def write(self, data):
        if self._check():
            self.f.write(data)

    def writelines(self, data):
        if self._check():
            self.f.writelines(data)

    def flush(self):
        if self._check():
            self.f.flush()


class Logger:
    stdout_captured = 0
    stderr_captured = 0
    
    def __init__(self, f):
        self.targets = [f]

    def capture_stdout(self):
        if not Logger.stdout_captured:
            self.targets.append(sys.stdout)
            sys.stdout = self
            Logger.stdout_captured = 1

    def capture_stderr(self):
        if not Logger.stderr_captured:
            self.targets.append(sys.stderr)
            sys.stderr = self
            Logger.stderr_captured = 1

    def write(self, data):
        for f in self.targets:
            f.write(data)

    def writelines(self, data):
        for f in self.targets:
            f.writelines(data)

    def flush(self):
        for f in self.targets:
            f.flush()


class TimeStamps:
    """Starts each line with the time, [HH:MM:SS], and writes whole lines
    at once: what several threads print stays apart, in its order."""
    lock = threading.Lock()     # for all of them, as they may share a file

    def __init__(self, f):
        self.f = f
        self.partial = threading.local()    # each thread's unended line

    def write(self, data):
        lines = (getattr(self.partial, 'text', '') + data).split('\n')
        self.partial.text = lines.pop()
        if lines:
            stamp = strftime('[%H:%M:%S] ')
            with TimeStamps.lock:
                self.f.write(''.join(stamp + line + '\n' for line in lines))
                self.f.flush()
        return len(data)

    def flush(self):
        self.f.flush()

    def __getattr__(self, name):
        return getattr(self.f, name)


def timestamps():
    "Put the time on every line of the output and of the errors."
    if not isinstance(sys.stdout, TimeStamps):
        sys.stdout = TimeStamps(sys.stdout)
    if not isinstance(sys.stderr, TimeStamps):
        sys.stderr = TimeStamps(sys.stderr)
