"""把投屏窗口做成 iPhone 屏幕的样子：没有标题栏，四个角是苹果那种连续弧线。

投屏窗口属于播放组件，我们改不了它内部怎么处理鼠标，所以在它上面盖一层几乎全透明的窗口：
- 负责接鼠标：按住画面拖动、拉边缘调大小（锁手机比例）、双击全屏、右键菜单；
- 鼠标移上来时，顶部浮出“缩小 / 全屏 / 关闭”小胶囊；快捷键 M、F（Esc 退出全屏）、Ctrl+W；
- 沿着边画一圈很细的黑边，把裁出来的锯齿盖住，弧线才平滑。
所有函数都要在同一个带消息循环的线程里调用。"""
import ctypes
import math
import time
from ctypes import wintypes
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")
LRESULT, H = ctypes.c_ssize_t, wintypes.HANDLE
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASS(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", H), ("hIcon", H), ("hCursor", H),
                ("hbrBackground", H), ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("x", wintypes.LONG), ("y", wintypes.LONG),
                ("a", wintypes.DWORD), ("b", wintypes.DWORD)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD)]


def _sig(dll, name, res, *args):
    f = getattr(dll, name)
    f.restype, f.argtypes = res, args


_P = ctypes.c_void_p
_sig(user32, "DefWindowProcW", LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_sig(user32, "CreateWindowExW", wintypes.HWND, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
     ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, H, H, H, _P)
_sig(user32, "GetWindowLongPtrW", LRESULT, wintypes.HWND, ctypes.c_int)
_sig(user32, "SetWindowLongPtrW", LRESULT, wintypes.HWND, ctypes.c_int, LRESULT)
_sig(user32, "SetWindowPos", wintypes.BOOL, wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
     ctypes.c_int, ctypes.c_int, wintypes.UINT)
_sig(user32, "SetWindowRgn", ctypes.c_int, wintypes.HWND, H, wintypes.BOOL)
_sig(user32, "GetWindowRect", wintypes.BOOL, wintypes.HWND, _P)
_sig(user32, "MonitorFromPoint", H, wintypes.POINT, wintypes.DWORD)
_sig(user32, "GetMonitorInfoW", wintypes.BOOL, H, _P)
_sig(user32, "LoadImageW", H, H, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT)
_sig(user32, "SendMessageTimeoutW", LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, _P, wintypes.UINT, wintypes.UINT, _P)
_sig(user32, "LoadCursorW", H, H, _P)
_sig(user32, "SetCursor", H, H)
_sig(user32, "SetCapture", wintypes.HWND, wintypes.HWND)
_sig(user32, "CreatePopupMenu", H)
_sig(user32, "AppendMenuW", wintypes.BOOL, H, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR)
_sig(user32, "TrackPopupMenu", ctypes.c_int, H, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, _P)
_sig(user32, "DestroyMenu", wintypes.BOOL, H)
_sig(user32, "PostMessageW", wintypes.BOOL, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_sig(user32, "GetDC", H, wintypes.HWND)
_sig(user32, "ReleaseDC", ctypes.c_int, wintypes.HWND, H)
_sig(user32, "UpdateLayeredWindow", wintypes.BOOL, wintypes.HWND, H, _P, _P, H, _P, wintypes.DWORD, _P, wintypes.DWORD)
_sig(gdi32, "CreateCompatibleDC", H, H)
_sig(gdi32, "CreateCompatibleBitmap", H, H, ctypes.c_int, ctypes.c_int)
_sig(gdi32, "GetPixel", wintypes.DWORD, H, ctypes.c_int, ctypes.c_int)
_sig(user32, "PrintWindow", wintypes.BOOL, wintypes.HWND, H, wintypes.UINT)
_sig(gdi32, "CreateDIBSection", H, H, _P, wintypes.UINT, _P, H, wintypes.DWORD)
_sig(gdi32, "SelectObject", H, H, H)
_sig(gdi32, "DeleteObject", wintypes.BOOL, H)
_sig(gdi32, "DeleteDC", wintypes.BOOL, H)
_sig(gdi32, "CreatePolygonRgn", H, _P, ctypes.c_int, ctypes.c_int)
_sig(kernel32, "GetModuleHandleW", H, wintypes.LPCWSTR)

_sig(user32, "GetAncestor", wintypes.HWND, wintypes.HWND, wintypes.UINT)
_sig(user32, "GetKeyState", ctypes.c_short, ctypes.c_int)
_sig(user32, "GetDpiForWindow", wintypes.UINT, wintypes.HWND)
_sig(user32, "SetForegroundWindow", wintypes.BOOL, wintypes.HWND)
_sig(user32, "GetForegroundWindow", wintypes.HWND)
_sig(ctypes.windll.imm32, "ImmAssociateContext", H, wintypes.HWND, H)


class TRACKMOUSEEVENT(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("dwFlags", wintypes.DWORD), ("hwnd", wintypes.HWND), ("time", wintypes.DWORD)]


WS_CAPTION, WS_THICKFRAME, WS_MAXIMIZEBOX = 0x00C00000, 0x00040000, 0x00010000
NOZ_NOACT = 0x4 | 0x10
ICON = ""  # 投屏窗口在任务栏里的图标，由主程序填
GRAB = 8  # 画面外面还能抓住边的宽度
CURSORS = {(1, 0): 32644, (0, 1): 32645, (1, 1): 32642, (1, -1): 32643}  # 左右 / 上下 / 两种斜向


# ---------------- 形状 ----------------
def corner_radius(w: int, h: int) -> float:
    """iPhone 14 Pro Max 的屏幕宽 430、圆角 55，就是短边的 12.8%（别的 iPhone 在 10%~15%）；iPad、电视那种比较方的画面用小圆角。"""
    short, long = min(w, h), max(w, h)
    return short * (55 / 430 if long / short > 1.9 else 0.035)


@lru_cache(maxsize=32)
def _arc(r: float) -> tuple:
    """左上角的弧线，从左边到上边。苹果的“连续圆角”比普通圆弧起得早、收得缓。"""
    e, n, k = r * 1.528, 3.257, 40
    pts = []
    for i in range(k + 1):
        t = math.pi / 2 * i / k
        pts.append((e * (1 - math.cos(t) ** (2 / n)), e * (1 - math.sin(t) ** (2 / n))))
    return tuple(pts)


def _region(w: int, h: int, r: float):
    a = _arc(r)
    pts = [*a, *((w - x, y) for x, y in reversed(a)), *((w - x, h - y) for x, y in a), *((x, h - y) for x, y in reversed(a))]
    arr = (wintypes.POINT * len(pts))(*((round(x), round(y)) for x, y in pts))
    return gdi32.CreatePolygonRgn(arr, len(pts), 2)


@lru_cache(maxsize=4)
def _corner_tile(r: float) -> Image.Image:
    """左上角那一小块黑边（放大 4 倍画再缩小，边缘就平滑）。"""
    size, z = GRAB + math.ceil(r * 1.6) + 4, 4
    img = Image.new("L", (size * z, size * z), 0)
    d = ImageDraw.Draw(img)
    for grow, val in ((2, 255), (-1, 1)):
        o = GRAB - grow
        d.polygon([((o + x) * z, (o + y) * z) for x, y in _arc(r + grow)] + [(size * z, o * z), (size * z, size * z), (o * z, size * z)], fill=val)
    return img.reduce(z).point(lambda v: max(v, 1))


def _alpha(w: int, h: int, r: float) -> Image.Image:
    W, HH = w + 2 * GRAB, h + 2 * GRAB
    img = Image.new("L", (W, HH), 1)  # 1/255：看不见，但鼠标点得到
    d = ImageDraw.Draw(img)
    d.rectangle((GRAB - 2, GRAB - 2, W - GRAB + 1, HH - GRAB + 1), outline=255, width=3)
    t = _corner_tile(r)
    s = min(t.width, W // 2, HH // 2)
    t = t.crop((0, 0, s, s))
    fx, fy = Image.Transpose.FLIP_LEFT_RIGHT, Image.Transpose.FLIP_TOP_BOTTOM
    img.paste(t, (0, 0))
    img.paste(t.transpose(fx), (W - s, 0))
    img.paste(t.transpose(fy), (0, HH - s))
    img.paste(t.transpose(fx).transpose(fy), (W - s, HH - s))
    return img


def _black(alpha: Image.Image) -> bytes:
    """纯黑、只有透明度在变的一层，转成 Windows 要的像素。绝大多数行一模一样，一样的只转一次，整屏也只要十来毫秒。"""
    w, h = alpha.size
    raw, out, last, row = alpha.tobytes(), [], None, b""
    for y in range(h):
        line = raw[y * w:(y + 1) * w]
        if line != last:
            buf = bytearray(w * 4)
            buf[3::4] = last = line
            row = bytes(buf)
        out.append(row)
    return b"".join(out)


# ---------------- 悬浮按钮条 ----------------
BTN_W, BTN_H, PAD = 46, 34, 4  # 96 DPI 下的大小
MIN, FULL, CLOSE = 0, 1, 2


def bar_size(k: float) -> tuple[int, int]:
    return round((BTN_W * 3 + PAD * 2) * k), round((BTN_H + PAD * 2) * k)


@lru_cache(maxsize=16)
def _bar(k: float, hot: int, full: bool) -> Image.Image:
    """半透明小胶囊；hot 是鼠标正指着的按钮（-1 没有）。放大 4 倍画再缩小。"""
    w, h = bar_size(k)
    z = 4 * k
    img = Image.new("RGBA", (w * 4, h * 4), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, w * 4 - 1, h * 4 - 1), h * 2, fill=(28, 28, 30, 215))
    for i in range(3):
        x0, y0 = (PAD + BTN_W * i) * z, PAD * z
        if i == hot:
            d.rounded_rectangle((x0, y0, x0 + BTN_W * z, y0 + BTN_H * z), BTN_H * z / 2,
                                fill=(225, 60, 55, 245) if i == CLOSE else (88, 88, 93, 235))
        cx, cy, a, t = x0 + BTN_W * z / 2, y0 + BTN_H * z / 2, 6 * z, round(1.8 * z)
        line = lambda *p: d.line([(cx + x * a, cy + y * a) for x, y in p], fill="white", width=t, joint="curve")  # noqa: B023,E731
        if i == MIN:
            line((-1, 0), (1, 0))
        elif i == CLOSE:
            line((-.85, -.85), (.85, .85))
            line((-.85, .85), (.85, -.85))
        else:  # 全屏：两个朝外的角；已经全屏：两个朝里的角
            for s in (1, -1):
                line(*(((s * .25, -s), (s * .25, -s * .25), (s, -s * .25)) if full else ((s * .1, -s), (s, -s), (s, -s * .1))))
    return img.reduce(4)


def monitor(x, y, work=True) -> tuple[int, int, int, int]:
    mi = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
    user32.GetMonitorInfoW(user32.MonitorFromPoint(wintypes.POINT(int(x), int(y)), 2), ctypes.byref(mi))
    r = mi.rcWork if work else mi.rcMonitor
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def _cursor() -> tuple[int, int]:
    p = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


# ---------------- 窗口 ----------------
_frames: dict[int, "PhoneFrame"] = {}


@WNDPROC
def _proc(hwnd, msg, wp, lp):
    f = _frames.get(hwnd)
    if f:
        try:
            res = f.on_message(msg, wp)
            if res is not None:
                return res
        except Exception:  # noqa: BLE001  鼠标处理出错不能把整个线程弄崩
            pass
    return user32.DefWindowProcW(hwnd, msg, wp, lp)


def _register():
    if not getattr(_register, "done", False):
        wc = WNDCLASS(style=0x8, lpfnWndProc=_proc, hInstance=kernel32.GetModuleHandleW(None),  # 0x8 = 收双击
                      lpszClassName="XiaoXiaoPhoneFrame")
        user32.RegisterClassW(ctypes.byref(wc))
        _register.done = True


class PhoneFrame:
    def __init__(self, target: int, video, view, save_view, on_green=None):
        """view：记住的 (中心x, 中心y, 长边)，没有就按手机画面原始大小放屏幕中间。"""
        _register()
        self.target, self.video, self.save_view = target, video, save_view
        r = wintypes.RECT()
        user32.GetWindowRect(target, ctypes.byref(r))
        ax, ay, aw, ah = monitor((r.left + r.right) // 2, (r.top + r.bottom) // 2)
        self.cx, self.cy, self.edge = view or (ax + aw / 2, ay + ah / 2, max(video))
        self.on_green, self._born, self._greens = on_green, time.time(), 0  # 刚连上的几秒盯着有没有整片绿屏
        self.full = False
        self.rect = None      # 投屏窗口现在应该在的位置
        self._drawn = None    # 盖层画过的大小，没变就不重画
        self._shape = None    # 裁过的形状
        self._drag = None
        self._bar_on, self._hot, self._press, self._mouse = False, -1, -1, (0.0, None)
        self._bar_a, self._fade = 0.0, None  # 按钮条现在有多显眼（0~1）；正在进行的淡入淡出 (开始时间, 起点)
        self.hwnd = user32.CreateWindowExW(0x80000 | 0x80, "XiaoXiaoPhoneFrame", "", 0x80000000, 0, 0, 1, 1,
                                           target, None, kernel32.GetModuleHandleW(None), None)
        ctypes.windll.imm32.ImmAssociateContext(self.hwnd, None)  # 关掉中文输入法，不然字母快捷键会被它吃掉
        _frames[self.hwnd] = self
        for which, size in ((0, 16), (1, 32)):  # 小图标、任务栏大图标；不设的话任务栏里是个白板图标
            px = round(size * user32.GetDpiForWindow(target) / 96)
            if icon := ICON and user32.LoadImageW(None, ICON, 1, px, px, 0x10):
                user32.SendMessageTimeoutW(target, 0x80, which, icon, 2, 300, None)
        self.layout()

    # ---------- 摆放 ----------
    def layout(self):
        if self.full:
            self._apply(monitor(self.cx, self.cy, work=False))
            return
        vw, vh = self.video
        ax, ay, aw, ah = monitor(self.cx, self.cy)
        k = min(max(self.edge, 240) / max(vw, vh), aw / vw, ah / vh)
        w, h = round(vw * k), round(vh * k)
        x = min(max(round(self.cx - w / 2), ax), ax + aw - w)
        y = min(max(round(self.cy - h / 2), ay), ay + ah - h)
        self._apply((x, y, w, h))

    def _resize_live(self, rect):
        """正在拉大小：画面窗口变一次大小要十来毫秒，黑边是另一个窗口，跟着变就会一前一后地抖。
        所以拉的过程中先把黑边收起来，只变画面和圆角，松手再画回去。"""
        x, y, w, h = self.rect = rect
        if self._drawn:
            self._bar_on, self._bar_a, self._fade = False, 0.0, None
            self._tuck(x, y)
            self._drawn = None
        user32.SetWindowPos(self.target, None, x, y, w, h, NOZ_NOACT)
        user32.SetWindowRgn(self.target, _region(w, h, round(corner_radius(w, h), 1)), True)
        self._shape = None

    def _picture(self) -> tuple[int, int, int, int]:
        """画面窗口该占的位置。全屏时不铺满屏幕，只占画面本来的比例，剩下的黑边由盖层画：
        铺满的话，有的电脑显卡会把画面直接拉宽到整个屏幕（比如 21:9 的显示器）。"""
        x, y, w, h = self.rect
        if not self.full:
            return self.rect
        vw, vh = self.video
        k = min(w / vw, h / vh)
        pw, ph = min(w, round(vw * k)), min(h, round(vh * k))
        return x + (w - pw) // 2, y + (h - ph) // 2, pw, ph

    def _apply(self, rect):
        x, y, w, h = self.rect = rect
        px, py, pw, ph = self._picture()
        style = user32.GetWindowLongPtrW(self.target, -16)
        bare = style & ~(WS_CAPTION | WS_THICKFRAME | WS_MAXIMIZEBOX)
        if style != bare:
            user32.SetWindowLongPtrW(self.target, -16, bare)
        r = 0 if self.full else round(corner_radius(w, h), 1)
        look = (w, h, pw, ph, r, round(self._bar_a, 2), self._hot, self.full)
        layer = self._paint(x, y, w, h, r) if look != self._drawn else None  # 先画好，画面窗口动了马上就能换上
        if layer and self._drawn and self._drawn[-1] != self.full:
            # 进出全屏：画面窗口变大小要一两百毫秒，这段时间不能让旧的手机黑框留在上面
            if self.full:  # 先换上全屏的黑边，画面再在中间变大
                self._show(x - GRAB, y - GRAB, *layer)
                self._drawn, layer = look, None
                user32.SetWindowRgn(self.target, None, True)
                self._shape = (pw, ph, r)
            else:  # 先收起全屏的黑边，画面缩好了再套上手机黑框
                self._tuck(x, y)
        user32.SetWindowPos(self.target, None, px, py, pw, ph, NOZ_NOACT | (0x20 if style != bare else 0))
        if self._shape != (pw, ph, r):
            user32.SetWindowRgn(self.target, _region(pw, ph, r) if r else None, True)
            self._shape = (pw, ph, r)
        if layer:
            self._show(x - GRAB, y - GRAB, *layer)
            self._drawn = look
        else:
            user32.SetWindowPos(self.hwnd, None, x - GRAB, y - GRAB, 0, 0, NOZ_NOACT | 0x1)
        if not user32.IsWindowVisible(self.hwnd) and not user32.IsIconic(self.target):
            user32.ShowWindow(self.hwnd, 4)  # 显示但不抢焦点

    def _tuck(self, x, y):
        """把盖层缩成一个看不见的点；不能隐藏，否则收不到鼠标。"""
        self._show(x, y, (1, 1), b"\0\0\0\1")

    def _paint(self, x, y, w, h, r) -> tuple:
        """画好盖层，返回 (大小, 像素)，交给 _show 换上。"""
        a = _alpha(w, h, r) if r else Image.new("L", (w + 2 * GRAB, h + 2 * GRAB), 1)
        if self.full:  # 画面以外的地方涂成全黑
            px, py, pw, ph = self._picture()
            left, top = px - x + GRAB, py - y + GRAB
            a.paste(255, (0, 0, *a.size))
            a.paste(1, (left, top, left + pw, top + ph))
        W = a.width
        if self._bar_a <= 0:
            return a.size, _black(a)
        bx, by, bw, bh = self._bar_rect()
        left, top = bx - x + GRAB, by - y + GRAB
        *rgb, ba = _bar(self._scale(), self._hot, self.full).split()
        if self._bar_a < 1:
            ba = ba.point([round(v * self._bar_a) for v in range(256)])
        under = a.crop((left, top, left + bw, top + bh))
        # Windows 要的顺序是蓝绿红，并且先乘好透明度
        tile = Image.merge("RGBA", (*(ImageChops.multiply(c, ba) for c in reversed(rgb)), ImageChops.lighter(ba, under))).tobytes()
        data = bytearray(_black(a))
        for k in range(bh):  # 把按钮条那一小块贴进去
            at = ((top + k) * W + left) * 4
            data[at:at + bw * 4] = tile[k * bw * 4:(k + 1) * bw * 4]
        return a.size, bytes(data)

    def _show(self, x, y, size, data):
        W, HH = size
        bi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), W, -HH, 1, 32)
        bits, screen = _P(), user32.GetDC(None)
        dc = gdi32.CreateCompatibleDC(screen)
        bmp = gdi32.CreateDIBSection(screen, ctypes.byref(bi), 0, ctypes.byref(bits), None, 0)
        if bmp:
            ctypes.memmove(bits, data, len(data))
            old = gdi32.SelectObject(dc, bmp)
            blend = (ctypes.c_ubyte * 4)(0, 0, 255, 1)
            user32.UpdateLayeredWindow(self.hwnd, screen, ctypes.byref(wintypes.POINT(x, y)),
                                       ctypes.byref(wintypes.SIZE(W, HH)), dc, ctypes.byref(wintypes.POINT(0, 0)),
                                       0, ctypes.byref(blend), 2)
            gdi32.SelectObject(dc, old)
            gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(dc)
        user32.ReleaseDC(None, screen)

    def _scale(self) -> float:
        """按屏幕缩放放大按钮；窗口拉得很小时按钮条也跟着缩小。"""
        k = user32.GetDpiForWindow(self.hwnd) / 96
        return round(min(k, self.rect[2] * 0.8 / bar_size(1)[0]), 2)

    def _bar_rect(self):
        x, y, w, h = self.rect
        bw, bh = bar_size(self._scale())
        top = h * 0.065 if h / w > 1.9 and not self.full else 14  # 竖着的手机：让开灵动岛和状态栏
        return x + (w - bw) // 2, y + round(top), bw, bh

    def _button_at(self, px, py) -> int:
        if not self._bar_on:
            return -1
        x, y, w, h = self._bar_rect()
        k = self._scale()
        i = int((px - x - PAD * k) // (BTN_W * k))
        return i if x <= px < x + w and y <= py < y + h and 0 <= i <= 2 else -1

    def _hover(self, on=True):
        """鼠标动了 / 离开了：浮出或收起按钮条。"""
        pos = _cursor()
        if on:
            if pos == self._mouse[1]:  # 窗口自己变了也会收到“鼠标移动”，位置没变就不算
                return
            self._mouse = (time.time(), pos)
            t = TRACKMOUSEEVENT(ctypes.sizeof(TRACKMOUSEEVENT), 2, self.hwnd, 0)  # 离开时通知我
            user32.TrackMouseEvent(ctypes.byref(t))
        if on != self._bar_on:
            self._bar_on = on
            if self.full:  # 全屏时整层很大，逐帧重画会拖慢画面，直接出现
                self._bar_a = float(on)
            else:
                self._fade = (time.perf_counter(), self._bar_a)
                user32.SetTimer(wintypes.HWND(self.hwnd), 1, 10, None)
        self._hot = self._button_at(*pos) if on else -1
        self._apply(self.rect)

    def _fade_step(self):
        """按钮条像 iPhone 的播放控件那样淡入淡出。"""
        if self._fade:
            t0, a0 = self._fade
            t = min(1.0, (time.perf_counter() - t0) / 0.2)
            self._bar_a = a0 + (float(self._bar_on) - a0) * (1 - (1 - t) ** 3)
            if t < 1:
                self._apply(self.rect)
                return
        self._fade = None
        user32.KillTimer(wintypes.HWND(self.hwnd), 1)
        self._apply(self.rect)

    def act(self, what):
        if what == MIN:
            self._bar_on, self._hot, self._bar_a, self._fade = False, -1, 0.0, None
            self._apply(self.rect)
            user32.ShowWindowAsync(wintypes.HWND(self.target), 6)
        elif what == FULL:
            self.toggle_full()
        elif what == CLOSE:
            user32.PostMessageW(self.target, 0x10, 0, 0)

    def tick(self, video):
        """定时检查：手机横竖屏变了就重新摆；播放组件自己改了窗口大小就改回来。"""
        if self._drag or user32.IsIconic(self.target):
            return
        self._watch_green()
        if user32.GetForegroundWindow() == self.target:
            user32.SetForegroundWindow(self.hwnd)  # 键盘交给盖层，快捷键才收得到
        if self._bar_on and self._hot < 0 and time.time() - self._mouse[0] > 2.5:
            self._hover(False)  # 鼠标停着不动也收起来，看视频不挡画面
        if video and video != self.video:
            self.video = video
            self.layout()
            return
        r = wintypes.RECT()
        user32.GetWindowRect(self.target, ctypes.byref(r))
        now = (r.left, r.top, r.right - r.left, r.bottom - r.top)
        if now != self._picture() or user32.GetWindowLongPtrW(self.target, -16) & WS_CAPTION == WS_CAPTION:
            self._apply(self.rect)

    def _look_green(self) -> bool:
        """读投屏窗口自己的画面，抽 64 个点看是不是整片绿：显卡解码失败时就是这个样子。"""
        _, _, w, h = self._picture()
        screen = user32.GetDC(None)
        dc = gdi32.CreateCompatibleDC(screen)
        bmp = gdi32.CreateCompatibleBitmap(screen, w, h)
        old = gdi32.SelectObject(dc, bmp)
        try:
            if not user32.PrintWindow(self.target, dc, 2):
                return False
            for i in range(64):
                c = gdi32.GetPixel(dc, int(w * (.1 + .8 * (i % 8) / 7)), int(h * (.1 + .8 * (i // 8) / 7)))
                if c & 255 > 40 or c >> 16 & 255 > 40 or not 50 < c >> 8 & 255 < 180:
                    return False
            return True
        finally:
            gdi32.SelectObject(dc, old)
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(dc)
            user32.ReleaseDC(None, screen)

    def _watch_green(self):
        age = time.time() - self._born
        if not self.on_green or age < 1.5:
            return
        self._greens = self._greens + 1 if self._look_green() else 0
        if self._greens >= 8:  # 连续一秒半都是绿的，不是刚好看到绿色画面
            self.on_green()
        if self._greens >= 8 or age > 8:
            self.on_green = None

    def close(self):
        _frames.pop(self.hwnd, None)
        user32.DestroyWindow(self.hwnd)

    def _save(self):
        x, y, w, h = self.rect
        self.cx, self.cy, self.edge = x + w / 2, y + h / 2, max(w, h)
        self.save_view([round(self.cx), round(self.cy), self.edge])

    # ---------- 鼠标 ----------
    def _zone(self, px, py) -> tuple[int, int]:
        """鼠标在哪条边上：(横向 -1 左 / 1 右，纵向 -1 上 / 1 下)，(0, 0) 是画面中间。"""
        if self.full:
            return 0, 0
        x, y, w, h = self.rect
        r = corner_radius(w, h)
        near = lambda d: -1 if d[0] else 1 if d[1] else 0  # noqa: E731
        c = max(GRAB * 2, r * 0.45)  # 弧线往里收，角上要抓得更宽
        cor = near((px < x + c, px >= x + w - c)), near((py < y + c, py >= y + h - c))
        if all(cor):
            return cor
        return near((px < x + 6, px >= x + w - 6)), near((py < y + 6, py >= y + h - 6))

    def on_message(self, msg, wp):
        if msg == 0x113:  # 淡入淡出的定时器
            self._fade_step()
            return 0
        if msg == 0x20:  # WM_SETCURSOR
            if not self._drag and self._button_at(*_cursor()) >= 0:
                user32.SetCursor(user32.LoadCursorW(None, 32649))  # 小手
                return 1
            zx, zy = self._drag[0] if self._drag else self._zone(*_cursor())
            key = (1, zx * zy) if zx and zy else (abs(zx), abs(zy))
            user32.SetCursor(user32.LoadCursorW(None, CURSORS.get(key, 32512)))
            return 1
        if msg in (0x201, 0x203) and self._button_at(*_cursor()) >= 0:  # 按在按钮上（连点也算）
            self._press = self._button_at(*_cursor())
            return 0
        if msg == 0x202 and self._press >= 0:
            what, self._press = self._press, -1
            if self._button_at(*_cursor()) == what:
                self.act(what)
            return 0
        if msg == 0x200 and not self._drag:
            self._hover()
            return 0
        if msg == 0x2A3 and not self._drag:  # 鼠标离开窗口
            self._press = -1
            self._hover(False)
            return 0
        if msg == 0x100:  # 快捷键
            ctrl = user32.GetKeyState(0x11) < 0
            if wp == 0x57 and ctrl:
                self.act(CLOSE)
            elif wp == 0x1B and self.full or wp == 0x46 and not ctrl:
                self.act(FULL)
            elif wp == 0x4D and not ctrl:
                self.act(MIN)
            return 0
        if msg == 0x10:  # Alt+F4
            self.act(CLOSE)
            return 0
        if msg == 0x201 and not self.full:  # 左键按下
            self._drag = (self._zone(*_cursor()), _cursor(), self.rect)
            user32.SetCapture(self.hwnd)
            return 0
        if msg == 0x200 and self._drag:  # 移动
            self._move()
            return 0
        if msg == 0x202 and self._drag:  # 松开
            user32.ReleaseCapture()
            return 0
        if msg == 0x215 and self._drag:  # 拖动结束（松手，或者被系统打断）
            moved, self._drag = self._drag[2] != self.rect, None
            if moved:
                self._apply(self.rect)  # 拉大小时收起的黑边画回来
                self._save()
            return 0
        if msg == 0x203:  # 双击
            self.toggle_full()
            return 0
        if msg == 0x205:  # 右键
            self._menu()
            return 0
        if msg == 0x2:  # 投屏窗口没了，盖层跟着消失
            _frames.pop(self.hwnd, None)
        return None

    def _move(self):
        dwmapi.DwmFlush()  # 等屏幕刚刷新完再动：一帧只动一次，画面和黑边落在同一帧里
        (zx, zy), (sx, sy), (x, y, w, h) = self._drag
        px, py = _cursor()
        dx, dy = px - sx, py - sy
        if not zx and not zy:
            ax, ay, aw, ah = monitor(px, py)  # 左右可以移出屏幕，至少留 60 像素免得找不回来；上下都拦住
            self._apply((min(max(x + dx, ax + 60 - w), ax + aw - 60), max(min(y + dy, ay + ah - h), ay), w, h))
            return
        vw, vh = self.video
        nw, nh = w + dx * zx, h + dy * zy
        # 抓角：取鼠标离对角线最近的那一点，拉起来最顺手
        k = (nw * vw + nh * vh) / (vw * vw + vh * vh) if zx and zy else nw / vw if zx else nh / vh
        _, ay, aw, ah = monitor(x + w / 2, y + h / 2)
        # 拉的时候对面那条边钉住不动，碰到屏幕上下边就不再变大；要是边拉边挪位置，画面会一直抖。
        # 只拉左右时一般钉住上边；窗口已经贴着屏幕底了就钉住下边，往上长
        pin_bottom = zy < 0 or zy == 0 and y + h >= ay + ah - 2
        room = max(h, y + h - ay if pin_bottom else ay + ah - y)
        k = max(240 / max(vw, vh), min(k, aw / vw, ah / vh, room / vh))
        nw, nh = round(vw * k), round(vh * k)
        rect = (x + w - nw if zx < 0 else x, y + h - nh if pin_bottom else y, nw, nh)
        if rect != self.rect:
            self._resize_live(rect)

    def toggle_full(self):
        self._drag, self.full = None, not self.full
        self._bar_a, self._fade = float(self._bar_on), None
        self.layout()

    def _menu(self):
        m = user32.CreatePopupMenu()
        for i, text in ((1, "退出全屏\tF / Esc" if self.full else "全屏\tF"), (2, "恢复手机原始大小"),
                        (3, "缩小到任务栏\tM"), (0, None), (4, "关闭\tCtrl+W")):
            user32.AppendMenuW(m, 0 if text else 0x800, i, text)
        user32.SetForegroundWindow(self.hwnd)  # 不这样的话，点别处菜单不会消失
        cmd = user32.TrackPopupMenu(m, 0x100 | 0x2, *_cursor(), 0, self.hwnd, None)
        user32.DestroyMenu(m)
        if cmd == 1:
            self.act(FULL)
        elif cmd == 2:
            self.full, self.edge = False, max(self.video)
            self.layout()
            self._save()
        elif cmd == 3:
            self.act(MIN)
        elif cmd == 4:
            self.act(CLOSE)
