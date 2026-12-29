"""Opens the QL Demo Analyzer reports through a small helper on this PC, so "Show in folder" can open File Explorer
with the exact MP4 selected. Started by "Open Reports.cmd"; closing its window stops it.

  py qla_view.py [reports folder]      (default: Desktop\\qla_reports)

Security (the helper can do exactly one thing besides showing the report pages):
  * listens on 127.0.0.1 only (never on the network), on a random free port
  * serves the reports folder read-only: no folder listings, nothing outside it, no uploads
  * the one action: select an existing .mp4 directly inside qla_reports\\videos or qla_reports\\clips in File
    Explorer. The request names only the folder ("videos" or "clips") and the file name; no paths, programs or
    commands are accepted. The file name must be a plain name ending in .mp4, and the resolved file must sit directly
    in that folder.
  * requests must come from the report pages themselves: the Host and Origin must be this helper's own address, and
    a random per-session key that only the pages can read must match (other websites can neither read it nor send
    it), which also blocks DNS-rebinding tricks
  * a missing file is reported as missing (or as archived by the cleanup, with the date); nothing else is opened
  * nothing is copied, downloaded or created
"""
import json, mimetypes, os, re, secrets, socket, subprocess, sys, threading, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

FOLDERS = ('videos', 'clips')
NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._()+,\'&@#\[\] -]{0,200}\.mp4$')
MAX_BODY = 2048


def check_name(folder, name):
    """None if acceptable, else the reason. Only plain .mp4 names directly inside videos/ or clips/."""
    if folder not in FOLDERS:
        return 'unknown folder'
    if not isinstance(name, str) or not NAME_RE.match(name) or '..' in name or name != name.strip():
        return 'not a plain MP4 file name'
    return None


def resolve(reports, folder, name):
    """(full path, None) for an existing MP4 directly inside reports/folder, or (None, message)."""
    why = check_name(folder, name)
    if why:
        return None, 'Refused: %s.' % why
    base = os.path.realpath(os.path.join(reports, folder))
    path = os.path.realpath(os.path.join(base, name))
    if os.path.dirname(path) != base or os.path.basename(path) != name:
        return None, 'Refused: outside the reports folder.'
    if os.path.isfile(path):
        return path, None
    arch = os.path.join(reports, 'old_media')
    hits = []
    if os.path.isdir(arch):
        for stamp in sorted(os.listdir(arch)):
            if os.path.isfile(os.path.join(arch, stamp, folder, name)):
                hits.append(stamp)
    if hits:
        return None, ('%s was archived by the video cleanup on %s (qla_reports\\old_media\\%s\\%s). It was not opened; '
                      'the page may be older than the cleanup.' % (name, hits[-1].replace('_', ' '), hits[-1], folder))
    return None, 'File not found: %s\\%s (not made yet, or deleted).' % (folder, name)


def explorer_command(path):
    """The exact command line for File Explorer: select this file. Windows paths cannot contain double quotes."""
    if '"' in path or '\n' in path or '\r' in path:
        raise ValueError('bad path')
    return 'explorer.exe /select,"%s"' % path


def reveal(path):
    if os.name == 'nt':
        subprocess.Popen(explorer_command(path))   # a fixed program; no shell is involved
        return True
    return False


