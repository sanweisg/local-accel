#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地验证：模拟单连接限速的服务器，对比 直连 vs 经 range_proxy 多连接 的耗时。"""
import http.server
import os
import socketserver
import subprocess
import sys
import threading
import time
import urllib.request

SIZE = 4 * 1024 * 1024
RATE = 256 * 1024          # 每连接 256 KB/s 限速
DATA = os.urandom(SIZE)
DATA = DATA * 1


class Origin(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        rng = self.headers.get("Range")
        a, b = 0, SIZE - 1
        partial = False
        if rng and rng.startswith("bytes="):
            x, _, y = rng[6:].partition("-")
            a = int(x) if x else 0
            b = int(y) if y else SIZE - 1
            partial = True
        b = min(b, SIZE - 1)
        body = DATA[a:b + 1]
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Accept-Ranges", "bytes")
        if partial:
            self.send_header("Content-Range", f"bytes {a}-{b}/{SIZE}")
        self.end_headers()
        # 限速写出
        step = 64 * 1024
        t0 = time.time()
        sent = 0
        try:
            while sent < len(body):
                self.wfile.write(body[sent:sent + step])
                self.wfile.flush()
                sent += step
                target = sent / RATE
                dt = target - (time.time() - t0)
                if dt > 0:
                    time.sleep(dt)
        except Exception:
            pass


class S(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def fetch(url, proxy=None):
    if proxy:
        h = urllib.request.ProxyHandler({"http": proxy})
        op = urllib.request.build_opener(h)
    else:
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    t = time.time()
    data = op.open(url, timeout=120).read()
    return time.time() - t, data


if __name__ == "__main__":
    srv = S(("127.0.0.1", 18080), Origin)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    proxy = subprocess.Popen([sys.executable, os.path.join(os.path.dirname(__file__), "range_proxy.py"),
                              "--port", "18888", "--conns", "8"])
    time.sleep(1.0)
    try:
        url = "http://127.0.0.1:18080/big.bin"
        t1, d1 = fetch(url)
        print(f"direct : {t1:.1f}s  {len(d1)} bytes  {len(d1)/t1/1024:.0f} KB/s")
        t2, d2 = fetch(url, proxy="http://127.0.0.1:18888")
        print(f"proxy  : {t2:.1f}s  {len(d2)} bytes  {len(d2)/t2/1024:.0f} KB/s")
        print("same data:", d1 == d2 == DATA)
    finally:
        proxy.terminate()
        srv.shutdown()
