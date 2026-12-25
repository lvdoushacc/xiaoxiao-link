"""投屏模块：启动投屏组件（AirPlay 接收端），让 iPhone 的「屏幕镜像」能投过来。

组件是开源的 uxplay-windows，放在项目的 uxplay 文件夹；「小小互联投屏.exe」是 patch_uxplay.py 做的汉化版。
它的启动参数写在 %APPDATA%\\leapbtw\\uxplay-windows\\arguments.txt 里。
"""
import ctypes
import os
import re
import subprocess
import sys
import time
import winreg
from ctypes import wintypes
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000
GUI_NAMES = ("小小互联投屏.exe", "uxplay-windows.exe")  # 汉化版优先
GUI_ARGS = Path(os.environ.get("APPDATA", "")) / "leapbtw" / "uxplay-windows" / "arguments.txt"


def find_uxplay(saved: str | None = None) -> Path | None:
    """用户手动选过的优先，否则用软件旁边 uxplay 文件夹里的。要和它的 DLL 放在一起才算数。"""
    home = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
    for p in ([Path(saved)] if saved else []) + [home / "uxplay" / n for n in GUI_NAMES]:
        if p.is_file() and (p.parent / "Qt6Core.dll").is_file():
            return p
    return None


def bonjour_installed() -> bool:
    """UxPlay 要靠 Bonjour 服务在局域网里“报名”，iPhone 才搜得到。"""
    try:
        r = subprocess.run(["sc", "query", "Bonjour Service"], capture_output=True, creationflags=CREATE_NO_WINDOW)
        return r.returncode == 0
    except OSError:
        return False


def _mdns_env() -> dict:
    """UxPlay 自带的 dnssd.dll 默认去 53545 端口找 Bonjour，
    但 Bonjour 服务实际监听 5354，不改的话 iPhone 在 WiFi 里搜不到电脑。"""
    env = os.environ.copy()
    env.setdefault("MDNS_TCP_SERVERPORT_CENTENNIAL", "5354")
    return env


# 让播放组件把手机画面的宽高写进这个日志（只记视频窗口的事件，内容很少）
VIDEO_LOG = Path(os.environ.get("APPDATA", "")) / "小小互联" / "video.log"


def _video_log_env(env: dict) -> dict:
    VIDEO_LOG.parent.mkdir(parents=True, exist_ok=True)
    VIDEO_LOG.unlink(missing_ok=True)  # 别把上次的宽高当成这次的
    env.update(GST_DEBUG="d3d12videosink:5,d3d11videosink:5", GST_DEBUG_NO_COLOR="1", GST_DEBUG_FILE=str(VIDEO_LOG))
    return env


def video_size() -> tuple[int, int] | None:
    """手机现在传来的画面宽高；横竖屏切换时会变。"""
    try:
        with open(VIDEO_LOG, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 65536))
            hits = re.findall(rb"video width/height: (\d+)x(\d+)", f.read())
    except OSError:
        return None
    w, h = map(int, hits[-1]) if hits else (0, 0)
    return (w, h) if w and h else None


def streaming(pid: int) -> bool:
    """手机是不是还在往投屏组件传画面。传画面时手机连着两个端口（一个说话、一个传画面），停止镜像后就不到两个了。"""
    iphlp, ports = ctypes.WinDLL("iphlpapi"), set()
    # (IPv4 / IPv6，每行多长，状态、对方地址、本机端口、进程号各在第几个字节)
    for family, row, state, remote, size, port, owner in ((2, 24, 0, 12, 4, 8, 20), (23, 56, 48, 24, 16, 20, 52)):
        need = wintypes.DWORD(0)
        iphlp.GetExtendedTcpTable(None, ctypes.byref(need), False, family, 5, 0)
        for _ in range(3):  # 两次调用之间连接可能变多，不够大就再来
            buf = ctypes.create_string_buffer(need.value + 1024)
            need = wintypes.DWORD(len(buf))
            err = iphlp.GetExtendedTcpTable(buf, ctypes.byref(need), False, family, 5, 0)
            if err != 122:
                break
        if err:
            raise ctypes.WinError(err)
        num = lambda at: int.from_bytes(buf.raw[at:at + 4], "little")  # noqa: B023,E731
        for at in range(4, 4 + num(0) * row, row):
            addr = buf.raw[at + remote:at + remote + size]
            local = addr[0] == 127 if size == 4 else addr == bytes(15) + b"\1" or addr[:13] == bytes(10) + b"\xff\xff\x7f"
            if num(at + owner) == pid and num(at + state) == 5 and not local:  # 5 = 连着
                ports.add(num(at + port))
    return len(ports) >= 2


