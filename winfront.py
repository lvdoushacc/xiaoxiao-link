"""盯着投屏窗口：它一出现，就把它拉到所有窗口的最前面。"""
import ctypes
import threading
import time
from ctypes import wintypes

from phoneframe import PhoneFrame

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
try:  # 按真实像素读写窗口位置，屏幕缩放 125%/150% 时记下的尺寸才不会走样
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:  # noqa: BLE001
    pass

WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
WINEVENTPROC = ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND, wintypes.LONG,
                                  wintypes.LONG, wintypes.DWORD, wintypes.DWORD)
user32.SetWinEventHook.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE, WINEVENTPROC,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.DWORD]
user32.SetWinEventHook.restype = wintypes.HANDLE
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]

HWND_TOPMOST, HWND_NOTOPMOST = wintypes.HWND(-1), wintypes.HWND(-2)
SWP_NOMOVE, SWP_NOSIZE, SWP_SHOWWINDOW = 0x2, 0x1, 0x40
SW_RESTORE = 9
VK_MENU, KEYEVENTF_KEYUP = 0x12, 0x2


def _title(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(hwnd, buf, 256)
    return buf.value


def _exe_name(pid: int) -> str:
    h = kernel32.OpenProcess(0x1000, False, pid)  # 只要“查询有限信息”的权限
    if not h:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value.rsplit("\\", 1)[-1].lower()
        return ""
    finally:
        kernel32.CloseHandle(h)


def _class(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(hwnd, buf, 128)
    return buf.value


def matches(hwnd, titles, exe_names, classes=()) -> bool:
    """看得见的顶层窗口，标题或窗口类型对得上，而且属于指定的程序。"""
    if not user32.IsWindowVisible(hwnd) or user32.GetAncestor(hwnd, 2) != hwnd:  # 2 = GA_ROOT
        return False
    if _title(hwnd) not in titles and _class(hwnd) not in classes:
        return False
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return not exe_names or _exe_name(pid.value) in exe_names


def find_windows(titles: set[str], exe_names: set[str], classes=()) -> list[int]:
    """找出属于投屏程序、标题（或窗口类型）对得上、并且看得见的窗口。"""
    hits = []

    @WNDENUMPROC
    def cb(hwnd, _):
        if matches(hwnd, titles, exe_names, classes):
            hits.append(hwnd)
        return True

    user32.EnumWindows(cb, 0)
    return hits


def in_front(hwnd) -> bool:
    """它自己，或者盖在它上面的手机外形，在最前面都算。"""
    fg = user32.GetForegroundWindow()
    return bool(fg) and user32.GetAncestor(fg, 3) == hwnd  # 3 = 一直找到最上面的主人


def bring_to_front(hwnd) -> bool:
    """Windows 不让后台程序随便抢前台，所以几招一起用：
    先临时设成“总在最前”再取消（让它压在所有窗口上面），
    再借用当前前台窗口的输入队列把焦点给它。"""
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    flags = SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW
    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, flags)
    user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, flags)
    fg = user32.GetForegroundWindow()
    me = kernel32.GetCurrentThreadId()
    fg_thread = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    attached = bool(fg_thread and fg_thread != me and user32.AttachThreadInput(me, fg_thread, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        if not in_front(hwnd):
            user32.keybd_event(VK_MENU, 0, 0, 0)  # 还不行就按一下 Alt，解除系统的“抢前台”限制
            user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
            user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(me, fg_thread, False)
    return in_front(hwnd)


class NOTIFYICONDATA(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT), ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HANDLE), ("szTip", wintypes.WCHAR * 128),
                ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD), ("szInfo", wintypes.WCHAR * 256),
                ("uVersion", wintypes.UINT), ("szInfoTitle", wintypes.WCHAR * 64), ("dwInfoFlags", wintypes.DWORD),
                ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", wintypes.HANDLE)]


shell32 = ctypes.WinDLL("shell32")
EVENT_OBJECT_SHOW, EVENT_OBJECT_NAMECHANGE = 0x8002, 0x800C
WINEVENT_OUTOFCONTEXT, WINEVENT_SKIPOWNPROCESS = 0x0, 0x2


