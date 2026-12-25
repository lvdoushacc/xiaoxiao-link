"""小小互联：苹果手机投屏到 Windows + 双向传文件。

界面是网页做的（web/app.html），由本程序在 http://127.0.0.1:8766/ 提供，装在软件自己的窗口里；
调界面时也可以直接用浏览器打开这个地址。点 ✕ 藏到右下角继续投屏，右键右下角图标才是退出。
"""
import sys

if __name__ == "__main__" and "--probe" in sys.argv:  # 只是来问一下显卡，不用加载整个软件
    import mirror
    sys.exit(mirror.probe(sys.argv[-1]))

import asyncio
import base64
import ctypes
import gc
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.request
import uuid
import winreg
from ctypes import wintypes
from pathlib import Path
from urllib.parse import quote, urljoin, urlparse

import aiohttp
import pystray
import webview
from aiohttp import web
from PIL import Image

import phoneframe
from dlna import Renderer
from mirror import GUI_NAMES, Mirror, adapters, bonjour_installed, find_uxplay, gpu_ok, streaming, video_size
from server import FileServer, network, resource_dir
from winfront import FrontWatcher, bring_to_front, find_windows

APP = "小小互联"
UI_PORT = int(os.environ.get("XX_UI_PORT", 8766))  # 换个端口就能和正在用的那个同时开，检查打包好的 exe 时用
REST_AFTER = float(os.environ.get("XX_REST_AFTER", 60))  # 窗口藏起来多少秒后收掉界面
CFG_PATH = Path(os.environ.get("APPDATA", Path.home())) / APP / "config.json"
DEFAULT_RECV = Path.home() / "Downloads" / APP