class _PROCESSENTRY32(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("pid", wintypes.DWORD),
                ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                ("parent", wintypes.DWORD), ("pri", wintypes.LONG), ("flags", wintypes.DWORD), ("exe", wintypes.WCHAR * 260)]


def _image_running(image: str) -> bool:
    """直接问系统要进程表，一两毫秒；以前每次都启动一个 tasklist，又慢又占内存。"""
    k = ctypes.WinDLL("kernel32")
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32)]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    snap = k.CreateToolhelp32Snapshot(2, 0)
    try:
        e = _PROCESSENTRY32(dwSize=ctypes.sizeof(_PROCESSENTRY32))
        ok = k.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            if e.exe.lower() == image.lower():
                return True
            ok = k.Process32NextW(snap, ctypes.byref(e))
        return False
    finally:
        k.CloseHandle(snap)


def _kill_image(*images: str):
    for image in images:
        subprocess.run(["taskkill", "/F", "/T", "/IM", image], capture_output=True, creationflags=CREATE_NO_WINDOW)


# 解码：优先用显卡（处理器占用从百分之几降到接近 0，内存省一半多）；显卡不支持、或者出现过整片绿屏的电脑用 -avdec（处理器）。
# -vsync no：画面解出来就马上显示，不再等声音对齐，延迟更低。
# 前面再加一个 -vsync 200：声音比该放的时间晚 0.2 秒放（后面的 no 只关掉画面的对齐，这个数还在）。
#   这 0.2 秒就是余粮，丢包、网络抖动时不断音。只对 patch_uxplay.py 改过的组件有用。
# -fps 60：默认只要 30 帧；60 帧是苹果投屏的上限，120Hz 的手机也只发到 60。
# -h265 和 -s：默认只向手机要 1080 高的画面，放大就发虚；高过 1080 时 iPhone 要用 H.265 才肯发。
# 显卡解码时直接要 2160（4K）高：比窗口大，缩小着显示，小字边缘更干净。处理器解码吃力，只按显示器的高度要。
def _fixed_args(gpu: bool) -> list[str]:
    """每次开投屏时现算，这时候程序已经能读到屏幕的真实像素。"""
    heights = []
    try:
        proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
        cb = proc(lambda _m, _d, r, _l: heights.append(r.contents.bottom - r.contents.top) or True)
        ctypes.windll.user32.EnumDisplayMonitors(None, None, cb, 0)
    except OSError:
        pass
    h = 2160 if gpu else max(1080, min(2160, max(heights, default=1080))) // 2 * 2
    return ["-nh", "-vd d3d12h264dec" if gpu else "-avdec", "-vsync 200", "-vsync no", "-h265", "-fps 60", f"-s {round(h * 16 / 9 / 2) * 2}x{h}"]



def set_gui_name(name: str, gpu: bool) -> bool:
    """把投屏组件的启动参数设成「投屏名 + 固定参数」，保留用户自己加的其他参数，返回是否有改动。"""
    try:
        old = GUI_ARGS.read_text(encoding="utf-8").strip()
    except OSError:
        old = ""
    args = re.sub(r'(^|\s)-n\s+("[^"]*"|\S+)', " ", old)
    fixed_args = _fixed_args(gpu)
    for fixed in _fixed_args(True) + _fixed_args(False):  # 两种解码的旧参数都要去掉
        flag, _, value = fixed.partition(" ")
        tail = r"(\s+(?!-)\S+)?" if value else ""  # 带值的参数（如 -vsync no）连同旧值一起去掉
        args = re.sub(rf'(^|\s){re.escape(flag)}{tail}(?=\s|$)', " ", args)
    new = " ".join(f"-n {name} {' '.join(fixed_args)} {args}".split())
    if new == old:
        return False
    GUI_ARGS.parent.mkdir(parents=True, exist_ok=True)
    GUI_ARGS.write_text(new, encoding="utf-8")
    return True


