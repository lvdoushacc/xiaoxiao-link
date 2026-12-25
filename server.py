"""局域网文件传输服务：手机用浏览器打开网页即可上传 / 下载文件。"""
import asyncio
import ctypes
import json
import re
import secrets
import socket
import subprocess
import sys
import threading
from ctypes import wintypes
from pathlib import Path
from urllib.parse import quote

from aiohttp import web


def resource_dir() -> Path:
    """打包后资源在 _MEIPASS 里，源码运行时就在本文件旁边。"""
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


_VIRTUAL = re.compile(r"(?i)tun|tap|vpn|wsl|vethernet|docker|clash|sing|meta|zerotier|tailscale|"
                      r"virtual|vmware|vbox|hyper-v|loopback|蓝牙|bluetooth")


class _SOCKADDR_IN(ctypes.Structure):
    _fields_ = [("family", ctypes.c_ushort), ("port", ctypes.c_ushort), ("addr", ctypes.c_ubyte * 4)]


class _UNICAST(ctypes.Structure):
    pass


_UNICAST._fields_ = [("Length", wintypes.ULONG), ("Flags", wintypes.DWORD), ("Next", ctypes.POINTER(_UNICAST)),
                     ("Sockaddr", ctypes.POINTER(_SOCKADDR_IN)), ("SockaddrLen", ctypes.c_int),
                     ("PrefixOrigin", ctypes.c_int), ("SuffixOrigin", ctypes.c_int), ("DadState", ctypes.c_int)]


class _ADAPTER(ctypes.Structure):
    pass


_ADAPTER._fields_ = [("Length", wintypes.ULONG), ("IfIndex", wintypes.DWORD), ("Next", ctypes.POINTER(_ADAPTER)),
                     ("AdapterName", ctypes.c_char_p), ("Unicast", ctypes.POINTER(_UNICAST)), ("Anycast", ctypes.c_void_p),
                     ("Multicast", ctypes.c_void_p), ("Dns", ctypes.c_void_p), ("DnsSuffix", wintypes.LPWSTR),
                     ("Description", wintypes.LPWSTR), ("FriendlyName", wintypes.LPWSTR), ("Physical", ctypes.c_ubyte * 8),
                     ("PhysicalLen", wintypes.DWORD), ("Flags", wintypes.DWORD), ("Mtu", wintypes.DWORD),
                     ("IfType", wintypes.DWORD), ("OperStatus", ctypes.c_int)]


def _adapters() -> list[dict]:
    """直接问系统每块网卡的地址，几毫秒。"""
    size = wintypes.ULONG(32768)
    for _ in range(3):
        buf = ctypes.create_string_buffer(size.value)
        err = ctypes.windll.iphlpapi.GetAdaptersAddresses(2, 0x0E, None, buf, ctypes.byref(size))  # 2 = 只要 IPv4
        if err != 111:  # 111 = 缓冲区不够大，按它说的大小再来
            break
    if err:
        return []
    rows, a = [], ctypes.cast(buf, ctypes.POINTER(_ADAPTER))
    while a:
        n, u = a.contents, a.contents.Unicast
        while u and n.OperStatus == 1:  # 1 = 连着
            v = u.contents
            rows.append({"ip": ".".join(map(str, v.Sockaddr.contents.addr)), "alias": n.FriendlyName or "",
                         "index": n.IfIndex, "dhcp": v.PrefixOrigin == 3, "ok": v.DadState in (3, 4)})
            u = v.Next
        a = n.Next
    return rows


def network(details: bool = True) -> dict:
    """现在的网络情况：
    ips：手机可能连得到的本机地址，最像的排前面；many：同时连着不止一个真的网络；online：有没有真的连上无线网/网线；
    names：{地址: 无线网名字}；public：{地址: 网卡编号}，被 Windows 当成“公用网络”的，防火墙会拦住手机。
    开了 VPN（TUN 模式）时“默认出口”会是虚拟网卡，所以不能只看路由。
    details=False 不查 names 和 public（那两样要启动 PowerShell，得等一两秒）。"""
    good = [r for r in _adapters() if r["ok"] and not r["ip"].startswith(("127.", "169.254.")) and not _VIRTUAL.search(r["alias"])]
    # DHCP 拿到的地址（路由器分配的）最可能是手机所在的网络
    good.sort(key=lambda r: (not r["dhcp"], not r["ip"].startswith("192.168.")))
    ips, public, names = [r["ip"] for r in good], {}, {}
    online = bool(ips)
    if details and good:
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "[Console]::OutputEncoding=[Text.Encoding]::UTF8; ConvertTo-Json @(Get-NetConnectionProfile | ForEach-Object {"
                 " [pscustomobject]@{Index=[int]$_.InterfaceIndex; Name=$_.Name; Category=[string]$_.NetworkCategory} })"],
                capture_output=True, timeout=20, creationflags=0x08000000).stdout.decode("utf-8", "replace")
            info = {p["Index"]: p for p in json.loads(out or "[]")}
            for r in good:
                p = info.get(r["index"], {})
                names[r["ip"]] = p.get("Name") or ""
                if p.get("Category") == "Public":
                    public[r["ip"]] = r["index"]
        except (OSError, ValueError, subprocess.SubprocessError, KeyError, TypeError):
            pass
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        if ip not in ips:
            ips.append(ip)
    except OSError:
        pass
    finally:
        s.close()
    return {"ips": ips or ["127.0.0.1"], "many": len(good) > 1, "online": online, "public": public, "names": names}


