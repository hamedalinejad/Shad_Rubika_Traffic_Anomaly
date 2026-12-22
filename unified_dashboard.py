"""One public dashboard; isolated V4 engine on an ephemeral loopback port."""
import argparse, base64, hmac, os, re, secrets, subprocess, sys, threading, webbrowser
from pathlib import Path
from urllib.parse import urlsplit, unquote
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
ROOT = Path(__file__).resolve().parent

def main():
    p=argparse.ArgumentParser(); p.add_argument('--host',default=os.getenv('DASHBOARD_HOST','127.0.0.1')); p.add_argument('--port',type=int,default=int(os.getenv('DASHBOARD_PORT','8765'))); p.add_argument('--open',action='store_true'); p.add_argument('--auto-port',action='store_true'); p.add_argument('positional',nargs='?',type=int); a=p.parse_args(); a.port=a.positional or a.port
    if a.auto_port:
        import socket
        for port in range(a.port,min(a.port+30,65536)):
            with socket.socket() as sock:
                try: sock.bind((a.host,port))
                except OSError: continue
                a.port=port; break
        else: p.error('No free dashboard port')
    os.environ.update(DASHBOARD_HOST=a.host,DASHBOARD_PORT=str(a.port))
    sys.path.insert(0,str(ROOT/'legacy-react/web-dashboard'))
    sys.path.insert(0,str(ROOT/'legacy-react'))
    sys.path[:] = [x for x in sys.path if Path(x or os.getcwd()).resolve() != ROOT]
    import server as legacy
    legacy._validate_remote_security(a.host,legacy.API_TOKEN,legacy.ALLOWED_ORIGINS)
    token=secrets.token_urlsafe(32); env=dict(os.environ,DASHBOARD_API_TOKEN=token,PYTHONUNBUFFERED='1')
    child=subprocess.Popen([sys.executable,str(ROOT/'v4_engine.py'),'--host','127.0.0.1','--port','0'],cwd=ROOT,env=env,stdout=subprocess.PIPE,text=True)
    try:
        line=child.stdout.readline(); match=re.search(r'http://127\.0\.0\.1:(\d+)/',line)
        if not match: raise RuntimeError('V4 engine failed to start: '+line)
        threading.Thread(target=lambda: [None for _ in child.stdout],daemon=True).start()
        upstream='http://127.0.0.1:'+match.group(1); auth='Basic '+base64.b64encode(('monitor:'+token).encode()).decode()
        public_basic='Basic '+base64.b64encode(('monitor:'+legacy.API_TOKEN).encode()).decode()
        class Unified(legacy.DashboardHandler):
            def _authorize_api_request(self,path,*,write=False):
                if legacy.API_TOKEN and hmac.compare_digest(self.headers.get('Authorization',''),public_basic):
                    self.headers.replace_header('Authorization','Bearer '+legacy.API_TOKEN)
                return super()._authorize_api_request(path,write=write)
            def gate(self):
                if not legacy.API_TOKEN: return True
                header=self.headers.get('Authorization','')
                if hmac.compare_digest(header,public_basic) or (self.path.startswith('/api/') and hmac.compare_digest(header,'Bearer '+legacy.API_TOKEN)): return True
                self.send_response(401); self.send_header('WWW-Authenticate','Basic realm="TrafficWatch"'); self.send_header('Content-Length','0'); self.end_headers(); return False
            def end_headers(self):
                if urlsplit(self.path).path.startswith('/v4/'):
                    self.send_header('X-Frame-Options','SAMEORIGIN'); self.send_header('Content-Security-Policy',"default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'self'; object-src 'none'"); self.send_header('X-Content-Type-Options','nosniff'); self.send_header('Cache-Control','no-store')
                    from http.server import SimpleHTTPRequestHandler
                    SimpleHTTPRequestHandler.end_headers(self)
                else: super().end_headers()
            def translate_path(self,path):
                requested=unquote(urlsplit(path).path); resolved=Path(super().translate_path(path)).resolve(); base=legacy.DIST_DIR.resolve()
                if '..' in requested.split('/') or not resolved.is_relative_to(base) or not (requested in ('/','/index.html','/favicon.svg','/icons.svg','/v4/','/v4/index.html','/v4/app.js','/v4/style.css') or requested.startswith(('/assets/','/fonts/'))): return str(base/'__blocked__')
                return str(resolved)
            def list_directory(self,path): self.send_error(404); return None
            def do_HEAD(self):
                if self.gate(): super().do_HEAD()
            def do_POST(self):
                if self.gate(): super().do_POST()
            def do_GET(self):
                if not self.gate(): return
                path=urlsplit(self.path)
                if path.path in ('/api/v4/status','/api/v4/monitor'):
                    target=upstream+path.path.replace('/api/v4/','/api/',1)+('?' + path.query if path.query else '')
                    try:
                        try: response=urlopen(Request(target,headers={'Authorization':auth}),timeout=20)
                        except HTTPError as exc: response=exc
                        with response: body=response.read(); code=response.code
                    except (OSError,URLError): return self.send_json(503,{'error':'V4 engine unavailable'})
                    self.send_response(code); self.send_header('Content-Type','application/json; charset=utf-8'); self.send_header('Content-Length',str(len(body))); self.end_headers(); self.wfile.write(body); return
                if path.path=='/v4': self.send_response(302); self.send_header('Location','/v4/'); self.end_headers(); return
                super().do_GET()
        legacy.DashboardHandler=Unified
        if a.open: threading.Timer(1,lambda:webbrowser.open(f'http://{a.host}:{a.port}/')).start()
        legacy.main()
    finally:
        child.terminate()
        try: child.wait(timeout=5)
        except subprocess.TimeoutExpired: child.kill(); child.wait()
if __name__=='__main__': main()
