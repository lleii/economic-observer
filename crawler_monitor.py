"""Serve the local-only crawler status dashboard."""

import argparse
from errno import EADDRINUSE
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import ProxyHandler, build_opener
import webbrowser


ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8769)
    parser.add_argument('--progress-file', type=Path, default=ROOT / '.crawler-progress.json')
    parser.add_argument('--no-browser', action='store_true')
    args = parser.parse_args()
    dashboard = ROOT / 'crawler-monitor.html'

    class Handler(BaseHTTPRequestHandler):
        server_version = 'EconomicObserverMonitor/1.0'

        def do_GET(self):
            if self.path == '/':
                self.respond(dashboard.read_bytes(), 'text/html; charset=utf-8')
            elif self.path == '/progress.json':
                try:
                    data = args.progress_file.read_bytes()
                except FileNotFoundError:
                    data = b'{"status":"idle"}'
                self.respond(data, 'application/json; charset=utf-8')
            else:
                self.send_error(404)

        def respond(self, data, content_type):
            self.send_response(200)
            self.send_header('Content-Type', content_type)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format, *args):
            pass

    try:
        server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    except OSError as error:
        if error.errno != EADDRINUSE and getattr(error, 'winerror', None) != 10048:
            raise
        url = f'http://127.0.0.1:{args.port}/'
        try:
            with build_opener(ProxyHandler({})).open(url, timeout=1) as response:
                existing_monitor = response.headers.get('Server', '').startswith(Handler.server_version)
        except OSError:
            existing_monitor = False
        if existing_monitor:
            print(url, flush=True)
            if not args.no_browser:
                webbrowser.open(url)
            return
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)

    with server:
        url = f'http://127.0.0.1:{server.server_port}/'
        print(url, flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