_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def safe_name(name: str) -> str:
    name = name.replace("\\", "/").split("/")[-1]
    name = _BAD_CHARS.sub("_", name).strip().rstrip(". ")
    if not name:
        name = "未命名文件"
    if name.split(".")[0].upper() in _RESERVED:
        name = "_" + name
    return name[:200]


def open_unique(folder: Path, name: str):
    """以独占方式新建文件，重名时自动加 (1)(2)…，返回 (路径, 文件对象)。"""
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    for i in range(10000):
        candidate = name if i == 0 else (f"{stem} ({i}).{ext}" if ext else f"{stem} ({i})")
        path = folder / candidate
        try:
            return path, open(path, "xb")
        except FileExistsError:
            continue
    raise OSError("同名文件太多")


class FileServer:
    def __init__(self, recv_dir: Path, port: int = 8765, on_event=None, token: str = ""):
        self.recv_dir = Path(recv_dir)
        self.port = port
        self.token = token or secrets.token_urlsafe(9)  # 固定的口令，手机存下的网页以后还能用
        self.shared: dict[str, Path] = {}
        self.opens = 0  # 手机打开过几次网页，新手教程靠它知道扫码成功了
        self.on_event = on_event or (lambda kind, msg: None)
        self._loop = None
        self._runner = None
        self._ready = threading.Event()
        self._error = None

    # ---------- 对外接口 ----------
    def url(self, ip: str) -> str:
        return f"http://{ip}:{self.port}/?k={self.token}"

    def share(self, path) -> str:
        fid = secrets.token_hex(6)
        self.shared[fid] = Path(path)
        return fid

    def unshare(self, fid: str):
        self.shared.pop(fid, None)

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()
        self._ready.wait(10)
        if self._error:
            raise self._error

    def stop(self):
        if self._loop:
            self._loop.call_soon_threadsafe(self._loop.stop)

    # ---------- 内部 ----------
    def _run(self):
        loop = self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            app = web.Application(client_max_size=1 << 40, middlewares=[self._auth])
            app.router.add_get("/", self._index)
            app.router.add_get("/api/files", self._list)
            app.router.add_post("/api/upload", self._upload)
            app.router.add_get("/d/{fid}", self._download)
            self._runner = web.AppRunner(app, access_log=None)
            loop.run_until_complete(self._runner.setup())
            last = None
            for port in range(self.port, self.port + 30):
                try:
                    loop.run_until_complete(web.TCPSite(self._runner, "0.0.0.0", port).start())
                    self.port = port
                    break
                except OSError as e:
                    last = e
            else:
                raise last or OSError("没有可用端口")
        except Exception as e:  # noqa: BLE001
            self._error = e
            self._ready.set()
            return
        self._ready.set()
        loop.run_forever()

    @web.middleware
    async def _auth(self, request, handler):
        k = request.query.get("k") or request.cookies.get("k") or ""
        if not secrets.compare_digest(k, self.token):
            return web.Response(status=403, text="链接无效，请在电脑上重新扫码。", content_type="text/plain", charset="utf-8")
        return await handler(request)

    async def _index(self, request):
        self.opens += 1
        html = (resource_dir() / "web" / "index.html").read_text(encoding="utf-8")
        resp = web.Response(text=html, content_type="text/html", charset="utf-8")
        resp.set_cookie("k", self.token, httponly=True, samesite="Strict", max_age=86400 * 30)
        return resp

    async def _list(self, request):
        files = []
        for fid, p in list(self.shared.items()):
            if p.is_file():
                files.append({"id": fid, "name": p.name, "size": p.stat().st_size})
        return web.json_response({"files": files})

    async def _upload(self, request):
        self.recv_dir.mkdir(parents=True, exist_ok=True)
        reader = await request.multipart()
        saved = []
        while True:
            part = await reader.next()
            if part is None:
                break
            if not part.filename:
                continue
            path, f = open_unique(self.recv_dir, safe_name(part.filename))
            size = 0
            try:
                with f:
                    while chunk := await part.read_chunk(1 << 20):
                        f.write(chunk)
                        size += len(chunk)
            except BaseException:
                path.unlink(missing_ok=True)
                self.on_event("error", f"接收中断：{path.name}")
                raise
            saved.append(path.name)
            self.on_event("received", (path, size))
        return web.json_response({"saved": saved})

    async def _download(self, request):
        p = self.shared.get(request.match_info["fid"])
        if not p or not p.is_file():
            raise web.HTTPNotFound(text="文件已被移除")
        self.on_event("sent", p)
        return web.FileResponse(p, headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(p.name)}",
        })