def load_cfg() -> dict:
    try:
        return json.loads(CFG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_cfg(cfg: dict):
    CFG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CFG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def native_dialog(kind: str, **kw):
    """弹出 Windows 自己的选择文件/文件夹窗口（每次新建一个隐藏的 Tk，用完就关）。"""
    import tkinter as tk
    from tkinter import filedialog
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        return getattr(filedialog, kind)(parent=root, **kw)
    finally:
        root.destroy()


class App:
    def __init__(self):
        self.cfg = load_cfg()
        self.recv_dir = Path(self.cfg.get("recv_dir") or DEFAULT_RECV)
        self.recv_dir.mkdir(parents=True, exist_ok=True)
        self.log: list[dict] = []
        if not self.cfg.get("token"):
            self.cfg["token"] = secrets.token_urlsafe(12)
            save_cfg(self.cfg)
        self.server = FileServer(self.recv_dir, on_event=self._file_event, token=self.cfg["token"])
        self.mirror = Mirror(on_log=lambda line: self.add_log(line))
        self.net = network(details=False)  # 先拿到地址就开工，网络名字和类型稍后在后台补
        self.ips = self.net["ips"]
        self.ip = self.cfg["ip"] if self.cfg.get("ip") in self.ips else self.ips[0]
        self.shared: list[dict] = []  # {id, name, size, path}
        phoneframe.ICON = str(resource_dir() / "icon.ico")
        # 投屏画面窗口一出现就拉到最前面（汉化版标题是「小小互联投屏」，原版是英文标题）
        # 窗口形状锁成手机画面的形状，用户只能调大小；调好的大小和位置会记住
        self.front = FrontWatcher({"小小互联投屏", "AirPlay Video Stream"}, GUI_NAMES, on_log=self.add_log,
                                  classes={"GstD3D12Hwnd", "GstD3D11Hwnd"},  # 视频窗口一建好就认出来，不等它改名
                                  video_size=video_size, load_view=lambda: self.cfg.get("mirror_view"),
                                  save_view=self._save_mirror_view, hide_tray=True, streaming=streaming,
                                  on_green=lambda: threading.Thread(target=self.on_green, daemon=True).start())
        # APP 投屏（DLNA）：电脑假装成一台叫「小小互联」的电视
        if not self.cfg.get("dlna_udn"):
            self.cfg["dlna_udn"] = str(uuid.uuid4())
            save_cfg(self.cfg)
        self.shell = None  # 软件窗口和右下角图标，main() 里填
        self.dlna = Renderer(APP, self.cfg["dlna_udn"], self.ip, on_log=self.add_log, on_play=self.open_player)
        self.player_front = FrontWatcher({"小小互联播放器"}, {"msedge.exe"})

    def _save_mirror_view(self, view):
        self.cfg["mirror_view"] = view
        save_cfg(self.cfg)

    def open_player(self):
        """APP 发来视频时：打开播放器窗口（已经开着就拉到前面）。"""
        url = f"http://127.0.0.1:{UI_PORT}/player"
        wins = find_windows({"小小互联播放器"}, {"msedge.exe"})
        if wins:
            bring_to_front(wins[0])
        else:
            open_window(url, size="960,600", autoplay=True)

    # ---------- 记录 ----------
    def add_log(self, text: str):
        self.log.append({"t": time.strftime("%H:%M:%S"), "text": text})
        del self.log[:-200]

    def _file_event(self, kind, msg):
        if kind == "received":
            path, size = msg
            self.add_log(f"⬇ 收到：{path.name}（{human(size)}）")
        elif kind == "sent":
            self.add_log(f"⬆ 手机下载了：{msg.name}")
        else:
            self.add_log(str(msg))

    # ---------- 状态 ----------
    def state(self) -> dict:
        exe = find_uxplay(self.cfg.get("uxplay"))
        return {
            "mirror": {"found": bool(exe), "running": self.mirror.running},
            "notice": self.notice(),
            "wifi": self.net["names"].get(self.ip, ""),
            # 新手教程：要不要自动出现，以及每一步做到了没有
            "guide": not self.cfg.get("guided"),
            "connected": any(list(self.front.frames.values())),
            "opens": self.server.opens,
            "casts": self.dlna.uri_seq,
            "ips": self.ips,
            "many": self.net["many"],  # 只有这时界面才让人选地址
            "ip": self.ip,
            "url": self.server.url(self.ip),
            "recv_dir": str(self.recv_dir),
            "shared": [{k: f[k] for k in ("id", "name", "size")} for f in self.shared],
            "dlna": {"title": self.dlna.title, "state": self.dlna.state,
                     "position": self.dlna.position, "duration": self.dlna.duration},
            "log": self.log[-80:],
        }

    # ---------- 动作 ----------
    def toggle_mirror(self) -> str:
        if self.mirror.running:
            self.mirror.stop()
            self._remember_mirror(False)
            self.add_log("投屏已关闭")
            return ""
        exe = find_uxplay(self.cfg.get("uxplay"))
        if not exe:
            return "没找到投屏组件，请先装上投屏组件，或点「手动选择投屏组件」。"
        if not bonjour_installed():
            self.add_log("提示：没检测到局域网发现服务，手机可能搜不到电脑。")
        try:
            self.mirror.start(exe, self.use_gpu(exe))
        except OSError as e:
            return f"启动投屏失败：{e}"
        time.sleep(3)  # 有的问题（比如缺文件）一启动就会退出，等一下再看
        if not self.mirror.running:
            self.add_log("投屏组件启动后马上退出了，可能文件不完整，请重新安装投屏组件。")
            return "投屏组件启动后马上退出了，可能文件不完整，请重新安装投屏组件。"
        self.add_log("投屏已开启，等待手机连接")
        self._remember_mirror(True)
        return ""

    def shutdown(self):
        self.mirror.stop()
        self.server.stop()
        self.dlna.stop()
        time.sleep(0.3)  # 让 APP 投屏来得及说一声“我下线了”
        os._exit(0)

    def use_gpu(self, exe) -> bool:
        """用显卡还是处理器解码：每台电脑只判断一次，换了显卡才重新判断。"""
        now, old = adapters(), self.cfg.get("decoder") or {}
        if old.get("adapters") != now:
            old = self.cfg["decoder"] = {"adapters": now, "gpu": gpu_ok(exe)}
            save_cfg(self.cfg)
        return old["gpu"]

    def on_green(self):
        """显卡解出来的画面整片都是绿的：换回处理器，以后这台电脑都用处理器。"""
        if not (self.cfg.get("decoder") or {}).get("gpu"):
            return
        self.cfg["decoder"]["gpu"] = False
        save_cfg(self.cfg)
        self.add_log("显卡画面不对，已换成处理器解码，请手机重新连一次")
        if self.shell:
            self.shell.tray.notify("画面已修好，请手机重新连一次", APP)
        self.mirror.stop()
        time.sleep(1)
        self.toggle_mirror()

    def _remember_mirror(self, on: bool):
        self.cfg["mirror_on"] = on
        save_cfg(self.cfg)

    def auto_mirror(self):
        """打开软件就把投屏开好；上次是你自己关掉的，就继续关着。"""
        if self.cfg.get("mirror_on", True) and not self.mirror.running and find_uxplay(self.cfg.get("uxplay")):
            self.toggle_mirror()

    # ---------- 网络 ----------
    def check_network(self):
        """换了无线网就自动换地址；二维码和 APP 投屏跟着变，不用重开软件。"""
        net = network()
        self.net, self.ips = net, net["ips"]
        ip = self.cfg["ip"] if self.cfg.get("ip") in self.ips else self.ips[0]
        if ip != self.ip:
            self.ip = self.dlna.ip = ip
            self.add_log(f"网络变了，电脑地址换成 {ip}" if net["online"] else "网络断开了")

    def watch_network(self):
        def wait():  # 地址一变 Windows 就叫醒我们，平时不占资源
            while True:
                if ctypes.windll.iphlpapi.NotifyAddrChange(None, None):
                    time.sleep(10)
                changed.set()

        changed = threading.Event()
        threading.Thread(target=wait, daemon=True).start()
        changed.set()  # 一开始就补查一次
        while True:
            # 正在提示“被拦住/没网”时多看几眼，好让提示及时消失；平时靠 Windows 叫醒，十分钟兜底看一次
            changed.wait(6 if self.notice() else 600)
            if changed.is_set():
                time.sleep(1.5)  # 换网时地址会连着变几次，等它定下来
                changed.clear()
            try:
                self.check_network()
            except Exception as e:  # noqa: BLE001
                self.add_log(f"检查网络出错：{e}")

    def notice(self) -> str:
        if not self.net["online"]:
            return "offline"
        return "public" if self.ip in self.net["public"] else ""

    def trust_network(self) -> str:
        """用户点了“信任”才会走到这里：把当前网络改成专用网络，Windows 会弹一次管理员确认。"""
        index = self.net["public"].get(self.ip)
        if index is None:
            return ""
        cmd = f"Set-NetConnectionProfile -InterfaceIndex {int(index)} -NetworkCategory Private"
        enc = base64.b64encode(cmd.encode("utf-16-le")).decode()
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        f"Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList '-NoProfile','-EncodedCommand','{enc}'"],
                       capture_output=True, creationflags=0x08000000)
        self.check_network()
        return "没有改成功，请在弹出的确认里点「是」" if self.notice() == "public" else ""

    def set_ip(self, ip: str):
        if ip in self.ips:
            self.ip = self.dlna.ip = ip  # APP 投屏也换到这块网卡上广播
            self.cfg["ip"] = ip
            save_cfg(self.cfg)

    def change_recv(self):
        d = native_dialog("askdirectory", title="选择接收文件夹", initialdir=str(self.recv_dir))
        if d:
            self.recv_dir = self.server.recv_dir = Path(d)
            self.cfg["recv_dir"] = d
            save_cfg(self.cfg)
            self.add_log(f"接收文件夹改为：{d}")

    def add_files(self):
        for p in native_dialog("askopenfilenames", title="选择要发给手机的文件") or ():
            p = Path(p)
            fid = self.server.share(p)
            self.shared.append({"id": fid, "name": p.name, "size": p.stat().st_size, "path": str(p)})
            self.add_log(f"添加了要发给手机的文件：{p.name}")

    def remove_file(self, fid: str):
        self.server.unshare(fid)
        self.shared = [f for f in self.shared if f["id"] != fid]

    def pick_uxplay(self):
        p = native_dialog("askopenfilename", title="选择投屏组件程序", filetypes=[("程序", "*.exe")])
        if p:
            self.cfg["uxplay"] = p
            save_cfg(self.cfg)
            self.add_log(f"已设置投屏组件：{p}")


