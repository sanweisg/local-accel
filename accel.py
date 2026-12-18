#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
accel.py — 本机多连接下载加速器（无服务器、纯本地）

用法:
  python accel.py grab <URL> [-n 16] [-o 输出文件]
  python accel.py sniff            # 启动抓包，收集软件里的媒体链接
  python accel.py steam <appid>    # 生成 Steam DepotDownloader 多线程命令

原理: 服务器按「单连接」限速时，用多连接/多分片把带宽抢回来。
      服务器按「账号」限速时，本工具无效（任何本机工具都无效）。
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urljoin, urlparse

try:
    import requests
except ImportError:
    print("缺少 requests: pip install requests")
    sys.exit(1)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
HERE = os.path.dirname(os.path.abspath(__file__))


def human(n):
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return f"{n:.1f}{u}" if u != "B" else f"{int(n)}B"
        n /= 1024


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


# ---------------------------------------------------------------- 直链下载
def download_direct(url, out, conns=16, headers=None):
    """直链: 优先 aria2c 多连接，没有就用纯 Python 分段多线程。"""
    headers = headers or {}
    aria2 = shutil.which("aria2c")
    if aria2:
        out_abs = os.path.abspath(out)
        out_dir, out_name = os.path.split(out_abs)
        cmd = [aria2, "-x", str(conns), "-s", str(conns), "-k", "1M",
               "--console-log-level=warn", "--summary-interval=1",
               "--allow-overwrite=true", "--auto-file-renaming=false",
               "--dir", out_dir, "-o", out_name, url]
        for k, v in headers.items():
            cmd.insert(1, f"--header={k}: {v}")
        log(f"aria2c 多连接下载 ({conns} 连接): {url}")
        return subprocess.call(cmd)

    # 纯 Python 兜底：Range 分段
    log(f"aria2c 未找到，使用内置分段下载 ({conns} 线程)")
    s = requests.Session()
    s.headers.update({"User-Agent": UA, **headers})
    r = s.get(url, stream=True, timeout=30)
    r.raise_for_status()
    total = int(r.headers.get("Content-Length", 0))
    accept_ranges = r.headers.get("Accept-Ranges", "").lower() == "bytes"
    if not total or not accept_ranges:
        with open(out, "wb") as f:
            for chunk in r.iter_content(1 << 16):
                f.write(chunk)
        return 0
    r.close()
    part = total // conns + 1
    done = [0]
    lock = threading.Lock()

    def fetch(i):
        start, end = i * part, min(total - 1, (i + 1) * part - 1)
        if start > end:
            return
        for attempt in range(3):
            try:
                rr = s.get(url, headers={"Range": f"bytes={start}-{end}"}, timeout=60)
                rr.raise_for_status()
                with lock:
                    f = open(out, "r+b")
                    f.seek(start)
                    for c in rr.iter_content(1 << 16):
                        f.write(c)
                        with lock:
                            done[0] += len(c)
                    f.close()
                return
            except Exception as e:
                if attempt == 2:
                    raise
                time.sleep(1)

    with open(out, "wb") as f:
        f.truncate(total)
    with ThreadPoolExecutor(max_workers=conns) as ex:
        list(ex.map(fetch, range(conns)))
    return 0


# ---------------------------------------------------------------- HLS 下载
def _get_text(s, url):
    r = s.get(url, timeout=30)
    r.raise_for_status()
    return r.text


def download_hls(url, out, workers=8, headers=None, keep_ts=False):
    """m3u8: 并行拉分片，AES-128 本地解密，ffmpeg 封装 mp4。"""
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    s = requests.Session()
    s.headers.update({"User-Agent": UA, **(headers or {})})
    text = _get_text(s, url)
    base = url

    # master playlist -> 选最高码率
    if "#EXT-X-STREAM-INF" in text:
        best, best_bw = None, -1
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        for i, l in enumerate(lines):
            if l.startswith("#EXT-X-STREAM-INF"):
                m = re.search(r"BANDWIDTH=(\d+)", l)
                bw = int(m.group(1)) if m else 0
                if i + 1 < len(lines) and not lines[i + 1].startswith("#"):
                    if bw > best_bw:
                        best_bw, best = bw, lines[i + 1]
        if best:
            url = urljoin(base, best)
            base = url
            text = _get_text(s, url)
            log(f"选中码率 {best_bw/1000:.0f} kbps")

    lines = [l.strip() for l in text.splitlines()]
    keys = {}          # key uri -> bytes
    seq = 0
    cur_key = None
    cur_iv = None
    segments = []      # (url, key_bytes_or_None, iv_or_None)
    init = None
    for l in lines:
        if l.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            seq = int(l.split(":", 1)[1])
        elif l.startswith("#EXT-X-KEY:"):
            if "METHOD=NONE" in l:
                cur_key = None
            else:
                m = re.search(r'URI="([^"]+)"', l)
                if m:
                    ku = urljoin(base, m.group(1))
                    if ku not in keys:
                        kr = s.get(ku, timeout=30)
                        kr.raise_for_status()
                        keys[ku] = kr.content
                    cur_key = keys[ku]
                ivm = re.search(r'IV=0x([0-9a-fA-F]+)', l)
                cur_iv = bytes.fromhex(ivm.group(1).zfill(32)) if ivm else None
        elif l.startswith("#EXT-X-MAP:"):
            m = re.search(r'URI="([^"]+)"', l)
            if m:
                init = urljoin(base, m.group(1))
        elif l and not l.startswith("#"):
            segments.append((urljoin(base, l), cur_key, cur_iv, seq))
            seq += 1

    if not segments:
        log("不是有效的 m3u8，退回直链模式")
        return download_direct(url, out, conns=workers, headers=headers)

    total = len(segments)
    log(f"HLS: {total} 个分片，{workers} 线程并行")

    tmp = tempfile.mkdtemp(prefix="accel_hls_")
    done = [0]
    lock = threading.Lock()
    seg_files = [None] * total

    def fetch(i):
        su, key, iv, mseq = segments[i]
        for attempt in range(4):
            try:
                rr = s.get(su, timeout=60)
                rr.raise_for_status()
                data = rr.content
                if key is not None:
                    if iv is None:
                        iv = mseq.to_bytes(16, "big")
                    c = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
                    dec = c.update(data) + c.finalize()
                    pad = dec[-1]
                    if 1 <= pad <= 16 and dec[-pad:] == bytes([pad]) * pad:
                        dec = dec[:-pad]
                    data = dec
                p = os.path.join(tmp, f"{i:06d}.ts")
                with open(p, "wb") as f:
                    f.write(data)
                seg_files[i] = p
                with lock:
                    done[0] += 1
                    if done[0] % max(1, total // 20) == 0 or done[0] == total:
                        log(f"分片 {done[0]}/{total}")
                return
            except Exception:
                if attempt == 3:
                    raise
                time.sleep(1 + attempt)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(fetch, range(total)))

    merged = os.path.join(tmp, "merged.ts")
    with open(merged, "wb") as w:
        if init:
            w.write(s.get(init, timeout=60).content)
        for p in seg_files:
            with open(p, "rb") as r:
                shutil.copyfileobj(r, w, 1 << 20)

    if keep_ts or not shutil.which("ffmpeg"):
        shutil.copyfile(merged, out)
        log(f"已保存: {out}")
    else:
        log("ffmpeg 封装为 mp4 ...")
        rc = subprocess.call(["ffmpeg", "-y", "-loglevel", "error",
                              "-i", merged, "-c", "copy", out])
        if rc != 0:
            shutil.copyfile(merged, out)
            log("封装失败，已保留 ts")
        else:
            log(f"已保存: {out}")
    shutil.rmtree(tmp, ignore_errors=True)
    return 0


