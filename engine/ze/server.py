"""Loopback-only, sequential OpenAI-compatible transport. CPU and GPU stay on their owner thread."""
import contextlib
import http.server
import json
import select
import socket
from socketserver import ThreadingMixIn
import sys
from threading import BoundedSemaphore, Thread
import urllib.parse

from . import MODEL, __version__


def encode(value):
    return json.dumps(value,ensure_ascii=False,allow_nan=False,separators=(",",":")).encode()


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "ZaryaEngine/"+__version__
    sys_version = ""

    def log_message(self,*args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(20)

    def local(self):
        port=self.server.server_port
        return (self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}") and
                "Origin" not in self.headers and "Transfer-Encoding" not in self.headers)

    def head(self,code,kind,size=None):
        self.send_response(code)
        self.send_header("Content-Type",kind)
        self.send_header("Cache-Control","no-store")
        if size is not None:
            self.send_header("Content-Length",str(size))
        self.send_header("Connection","close")
        self.end_headers()

    def respond(self,code,body):
        data=encode(body)
        self.head(code,"application/json",len(data))
        self.wfile.write(data)

    def do_GET(self):
        if not self.local():
            return self.respond(403,{"error":"Local requests only"})
        s=self.server.session
        if self.path=="/health":
            return self.respond(200,self.server.health())
        if self.path=="/v1/models":
            row=dict(id=MODEL,object="model",owned_by="zarya",max_model_len=s.plan.context)
            return self.respond(200,dict(object="list",data=[row]))
        self.respond(404,{"error":"Unknown route"})

    def do_POST(self):
        if not self.local():
            return self.respond(403,{"error":"Local requests only"})
        if self.path!="/v1/chat/completions":
            return self.respond(404,{"error":"Unknown route"})
        s=self.server.request_session(self.connection)
        streaming=False
        try:
            n=int(self.headers.get("Content-Length","0"))
            if not 0<n<=32<<20 or self.headers.get_content_type()!="application/json":
                raise ValueError("Expected application/json up to 32 MiB")
            body=json.loads(self.rfile.read(n))
            if not isinstance(body,dict) or type(body.get("stream",False)) is not bool:
                raise ValueError("Expected request object")
            if not body.get("stream"):
                return self.respond(200,s.complete(body))
            progress = self.headers.get_all("X-Zarya-Progress") == ["1"] and getattr(s,"token_backend",False)
            with contextlib.closing(s.run(body,progress=True) if progress else s.run(body)) as stream:
                for obj in stream:
                    if not streaming:
                        self.head(200,"text/event-stream")
                        streaming=True
                    self.wfile.write(b"data: "+encode(obj)+b"\n\n")
                if not streaming:
                    raise RuntimeError("No response")
                self.wfile.write(b"data: [DONE]\n\n")
        except (ConnectionError,TimeoutError):
            s.reset()
        except Exception as exc:
            invalid=isinstance(exc,(ValueError,KeyError,TypeError,OverflowError,RecursionError))
            code=400 if invalid else 500
            # Do not put user content, model text or filesystem paths in diagnostics.
            print("Request failed:",type(exc).__name__,file=sys.stderr,flush=True)
            msg={"error":{"message":"Unsupported or malformed request" if invalid else "Inference failed",
                          "type":type(exc).__name__}}
            if streaming:
                self.wfile.write(b"data: "+encode(msg)+b"\n\n")
            else:
                self.respond(code,msg)


class Server(http.server.HTTPServer):
    allow_reuse_address=False

    def __init__(self,session,port):
        if type(port)!=int or (port and not 1024<=port<65536):
            raise ValueError("Invalid loopback port")
        self.session=session
        super().__init__(("127.0.0.1",port),Handler)

    def server_bind(self):
        if hasattr(socket,"SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        super().server_bind()

    def handle_error(self,*args):
        print("Disconnected client",file=sys.stderr)

    def request_session(self, connection):
        return self.session

    def health(self):
        return self.session.describe()


class BatchServer(ThreadingMixIn, Server):
    daemon_threads = True

    def __init__(self, scheduler, port):
        self.scheduler = scheduler
        self.connections = BoundedSemaphore(scheduler.capacity * 2)
        super().__init__(scheduler.new_session(lambda: False), port)

    def process_request(self, request, client_address):
        if not self.connections.acquire(blocking=False):
            try:
                request.settimeout(.05)
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.connections.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.connections.release()

    def request_session(self, connection):
        def disconnected():
            try:
                readable, _, _ = select.select([connection], [], [], 0)
                return bool(readable) and not connection.recv(1, socket.MSG_PEEK)
            except OSError:
                return True

        return self.scheduler.new_session(disconnected)

    def health(self):
        return dict(super().health(), slots=self.scheduler.capacity, requests=self.scheduler.completed)

    def run_on_owner_thread(self):
        acceptor = Thread(target=self.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
        acceptor.start()
        try:
            while acceptor.is_alive():
                self.scheduler.tick()
            raise RuntimeError("HTTP acceptor stopped")
        finally:
            try:
                self.scheduler.close()
            finally:
                self.shutdown()
                acceptor.join()