def qr_image(text: str) -> Image.Image:
    """圆润的二维码：挨着的小方块连成一片，只把露在外面的角磨圆。"""
    import qrcode  # 用到才加载，打开软件更快
    from PIL import ImageDraw
    q = qrcode.QRCode(border=2)
    q.add_data(text)
    m, u = q.get_matrix(), 24  # 每格先画 24 像素，再缩小一半，边缘才平滑
    n = len(m)
    img = Image.new("L", (n * u, n * u), 255)
    d = ImageDraw.Draw(img)
    for y in range(2, n - 2):
        for x in range(2, n - 2):
            if m[y][x]:
                up, down, left, right = m[y - 1][x], m[y + 1][x], m[y][x - 1], m[y][x + 1]
                d.rounded_rectangle((x * u, y * u, x * u + u - 1, y * u + u - 1), u * 0.45, fill=28, corners=(
                    not (up or left), not (up or right), not (down or right), not (down or left)))
    return img.reduce(2)


# ---------------- 界面服务（只给本机用） ----------------
def make_ui(app: App) -> web.Application:
    @web.middleware
    async def guard(request, handler):
        # 改东西的请求必须带这个头；别的网站没法伪造，防止网页偷偷操作本软件
        if request.method == "POST" and request.headers.get("X-App") != "1":
            raise web.HTTPForbidden()
        return await handler(request)

    def run(fn, *a):
        return asyncio.get_running_loop().run_in_executor(None, fn, *a)

    def page(name: str) -> web.Response:
        html = (resource_dir() / "web" / name).read_text(encoding="utf-8")
        html = html.replace("<html ", f'<html data-theme="{"dark" if is_dark(app) else "light"}" ', 1)
        return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store"})

    async def index(_r):
        return page("app.html")

    async def state(_r):
        return web.json_response(await run(app.state))

    async def qr(r):
        buf = io.BytesIO()
        qr_image(app.server.url(r.query.get("ip") or app.ip)).save(buf, "PNG")
        return web.Response(body=buf.getvalue(), content_type="image/png", headers={"Cache-Control": "no-store"})

    async def action(r):
        name = r.match_info["name"]
        body = await r.json() if r.can_read_body else {}
        err = ""
        if name == "mirror":
            err = await run(app.toggle_mirror)
        elif name == "ip":
            app.set_ip(body.get("ip", ""))
        elif name == "open-recv":
            os.startfile(app.recv_dir)
        elif name == "change-recv":
            await run(app.change_recv)
        elif name == "add-files":
            await run(app.add_files)
        elif name == "remove-file":
            app.remove_file(body.get("id", ""))
        elif name == "guided":
            app.cfg["guided"] = True
            save_cfg(app.cfg)
        elif name == "trust":
            err = await run(app.trust_network)
        elif name == "theme":
            app.cfg["theme"] = "dark" if body.get("theme") == "dark" else "light"
            save_cfg(app.cfg)
            if app.shell:
                app.shell.paint_frame()
        elif name in ("show", "hide", "minimize", "quit") and app.shell:  # show：重复双击图标时把窗口叫出来
            await run(getattr(app.shell, name))
        elif name == "open-player":
            app.open_player()
        elif name == "pick-uxplay":
            await run(app.pick_uxplay)
        else:
            raise web.HTTPNotFound()
        return web.json_response({"error": err})

    # ----- APP 投屏的播放器 -----
    secret = secrets.token_bytes(16)

    def sign(u: str) -> str:
        return hmac.new(secret, u.encode(), hashlib.sha256).hexdigest()[:24]

    def proxied(u: str) -> str:
        """视频都经本机中转：绕开跨域限制，也能补上请求头。带签名，别的网页没法拿它乱访问。"""
        return f"/proxy?u={quote(u, safe='')}&s={sign(u)}"

    async def player_page(_r):
        return page("player.html")

    async def player_state(_r):
        st = app.dlna.player_state()
        uri, meta = st["uri"], app.dlna.meta.lower()
        st["src"] = proxied(uri) if uri else ""
        st["kind"] = "hls" if (".m3u8" in uri.lower() or "mpegurl" in meta) else "file"
        return web.json_response(st)

    logged_errors: set = set()

    async def player_report(r):
        b = await r.json()
        app.dlna.report(float(b.get("position") or 0), float(b.get("duration") or 0), str(b.get("actual") or ""))
        err = str(b.get("error") or "")
        if err and (b.get("seq"), err) not in logged_errors:  # 同一个视频的同一个错误只记一次
            logged_errors.add((b.get("seq"), err))
            app.add_log(f"APP 投屏：播放出错 —— {err}")
        return web.json_response({})

    async def player_control(r):
        b = await r.json()
        app.dlna.control(b.get("want"), b.get("volume"), b.get("mute"))
        return web.json_response({})

    session: dict = {}

    async def proxy(r):
        u, s = r.query.get("u", ""), r.query.get("s", "")
        if not u or not hmac.compare_digest(s, sign(u)):
            raise web.HTTPForbidden()
        if "http" not in session:
            session["http"] = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(sock_connect=10, sock_read=30))
        headers = {"User-Agent": "AppleCoreMedia/1.0.0.21A329 (iPhone; U; CPU OS 17_0 like Mac OS X; zh_cn)",
                   "Accept": "*/*"}
        if rng := r.headers.get("Range"):
            headers["Range"] = rng
        try:
            up = await session["http"].get(u, headers=headers, ssl=False)
        except Exception as e:  # noqa: BLE001
            app.add_log(f"APP 投屏：视频地址打不开（{e.__class__.__name__}）")
            raise web.HTTPBadGateway()
        if up.status >= 400 and up.url.path == urlparse(u).path:
            app.add_log(f"APP 投屏：视频服务器拒绝了（{up.status}）")
        try:
            ct = up.headers.get("Content-Type", "")
            path = up.url.path.lower()
            maybe_list = "mpegurl" in ct.lower() or path.endswith(".m3u8")
            head = b""
            if not maybe_list and not ct.startswith(("video/", "audio/", "image/")):
                head = await up.content.read(7)  # 有的服务器不标类型，看开头是不是 #EXTM3U
                maybe_list = head.startswith(b"#EXTM3U")
            if maybe_list:
                text = (head + await up.read()).decode("utf-8", "replace")
                base = str(up.url)

                def fix(line: str) -> str:
                    if line.startswith("#"):
                        return re.sub(r'URI="([^"]+)"', lambda m: f'URI="{proxied(urljoin(base, m.group(1)))}"', line)
                    return proxied(urljoin(base, line.strip())) if line.strip() else line

                body = "\n".join(fix(l) for l in text.splitlines())
                return web.Response(text=body, content_type="application/vnd.apple.mpegurl",
                                    headers={"Cache-Control": "no-store"})
            resp = web.StreamResponse(status=up.status)
            for h in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
                if h in up.headers:
                    resp.headers[h] = up.headers[h]
            await resp.prepare(r)
            if head:  # 刚才偷看的开头补回去，总长度不变
                await resp.write(head)
            async for chunk in up.content.iter_chunked(256 * 1024):
                await resp.write(chunk)
            return resp
        except (ConnectionResetError, asyncio.CancelledError):
            raise
        finally:
            up.release()

    ui = web.Application(middlewares=[guard])
    ui.router.add_get("/", index)
    ui.router.add_get("/api/state", state)
    ui.router.add_get("/api/qr.png", qr)
    ui.router.add_get("/player", player_page)
    ui.router.add_get("/api/player", player_state)
    ui.router.add_post("/api/player/report", player_report)
    ui.router.add_post("/api/player/control", player_control)
    ui.router.add_get("/proxy", proxy)
    async def logo(_r):
        return web.FileResponse(resource_dir() / "web" / "logo.svg")

    ui.router.add_get("/logo.svg", logo)
    ui.router.add_static("/vendor", resource_dir() / "web" / "vendor")
    ui.router.add_post("/api/{name}", action)
    return ui