class Handler(BaseHTTPRequestHandler):
    server_version = 'qla_view'
    sys_version = ''

    def log_message(self, *a):
        pass

    # ---- checks
    def _host_ok(self):
        return self.headers.get('Host', '') in self.server.hosts

    def _origin_ok(self):
        o = self.headers.get('Origin')
        return o is None or o in self.server.origins

    def _send(self, code, body, ctype='application/json', extra=None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    # ---- pages and videos (read only)
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {'message': 'wrong host'})
        url = urlsplit(self.path)
        if url.path == '/__qla/session':
            if not self._origin_ok() or self.headers.get('Sec-Fetch-Site', 'same-origin') not in ('same-origin', 'none'):
                return self._send(403, {'message': 'not from the report pages'})
            return self._send(200, {'token': self.server.token})
        rel = unquote(url.path).lstrip('/') or 'index.html'
        root = self.server.reports_real
        path = os.path.realpath(os.path.join(root, rel))
        if not (path == root or path.startswith(root + os.sep)) or os.path.isdir(path) or not os.path.isfile(path):
            return self._send(404, b'Not found', 'text/plain')
        self._file(path)

    def _file(self, path):
        size = os.path.getsize(path)
        ctype = mimetypes.guess_type(path)[0] or 'application/octet-stream'
        rng = self.headers.get('Range')
        start, end = 0, size - 1
        code = 200
        if rng:
            m = re.match(r'bytes=(\d*)-(\d*)$', rng.strip())
            if not m or (not m.group(1) and not m.group(2)):
                return self._send(416, b'', 'text/plain', {'Content-Range': 'bytes */%d' % size})
            if m.group(1):
                start = int(m.group(1))
                end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
            else:
                start = max(0, size - int(m.group(2)))
            if start > end or start >= size:
                return self._send(416, b'', 'text/plain', {'Content-Range': 'bytes */%d' % size})
            code = 206
        n = end - start + 1
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(n))
        self.send_header('Accept-Ranges', 'bytes')
        self.send_header('X-Content-Type-Options', 'nosniff')
        if code == 206:
            self.send_header('Content-Range', 'bytes %d-%d/%d' % (start, end, size))
        self.end_headers()
        if self.command == 'HEAD':
            return
        try:
            with open(path, 'rb') as f:
                f.seek(start)
                while n > 0:
                    chunk = f.read(min(n, 1 << 20))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    n -= len(chunk)
        except (ConnectionError, OSError):
            pass

    # ---- the one action
    def do_POST(self):
        if not self._host_ok():
            return self._send(403, {'message': 'wrong host'})
        if urlsplit(self.path).path != '/__qla/reveal':
            return self._send(404, {'message': 'not found'})
        if self.headers.get('Origin') not in self.server.origins:
            return self._send(403, {'message': 'not from the report pages'})
        if not secrets.compare_digest(self.headers.get('X-QLA-Token', ''), self.server.token):
            return self._send(403, {'message': 'session key missing or wrong: reload the page'})
        try:
            n = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            n = -1
        if n <= 0 or n > MAX_BODY:
            return self._send(400, {'message': 'bad request'})
        try:
            req = json.loads(self.rfile.read(n).decode('utf-8'))
            folder, name = req['folder'], req['name']
        except (ValueError, KeyError, TypeError, UnicodeDecodeError):
            return self._send(400, {'message': 'bad request'})
        path, msg = resolve(self.server.reports, folder, name)
        if not path:
            return self._send(404, {'message': msg})
        try:
            ok = self.server.reveal(path)
        except (OSError, ValueError) as ex:
            return self._send(500, {'message': 'File Explorer could not be started: %s' % ex})
        return self._send(200 if ok else 501, {'message': 'ok' if ok else 'Show in folder works on Windows only.',
                                               'path': path})

    def do_OPTIONS(self):    # no cross-site access, ever
        self._send(403, {'message': 'not allowed'})

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS


def make_server(reports, port=0, reveal_fn=reveal):
    srv = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    srv.daemon_threads = True
    p = srv.server_address[1]
    srv.reports = os.path.abspath(reports)
    srv.reports_real = os.path.realpath(reports)
    srv.token = secrets.token_urlsafe(24)
    srv.hosts = {'127.0.0.1:%d' % p, 'localhost:%d' % p}
    srv.origins = {'http://127.0.0.1:%d' % p, 'http://localhost:%d' % p}
    srv.reveal = reveal_fn
    return srv


def main():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    if len(sys.argv) > 1:
        reports = os.path.abspath(sys.argv[1])
    else:
        import run_analyzer as RA
        reports = os.path.join(RA.desktop(), 'qla_reports')
    if not os.path.isfile(os.path.join(reports, 'index.html')):
        sys.exit('No reports found in %s. Run  py run_analyzer.py  first, or give the reports folder.' % reports)
    srv = make_server(reports)
    url = 'http://127.0.0.1:%d/index.html' % srv.server_address[1]
    print('QL Demo Analyzer reports: %s\nOpen in your browser: %s\n'
          'This window keeps "Show in folder" working. Close it (or press Ctrl+C) when you are done.' % (reports, url))
    threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == '__main__':
    main()
