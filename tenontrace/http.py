import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from . import api, pages
from .bounds import IMAGE_BYTES, JSON_BYTES, QUEUE, WORKERS
from .errors import DomainError, require
from .scheduler import Scheduler
from .wire import encode


class Server(ThreadingHTTPServer):
    def server_close(self):
        self.scheduler.close()
        super().server_close()


def make_server(host, port, store, *, quiet=False, workers=WORKERS, queue_limit=QUEUE):
    scheduler = Scheduler(store, workers=workers, limit=queue_limit)
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(15)
            super().setup()

        def log_message(self, fmt, *args):
            if not quiet:
                super().log_message(fmt, *args)

        def send_bytes(self, status, data, media, extra=None):
            self.send_response(status)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
            self.send_header("Cache-Control", "no-store")
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)

        def send_json(self, status, body):
            self.send_bytes(status, encode(body).encode(), "application/json; charset=utf-8")

        def read_body(self, *, binary=False):
            limit = IMAGE_BYTES if binary else JSON_BYTES
            size = self.headers.get("Content-Length", "")
            code = "body_size"
            if not (size.isascii() and size.isdecimal() and len(size) < 10 and 0 < int(size) <= limit):
                raise DomainError(code, "请求体大小超出允许范围或缺少长度。", status=413)
            expected = "application/vnd.sqlite3" if binary else "application/json"
            if self.headers.get_content_type() != expected:
                raise DomainError("content_type", "请求内容类型不受支持。", status=415)
            data = self.rfile.read(int(size))
            require(len(data) == int(size), "body_short", "请求体提前结束。")
            if binary:
                return data
            try:
                payload = json.loads(data.decode("utf-8"), object_pairs_hook=unique_pairs)
                encode(payload).encode("utf-8")
                return payload
            except (ValueError, RecursionError) as exc:
                raise DomainError("json", "需要有效的 UTF-8 JSON 且对象解析不得有重复字段。") from exc

        def do_GET(self):
            self.handle_request()

        def do_POST(self):
            self.handle_request()

        def handle_request(self):
            try:
                authority = self.headers.get("Host", "")
                listener = self.server.server_port
                if authority not in {f"127.0.0.1:{listener}", f"localhost:{listener}"}:
                    raise DomainError("host", "请通过本机工作台地址访问。", status=403)
                path = urlsplit(self.path)
                if self.command == "GET" and (item := pages.asset(path.path)) is not None:
                    data, media = item
                    self.send_bytes(200, data, media + "; charset=utf-8")
                    return
                if not path.path.startswith("/api/"):
                    raise DomainError("endpoint", "此入口不存在。", status=404)
                parts = [unquote(part) for part in path.path[5:].split("/")]
                if self.command == "POST":
                    origin = self.headers.get("Origin")
                    if origin is not None and origin != "http://" + self.headers.get("Host", ""):
                        raise DomainError("origin", "工作台只接收同源浏览器请求。", status=403)
                    result = api.post(store, parts, self.read_body, self.headers, scheduler)
                else:
                    result = api.get(store, parts, parse_qs(path.query, max_num_fields=24))
                if isinstance(result, tuple):
                    identity, data = result
                    self.send_bytes(200, data, "application/vnd.sqlite3", {
                        "Content-Disposition": f'attachment; filename="tenon-{identity[:16]}.sqlite"',
                        "ETag": f'"{identity}"',
                    })
                else:
                    self.send_json(200, result)
            except DomainError as exc:
                self.send_json(exc.status, {"error": exc.payload()})
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                return
            except ValueError:
                self.send_json(400, {"error": {"code": "request", "message": "请求参数格式无效。"}})
            except Exception:
                logging.exception("Unhandled request")
                self.send_json(500, {"error": {"code": "internal", "message": "工作台发生内部错误。"}})

    server = Server((host, port), Handler)
    server.scheduler = scheduler
    return server


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate member")
        result[key] = value
    return result
