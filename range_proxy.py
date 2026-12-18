#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
range_proxy.py — 本地 HTTP 代理：把软件发出的单个 Range 请求拆成 N 条并发连接向上游要数据，
再按顺序拼回给软件。只处理明文 HTTP（Steam CDN 等），不做 HTTPS 中间人。

用法:
  python range_proxy.py --port 8888 --conns 8
  然后把系统代理或软件代理设为 127.0.0.1:8888
"""
import argparse
import http.client
import http.server
import socketserver
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

BLOCK = 512 * 1024          # 每个上游请求的块大小
SKIP_REQ_HEADERS = {"range", "proxy-connection", "connection", "host",
                    "accept-encoding", "if-modified-since", "if-none-match"}
SKIP_RESP_HEADERS = {"content-length", "content-range", "transfer-encoding",
                     "connection", "keep-alive", "accept-ranges"}


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    conns = 8
    timeout = 30

    def log_message(self, fmt, *args):
        pass

    def do_CONNECT(self):
        self.send_response(501, "HTTPS not supported: plain HTTP only")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ---------- 上游请求 ----------
    def _upstream(self, host, port, path, headers, rng=None):
        h = dict(headers)
        if rng:
            h["Range"] = rng
        h["Connection"] = "close"
        c = http.client.HTTPConnection(host, port, timeout=self.timeout)
        c.request("GET", path, headers=h)
        r = c.getresponse()
        return c, r

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        if not u.scheme:
            self.send_error(400, "use this as an HTTP proxy (absolute URL required)")
            return
        if u.scheme != "http":
            self.send_error(501, "HTTPS not supported: plain HTTP only")
            return
        host = u.hostname
        port = u.port or 80
        path = (u.path or "/") + ("?" + u.query if u.query else "")
        fwd = {k: v for k, v in self.headers.items()
               if k.lower() not in SKIP_REQ_HEADERS}
        fwd["Host"] = self.headers.get("Host", u.netloc)

        # 客户端要的范围
        cr = self.headers.get("Range")
        want_start = want_end = None
        if cr and cr.startswith("bytes="):
            a, _, b = cr[6:].partition("-")
            try:
                want_start = int(a) if a else 0
                want_end = int(b) if b else None
            except ValueError:
                want_start = want_end = None

        # 探测：总长度 / 是否支持 Range
        try:
            c0, r0 = self._upstream(host, port, path, fwd,
                                    "bytes=%s-%s" % (want_start if want_start is not None else 0,
                                                     want_end if want_end is not None else ""))
            status0 = r0.status
            ctype = r0.getheader("Content-Type", "application/octet-stream")
            total = None
            if status0 == 206:
                crh = r0.getheader("Content-Range", "")
                if "/" in crh and crh.rsplit("/", 1)[1].isdigit():
                    total = int(crh.rsplit("/", 1)[1])
            elif status0 == 200:
                cl = r0.getheader("Content-Length")
                total = int(cl) if cl and cl.isdigit() else None
            # 服务器不支持 Range 或长度未知 → 直接透传这次响应
            if status0 != 206 or total is None:
                self._passthrough(status0, r0, ctype)
                c0.close()
                return
            r0.close()
            c0.close()
        except Exception as e:
            self.send_error(502, f"upstream error: {e}")
            return

        start = 0 if want_start is None else want_start
        end = total - 1 if want_end is None else min(want_end, total - 1)
        if end < start:
            self.send_error(416, "bad range")
            return
        length = end - start + 1

        # 分块
        blocks = []
        p = start
        while p <= end:
            q = min(end, p + BLOCK - 1)
            blocks.append((p, q))
            p = q + 1
        n = min(self.conns, len(blocks))

        self.send_response(206 if cr else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        if cr:
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
        self.end_headers()

        # 顺序取块，并发预取 n 个
        try:
            with ThreadPoolExecutor(max_workers=n) as ex:
                pending = {}
                nxt = 0
                # 预取前 n 块
                while nxt < len(blocks) and nxt < n:
                    pending[nxt] = ex.submit(self._fetch, host, port, path, fwd, blocks[nxt])
                    nxt += 1
                for i in range(len(blocks)):
                    data = pending.pop(i).result()
                    self.wfile.write(data)
                    if nxt < len(blocks):
                        pending[nxt] = ex.submit(self._fetch, host, port, path, fwd, blocks[nxt])
                        nxt += 1
                self.wfile.flush()
        except Exception as e:
            log(f"stream error: {e}")

    def _fetch(self, host, port, path, fwd, rng):
        a, b = rng
        for attempt in range(3):
            try:
                c, r = self._upstream(host, port, path, fwd, f"bytes={a}-{b}")
                data = r.read()
                c.close()
                if r.status in (206, 200) and len(data) == b - a + 1:
                    return data
            except Exception:
                pass
            time.sleep(0.5 * (attempt + 1))
        raise RuntimeError(f"block {a}-{b} failed")

    def _passthrough(self, status, r, ctype):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        cl = r.getheader("Content-Length")
        if cl:
            self.send_header("Content-Length", cl)
        else:
            self.send_header("Connection", "close")
        self.end_headers()
        while True:
            chunk = r.read(65536)
            if not chunk:
                break
            self.wfile.write(chunk)


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8888)
    ap.add_argument("--conns", type=int, default=8)
    a = ap.parse_args()
    Handler.conns = a.conns
    srv = Server(("127.0.0.1", a.port), Handler)
    log(f"range proxy on 127.0.0.1:{a.port}, conns={a.conns}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