def adapters() -> str:
    """这台电脑有哪些显卡；换了显卡就要重新判断能不能用它解码。"""
    class DEVICE(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("name", wintypes.WCHAR * 32), ("text", wintypes.WCHAR * 128),
                    ("flags", wintypes.DWORD), ("id", wintypes.WCHAR * 128), ("key", wintypes.WCHAR * 128)]
    names, d = set(), DEVICE(cb=ctypes.sizeof(DEVICE))
    i = 0
    while ctypes.windll.user32.EnumDisplayDevicesW(None, i, ctypes.byref(d), 0):
        if not re.search("virtual|remote|mirror", d.text, re.I):  # 远程软件的虚拟显卡时有时无，不算
            names.add(d.text)
        i += 1
    return " | ".join(sorted(names))


def probe(folder: str) -> int:
    """问投屏组件：这台电脑的显卡能不能解 H.264 和 H.265。在单独的进程里跑，问完就退，不占主程序内存。"""
    os.environ["GST_PLUGIN_PATH"] = os.path.join(folder, "lib", "gstreamer-1.0")
    os.environ["GST_REGISTRY"] = str(VIDEO_LOG.with_name("probe.bin"))
    os.environ["PATH"] = folder + os.pathsep + os.environ["PATH"]
    os.add_dll_directory(folder)
    g = ctypes.CDLL(os.path.join(folder, "libgstreamer-1.0-0.dll"))
    g.gst_element_factory_find.restype = ctypes.c_void_p
    g.gst_init(None, None)
    return 10 if all(g.gst_element_factory_find(n) for n in (b"d3d12h264dec", b"d3d12h265dec")) else 0


def gpu_ok(exe: Path) -> bool:
    me = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, str(Path(__file__).with_name("main.py"))]
    try:
        return subprocess.run([*me, "--probe", str(exe.parent)], timeout=30, creationflags=CREATE_NO_WINDOW).returncode == 10
    except (OSError, subprocess.SubprocessError):
        return False


def turn_off_ble():
    """投屏组件会另开一个蓝牙小助手（两个进程，二十多 MB）帮手机发现电脑；
    我们走 Bonjour，手机在同一个无线网里就能搜到，用不着它。"""
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\leapbtw\uxplay-windows") as k:
            winreg.SetValueEx(k, "ble_enabled", 0, winreg.REG_SZ, "false")
    except OSError:
        pass


class Mirror:
    def __init__(self, on_log=None):
        self.on_log = on_log or (lambda line: None)
        self._cache = (0.0, False)  # (什么时候查的, 在不在运行)

    @property
    def running(self) -> bool:
        t, alive = self._cache
        if time.time() - t > 1.5:
            alive = any(_image_running(n) for n in GUI_NAMES)
            self._cache = (time.time(), alive)
        return alive

    def start(self, exe: Path, gpu: bool, name: str = "小小互联"):
        changed = set_gui_name(name, gpu)
        turn_off_ble()
        if any(_image_running(n) for n in GUI_NAMES):
            if not changed:
                self.on_log("投屏组件已经在运行")
                self._cache = (time.time(), True)
                return
            _kill_image(*GUI_NAMES)  # 改了参数要重启才生效
            time.sleep(0.5)
        subprocess.Popen([str(exe)], cwd=str(exe.parent), env=_video_log_env(_mdns_env()))
        self._cache = (time.time(), True)

    def stop(self):
        _kill_image(*GUI_NAMES)
        self._cache = (time.time(), False)
