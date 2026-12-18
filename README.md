# local-accel

本机多连接下载加速器。纯本机、无服务器、不注入、不 hook。
用**多连接 / 多分片**把服务器按单连接限速的带宽抢回来。

> 边界：服务器按**账号**限速（网盘、会员账号等）时，本工具无效；CPU 不参与传输，多开连接才是唯一杠杆。

## 功能

| 文件 | 作用 |
|---|---|
| `range_proxy.py` | 本地 HTTP 代理：把软件发出的单个 Range 请求拆成 N 条并发连接，按序拼回给软件。适用于任何走明文 HTTP 的软件（如 Steam CDN） |
| `accel.py grab` | 直链走 aria2c 多连接；`.m3u8` 走内置 HLS 并行分片 + AES-128 本地解密 + ffmpeg 封装 |
| `accel.py sniff` | 启动 mitmproxy + `mitm_addon.py`，记录软件发出的媒体链接到 `captured_urls.txt` |
| `accel.py steam` | 生成 Steam DepotDownloader 多线程命令 |
| `accel.py proxy` | 启动本地 Range 拆分代理 |
| `accel_gui.py` | tkinter 图形界面 |
| `test_range_proxy.py` | 自测：模拟单连接限速服务器，对比直连 vs 经代理 |

## 依赖

- Python 3.10+，`pip install requests cryptography`
- 可选：`aria2`（直链多连接）、`ffmpeg`（HLS 封装）、`mitmproxy`（抓包）

## 用法

### 1. 直链 / m3u8

```powershell
python accel.py grab "https://example.com/file.zip" -n 16 -o file.zip
python accel.py grab "https://example.com/playlist.m3u8" -n 16 -o ep5.mp4
```

- 直链：aria2c `-x 16 -s 16`（16 连接分段）
- m3u8：16 线程并行拉分片，AES-128 本地解密，ffmpeg 封装 mp4
- 带请求头：`-H "Cookie: xxx" -H "Referer: https://xxx" -H "User-Agent: xxx"`

### 2. 软件内下载加速（Range 拆分代理）

```powershell
python accel.py proxy --port 8888 --conns 8
```

把系统代理或软件自己的代理设为 `127.0.0.1:8888`。代理拦截明文 HTTP GET：
先探测 `Accept-Ranges`，再把一个 Range 请求拆成 8 个 512KB 的并发 Range 请求向上游要数据，按序拼回。
HTTPS 走 CONNECT 直接返回 501（不装根证书、不做中间人）。

### 3. 抓软件里的下载链接

```powershell
python accel.py sniff
```

1. 系统代理设为 `127.0.0.1:8080`，浏览器打开 `http://mitm.it` 安装并信任证书
2. 在目标软件里点下载
3. 抓到的 `.m3u8/.mp4/.ts/.flv` 链接写入 `captured_urls.txt`
4. 用 `grab -H` 带上抓包里的请求头去下

### 4. Steam

```powershell
python accel.py steam 730
```

### 5. 图形界面

```powershell
python accel_gui.py
```

## 实测

`python test_range_proxy.py`：模拟每连接 256KB/s 限速的 4MB 文件。

| 方式 | 耗时 | 速度 |
|---|---|---|
| 直连 | 15.8s | 260 KB/s |
| 经代理 8 连接 | 1.8s | 2270 KB/s |

数据一致：`same data: True`。

## 原理

下载速度 = min(服务器给单连接的上限 × 连接数, 线路带宽, 你的宽带)。CPU 不参与传输。

- **Range 拆分**：HTTP `Range: bytes=a-b` 允许把文件切段并发拉。服务器按单连接限速时，N 条连接 ≈ N 倍速度。
- **HLS 并行分片**：m3u8 把视频切成小 ts 分片，每片一个请求，天然可多线程拉 + AES-128 本地解密。
- **Steam**：Steam 自己已经多连接；更有效的是换下载地区/CDN 节点、清缓存、DepotDownloader `-max-downloads`。
- **换节点**：Watt Toolkit（SteamTools）用本地反代 + hosts 把域名指到更快的 IP。

## 缺点与局限

1. 服务器按**账号**限速 → 任何本机工具都无效。
2. 你宽带已跑满 → 多连接只是重新分配，不会变快。
3. 代理只处理**明文 HTTP**；HTTPS 需 mitmproxy 根证书做中间人，证书固定（pinning）的应用抓不到。
4. 并发太多会触发风控/限流/封号，也可能吃满内存和 CPU。
5. m3u8 链接往往带时效 token，需要现抓现用。
6. Steam 自身已多连接，代理收益有限，换节点通常更直接。

## English

`local-accel` is a local-only multi-connection download accelerator. No server, no injection, no clock hooking.

- `range_proxy.py`: a local HTTP proxy that splits one client `Range` request into N concurrent upstream `Range` requests and reassembles the bytes in order. Works for any app that downloads over plain HTTP (e.g. Steam CDN).
- `accel.py grab`: direct links via aria2c multi-connection; `.m3u8` via built-in parallel HLS fetcher + local AES-128 decryption + ffmpeg remux.
- `accel.py sniff`: mitmproxy addon that records media URLs.
- `accel.py steam`: prints a Steam DepotDownloader multi-thread command.

```powershell
pip install requests cryptography
python accel.py proxy --port 8888 --conns 8
python test_range_proxy.py
```

### Principle

`download speed = min(per-connection limit × connections, line bandwidth, your broadband)`. CPU does not move bytes; extra connections do. Range splitting helps only when the server rate-limits per connection. Account-level throttling cannot be bypassed locally.

### Limitations

- Only plain HTTP; HTTPS requires a MITM root certificate and fails against certificate pinning.
- No effect against account-level throttling or a saturated broadband line.
- Too many connections may trigger rate limits / bans.
- For Steam, switching download region or DepotDownloader is usually more effective.

## License

MIT