# ---------------------------------------------------------------- 入口
def guess_name(url):
    p = urlparse(url)
    name = os.path.basename(p.path) or "download.bin"
    if not os.path.splitext(name)[1]:
        name += ".mp4"
    return name


def cmd_grab(args):
    url = args.url
    out = args.output or guess_name(url)
    headers = {}
    for h in args.header or []:
        k, _, v = h.partition(":")
        headers[k.strip()] = v.strip()
    is_hls = ".m3u8" in url.lower()
    if not is_hls:
        # 探测 Content-Type，有些 m3u8 不带扩展名
        try:
            r = requests.get(url, stream=True, timeout=20,
                             headers={"User-Agent": UA, **headers})
            ct = r.headers.get("Content-Type", "")
            r.close()
            is_hls = "mpegurl" in ct.lower()
        except Exception:
            pass
    if is_hls:
        return download_hls(url, out, workers=args.threads, headers=headers)
    return download_direct(url, out, conns=args.threads, headers=headers)


def cmd_sniff(args):
    addon = os.path.join(HERE, "mitm_addon.py")
    mitm = shutil.which("mitmweb") or shutil.which("mitmproxy")
    if not mitm:
        print("未安装 mitmproxy。先执行: pip install mitmproxy")
        print("然后重新运行: python accel.py sniff")
        return 1
    log("抓包启动: 系统代理设为 127.0.0.1:8080，然后打开目标软件下载")
    log(f"抓到的媒体链接写入: {os.path.join(HERE, 'captured_urls.txt')}")
    return subprocess.call([mitm, "-s", addon, "--listen-port", "8080"])


def cmd_steam(args):
    print("Steam 多线程下载（需要账号拥有该游戏）:")
    print(f"  DepotDownloader -app {args.appid} -max-downloads 16")
    print("DepotDownloader 下载: https://github.com/SteamRE/DepotDownloader/releases")


def cmd_proxy(args):
    import range_proxy
    range_proxy.Handler.conns = args.conns
    srv = range_proxy.Server(("127.0.0.1", args.port), range_proxy.Handler)
    log(f"range proxy on 127.0.0.1:{args.port}, conns={args.conns}")
    log("把系统代理或软件代理设为 127.0.0.1:%d（只支持明文 HTTP）" % args.port)
    srv.serve_forever()


def main():
    ap = argparse.ArgumentParser(description="本机多连接下载加速器")
    sub = ap.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("grab", help="加速下载一个链接（自动识别 m3u8 / 直链）")
    g.add_argument("url")
    g.add_argument("-n", "--threads", type=int, default=16)
    g.add_argument("-o", "--output")
    g.add_argument("-H", "--header", action="append", help="额外请求头，可重复")
    g.set_defaults(func=cmd_grab)

    s = sub.add_parser("sniff", help="启动 mitmproxy 抓软件里的媒体链接")
    s.set_defaults(func=cmd_sniff)

    st = sub.add_parser("steam", help="生成 Steam 多线程下载命令")
    st.add_argument("appid")
    st.set_defaults(func=cmd_steam)

    p = sub.add_parser("proxy", help="启动本地 Range 拆分代理（软件内下载加速）")
    p.add_argument("--port", type=int, default=8888)
    p.add_argument("--conns", type=int, default=8)
    p.set_defaults(func=cmd_proxy)

    a = ap.parse_args()
    sys.exit(a.func(a) or 0)


if __name__ == "__main__":
    main()