def open_window(url: str, size: str = "520,860", autoplay: bool = False):
    """用 Edge 的应用模式打开界面：没有地址栏，看起来就是一个普通软件窗口。"""
    edge = shutil.which("msedge") or next((p for p in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe") if Path(p).is_file()), None)
    if edge:
        profile = CFG_PATH.parent / "window"
        args = [edge, f"--app={url}", f"--window-size={size}", f"--user-data-dir={profile}"]
        if autoplay:  # 播放器要能自动带声音播放，不用先点一下
            args.append("--autoplay-policy=no-user-gesture-required")
        subprocess.Popen(args)
    else:
        os.startfile(url)


def is_dark(app: App) -> bool:
    """用户选过就按用户的，没选过跟着 Windows。"""
    if app.cfg.get("theme"):
        return app.cfg["theme"] == "dark"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def splash_color(app: App) -> str:
    """开屏底色，和主页上半截的天蓝（app.html 里的 --sky）一样，内容出来时不会闪一下。"""
    return "#17364b" if is_dark(app) else "#cbe6f7"


class Shell:
    """软件自己的窗口 + 右下角（系统托盘）的小图标。点窗口的 ✕ 只是藏到右下角，投屏不断。"""

    def __init__(self, app: App, url: str):
        self.app, self.quitting, self._drop_timer = app, False, None
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("XiaoXiaoHuLian")  # 任务栏里单独算一个软件
        self.window = webview.create_window(APP, url + "?shell=1", width=408, height=614, resizable=False,
                                            frameless=True, easy_drag=False,
                                            background_color=splash_color(app))
        self.window.events.closing += self._closing
        self.window.events.shown += self._shown
        self.window.events.loaded += self._page_ready
        menu = pystray.Menu(
            pystray.MenuItem("打开", lambda: self.show(), default=True),  # default：左键点图标就是它
            pystray.MenuItem("屏幕镜像", self._toggle, checked=lambda _i: app.mirror.running),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", lambda: self.quit()))
        self.tray = pystray.Icon("xiaoxiaohulian", Image.open(resource_dir() / "icon.ico"), APP, menu)

    def run(self):
        """一直开着，直到选了“退出”。"""
        self.tray.run_detached()
        allow_drag_region()
        self._splash_with_page()
        webview.start(private_mode=False, storage_path=str(CFG_PATH.parent / "webview"),
                      icon=str(resource_dir() / "icon.ico"))
        self.tray.stop()

    def _closing(self):
        if self.quitting or ctypes.windll.user32.GetSystemMetrics(0x2000):  # 选了退出，或者电脑正在关机
            return True
        threading.Thread(target=self.hide, daemon=True).start()
        return False

    def _on_ui(self, fn):
        from System import Action
        self.window.native.Invoke(Action(fn))

    def _drop_page(self):
        """窗口藏了一会儿还没叫出来：把内嵌的浏览器整个关掉，一百多 MB 还给系统。投屏不受影响。"""
        form = self.window.native

        def go():
            if form.Visible or form.webview is None:
                return
            page, form.webview, form.browser = form.webview, None, None
            form.Controls.Remove(page)
            page.Dispose()
        self._on_ui(go)
        gc.collect()

    def _build_page(self):
        """再打开时重新搭起来。"""
        from webview.platforms.edgechromium import EdgeChrome
        form = self.window.native
        self.window.background_color = splash_color(self.app)

        def go():
            if form.webview is None:
                form.browser = EdgeChrome(form, self.window, str(CFG_PATH.parent / "webview"))
                form.webview = form.browser.webview
        self._on_ui(go)

    def hide(self):
        self.window.hide()
        self._drop_timer = threading.Timer(REST_AFTER, self._drop_page)
        self._drop_timer.daemon = True
        self._drop_timer.start()
        if not self.app.cfg.get("tray_told"):  # 只在第一次说一声，免得以为软件没了
            self.app.cfg["tray_told"] = True
            save_cfg(self.app.cfg)
            self.tray.notify("我在右下角，点图标再打开", APP)

    def show(self):
        if self._drop_timer:
            self._drop_timer.cancel()
        self._build_page()
        self.window.show()
        self.window.restore()
        bring_to_front(self.window.native.Handle.ToInt32())

    def quit(self):
        self.quitting = True
        if self.window.native.webview is not None:
            self.window.destroy()  # run() 接着往下走，由 main() 收尾
            return
        self.tray.stop()  # 界面已经收掉了，窗口那套正常关闭流程走不通，自己收尾
        self.app.shutdown()

    def _toggle(self, _icon=None, _item=None):
        def go():
            if err := self.app.toggle_mirror():
                self.tray.notify(err, APP)
            self.tray.update_menu()
        threading.Thread(target=go, daemon=True).start()

    def _splash(self, form, page):
        """像 iPhone 打开 APP 那样，内容出来之前先显示 logo，不对着白窗口干等。要在界面线程里调用。"""
        import System.Drawing as D
        from System import Array, Byte
        from System.IO import MemoryStream
        from System.Windows.Forms import ImageLayout
        form.BackColor = D.ColorTranslator.FromHtml(self.window.background_color)
        if form.BackgroundImage is None:
            k = ctypes.windll.user32.GetDpiForWindow(wintypes.HWND(form.Handle.ToInt32())) / 96
            form.Size = D.Size(round(408 * k), round(614 * k))
            size = round(112 * k)
            png = io.BytesIO()
            Image.open(resource_dir() / "icon.ico").resize((size, size), Image.Resampling.LANCZOS).save(png, "PNG")
            form.BackgroundImageLayout = ImageLayout.Center
            form.BackgroundImage = D.Bitmap(MemoryStream(Array[Byte](png.getvalue())))
        page.Visible = False
        t = threading.Timer(12, self._page_ready)  # 万一一直没等到“加载好了”，也要把界面露出来
        t.daemon = True
        t.start()

    def _splash_with_page(self):
        """内嵌浏览器每次搭起来（第一次打开、收掉后再打开）都先盖上 logo。"""
        from webview.platforms.edgechromium import EdgeChrome
        init = EdgeChrome.__init__

        def with_splash(page, form, window, cache_dir):
            init(page, form, window, cache_dir)
            try:
                self._splash(form, page.webview)
            except Exception:  # noqa: BLE001  开屏只是好看，出错也不能挡住窗口
                page.webview.Visible = True

        EdgeChrome.__init__ = with_splash

    def _page_ready(self):
        form = self.window.native

        def go():
            if form.webview is not None and not form.webview.Visible:
                form.webview.Visible = True
        self._on_ui(go)

    def _shown(self):
        u = ctypes.windll.user32
        hwnd = wintypes.HWND(self.window.native.Handle.ToInt32())
        style = u.GetWindowLongW(hwnd, -16)
        u.SetWindowLongW(hwnd, -16, (style | 0x20000) & ~0x10000)  # 点任务栏图标能缩小；双击标题栏不会放大
        k = u.GetDpiForWindow(hwnd) / 96
        u.SetWindowPos(hwnd, None, 0, 0, round(408 * k), round(614 * k), 0x2 | 0x4 | 0x20)  # 去掉系统边框后会缩一圈，补回来
        self.paint_frame()

    def minimize(self):
        self.window.minimize()

    def paint_frame(self):
        """窗口外框：圆角，边线深浅跟界面一致。标题栏是网页里自己画的。"""
        hwnd = wintypes.HWND(self.window.native.Handle.ToInt32())
        for attr, value in ((33, 2), (34, 0x3A3636 if is_dark(self.app) else 0xD6D2D0)):
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(ctypes.c_uint(value)), 4)


def allow_drag_region():
    """让网页里标了 app-region:drag 的地方像真的标题栏一样能拖窗口（要在网页加载之前打开）。"""
    from webview.platforms.edgechromium import EdgeChrome
    ready = EdgeChrome.on_webview_ready

    def on_ready(self, sender, args):
        try:
            sender.CoreWebView2.Settings.IsNonClientRegionSupportEnabled = True
        except Exception:  # noqa: BLE001  系统的 WebView2 太旧就没有这一项
            pass
        ready(self, sender, args)

    EdgeChrome.on_webview_ready = on_ready


def show_running(url: str) -> bool:
    """已经开着一个了：把它的窗口叫出来。用系统的“名牌”判断，不用去敲端口干等。"""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW(None, False, "XiaoXiaoHuLian.running" + ("" if UI_PORT == 8766 else str(UI_PORT)))  # 一直握着，软件退出时系统自动收回
    if ctypes.get_last_error() != 183:  # 183 = 这个名牌已经有人挂了
        return False
    req = urllib.request.Request(url + "api/show", b"{}", {"X-App": "1", "Content-Type": "application/json"})
    for _ in range(20):  # 那一个可能也刚开，多等它一会儿
        try:
            urllib.request.urlopen(req, timeout=5).close()
            break
        except OSError:
            time.sleep(0.5)
    return True


def serve_ui(app: App) -> None:
    """在后台线程里提供界面，能访问了才返回。"""
    ready = threading.Event()

    def run():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        runner = web.AppRunner(make_ui(app), access_log=None)
        loop.run_until_complete(runner.setup())
        loop.run_until_complete(web.TCPSite(runner, "127.0.0.1", UI_PORT).start())
        ready.set()
        loop.run_forever()

    threading.Thread(target=run, daemon=True).start()
    ready.wait(10)


def main():
    url = f"http://127.0.0.1:{UI_PORT}/"
    if show_running(url):
        return
    app = App()

    def warm_up():  # 不用等的都放后台，窗口先出来
        app.server.start()
        app.add_log(f"传文件服务已开启（端口 {app.server.port}）")
        try:
            app.dlna.start()
            app.add_log("APP 投屏已就绪：在手机 APP 里点「投屏」，选「小小互联」")
        except OSError as e:
            app.add_log(f"APP 投屏启动失败：{e}")
        threading.Thread(target=app.watch_network, daemon=True).start()
        app.auto_mirror()

    threading.Thread(target=warm_up, daemon=True).start()
    try:
        serve_ui(app)
        app.shell = Shell(app, url)
        app.shell.run()
    finally:
        app.shutdown()


if __name__ == "__main__":
    main()
