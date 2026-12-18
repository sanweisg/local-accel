# -*- coding: utf-8 -*-
"""mitmproxy 插件：把经过代理的媒体下载链接记到 captured_urls.txt"""
import os
import re
import time

LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "captured_urls.txt")
MEDIA = re.compile(r"\.(m3u8|mp4|flv|ts|mkv|m4s|mpd)(\?|$)", re.I)


def response(flow):
    try:
        url = flow.request.pretty_url
        if MEDIA.search(url):
            with open(LOG, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%H:%M:%S')}\t{flow.request.method}\t"
                        f"{flow.response.status_code}\t{url}\n")
    except Exception:
        pass