class FrontWatcher:
    """投屏窗口一出现就拉到最前面（同一个窗口只拉一次，不跟用户抢）。

    用 Windows 的“窗口事件通知”：窗口一显示/一改名，系统马上告诉我们，几乎没有等待；
    另外每 0.2 秒再扫一遍兜底。
    classes：按窗口类型认（比如播放组件的视频窗口类型），不用等它被改成中文标题。

    video_size：返回手机画面的真实 (宽, 高)。给了它，窗口就做成 iPhone 屏幕的样子（见 phoneframe.py）：
    大圆角、没有黑边、锁手机比例，手机横过来窗口也跟着横。
    streaming：给它进程号，回答手机是不是还在传画面。手机停止镜像后组件有时不关窗口，画面就冻在那里，由我们来关。
    load_view/save_view：记住 (中心x, 中心y, 长边)，下次照着摆。"""

    def __init__(self, titles, exe_names, on_log=None, classes=(), video_size=None, load_view=None, save_view=None,
                 hide_tray=False, on_green=None, streaming=None):
        self.streaming = streaming
        self._live, self._next = {}, {}  # 窗口 -> 手机最后一次还在传画面的时间、下次什么时候再查
        self.on_green = on_green
        self.hide_tray, self._trays = hide_tray, set()
        self.titles = set(titles)
        self.classes = set(classes)
        self.exe_names = {n.lower() for n in exe_names}
        self.on_log = on_log or (lambda s: None)
        self.video_size = video_size or (lambda: None)
        self.load_view, self.save_view = load_view or (lambda: None), save_view or (lambda v: None)
        self.frames: dict[int, PhoneFrame | None] = {}  # 见过的窗口 -> 它的手机外形
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        """所有窗口操作都在这一个线程里：收通知、定时检查、处理盖层上的鼠标。"""
        @WINEVENTPROC
        def on_event(_hook, _event, hwnd, id_object, id_child, _thread, _time):
            if id_object != 0 or id_child != 0 or not hwnd:  # 只关心窗口本身
                return
            try:
                if matches(hwnd, self.titles, self.exe_names, self.classes):
                    self._arrive(hwnd)
            except Exception:  # noqa: BLE001
                pass

        user32.SetWinEventHook(EVENT_OBJECT_SHOW, EVENT_OBJECT_NAMECHANGE, None, on_event, 0, 0,
                               WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS)
        user32.SetTimer(None, 0, 200, None)
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == 0x113 and not msg.hWnd:  # 定时器
                try:
                    self._tick()
                except Exception:  # noqa: BLE001  盯窗口失败不影响投屏本身
                    pass
                continue
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _arrive(self, hwnd):
        if hwnd in self.frames:
            return
        self.frames[hwnd] = None
        self._shape(hwnd)  # 先变成手机外形，再拉到前面，免得看到它跳一下
        threading.Thread(target=self._to_front, args=(hwnd,), daemon=True).start()

    def _to_front(self, hwnd):
        ok = False
        for _ in range(20):  # 一般第一次就成功；不成功就每 0.15 秒再试，最多 3 秒
            if not user32.IsWindow(hwnd):
                return
            if bring_to_front(hwnd):
                ok = True
                break
            time.sleep(0.15)
        self.on_log("投屏画面出来了，已放到最前面" if ok else "投屏画面出来了，但 Windows 没让它跳到最前面")

    def _shape(self, hwnd):
        video = self.video_size()
        if self.frames[hwnd]:
            self.frames[hwnd].tick(video)
        elif video:
            self.frames[hwnd] = PhoneFrame(hwnd, video, self.load_view(), self.save_view, self.on_green)

    def _hide_tray(self):
        """投屏组件自己在右下角也放了个图标，和小小互联的重复了，去掉它（软件里就能开关投屏）。"""
        @WNDENUMPROC
        def cb(hwnd, _):
            if hwnd not in self._trays and "TrayIconMessageWindow" in _class(hwnd):
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if _exe_name(pid.value) in self.exe_names:
                    nid = NOTIFYICONDATA(cbSize=ctypes.sizeof(NOTIFYICONDATA), hWnd=hwnd, uID=0)
                    if shell32.Shell_NotifyIconW(2, ctypes.byref(nid)):  # 2 = 删除；还没放上去就下次再试
                        self._trays.add(hwnd)
            return True

        user32.EnumWindows(cb, 0)

    def _close_if_stopped(self, hwnd):
        """传过画面、后来连续 1 秒多没在传了，就把窗口关掉。没见它传过的不动，免得误关刚出来的窗口。"""
        now = time.monotonic()
        if now < self._next.get(hwnd, 0):
            return
        self._next[hwnd] = now + 0.4  # 一秒查两三次就够
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if self.streaming(pid.value):
            self._live[hwnd] = now
        elif now - self._live.get(hwnd, now) > 1.2:
            self._live.pop(hwnd)
            user32.PostMessageW(hwnd, 0x10, 0, 0)  # 和点窗口上的“关闭”一样，组件会自己重新准备好
            self.on_log("手机停止了镜像，投屏窗口已关闭")

    def _tick(self):
        if self.hide_tray:
            self._hide_tray()
        for hwnd in find_windows(self.titles, self.exe_names, self.classes):
            self._arrive(hwnd)
        for hwnd in list(self.frames):
            if user32.IsWindow(hwnd):
                self._shape(hwnd)
                if self.streaming:
                    self._close_if_stopped(hwnd)
            else:
                self._live.pop(hwnd, None)
                self._next.pop(hwnd, None)
                frame = self.frames.pop(hwnd)
                if frame:
                    frame.close()
