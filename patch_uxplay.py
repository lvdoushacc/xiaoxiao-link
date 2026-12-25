"""把投屏组件 uxplay-windows.exe 汉化成「小小互联投屏.exe」，并换上小小互联的 logo，原版不动。

做法：界面文字在程序里是普通的以 0 结尾的字符串，把它们原地换成中文（UTF-8），
新文字不能比原来的格子长（格子 = 原字符串 + 后面用来对齐的空白）。
声音也在这里修：组件本来网络一抖、丢一包就断音（见 steady_sound）。
投屏组件（便携版，放在项目的 uxplay 文件夹）升级后重新运行一次：  python patch_uxplay.py
"""
import ctypes
import os
import re
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent / "uxplay" / "uxplay-windows.exe"
OUT_NAME = "小小互联投屏.exe"
ICON = Path(__file__).resolve().parent / "icon.ico"  # make_icon.py 生成的小房子

# 原文 -> 中文
ZH = {
    "System tray not available.": "系统托盘不可用。",
    "Error": "错误",
    "Quit": "退出",
    "Restart": "重启",
    "Restart the app or disconnect current session to apply new arguments.":
        "重启投屏或断开当前连接后，新参数才会生效。",
    "Please restart the uxplay-windows to apply changes.\n\n(Right click the tray icon to Quit.)":
        "请重启投屏组件让设置生效。\n\n（右键托盘图标可以退出）",
    "Server running": "投屏服务运行中",
    "Server stopped": "投屏服务已停止",
    "Enable Autostart": "开机自动启动",
    "Disable Autostart": "关闭开机自启",
    "Bonjour Service is required for discovery (mDNS). It is not installed.\n\nDo you want to install it now?":
        "需要局域网发现服务，手机才能搜到电脑，但它还没安装。\n\n现在安装吗？",
    "-n uxplay-windows -nh": "-n 小小互联 -nh",
    "Bonjour Service Required": "需要发现服务",
    "Bonjour Service is required. The application will now exit.": "缺少发现服务，程序即将退出。",
    "Bonjour Service Missing": "缺少发现服务",
    "Starting installation of 'Bonjour Service'. Follow any UAC prompt.":
        "开始安装发现服务，弹出权限提示时请点“是”。",
    "Installing Bonjour Service": "正在安装发现服务",
    "Bonjour Service installed successfully.\nThe application will restart.": "发现服务安装成功。\n程序将重新启动。",
    "Installation Complete": "安装完成",
    "Failed to install 'Bonjour Service'.\n\nThe application will now exit.": "发现服务安装失败。\n\n程序即将退出。",
    "Installation Failed": "安装失败",
    "Session ended, restarting server to stay ready...": "连接已断开，正在重新准备…",
    "Initializing...": "正在启动…",
    "Enable Bluetooth Discovery": "启用蓝牙发现",
    "Force Fullscreen (must select renderer)": "强制全屏（需先选渲染方式）",
    "Video Renderer (Auto)": "渲染方式（自动）",
    "Edit UxPlay Arguments (Advanced)": "编辑启动参数（高级）",
    "List UxPlay arguments": "查看全部参数",
    "License Information": "许可证信息",
    "License file not found:": "找不到许可证文件：",
    "AirPlay Video Stream": "小小互联投屏",
    "Engine exited with code %1": "投屏引擎已退出（%1）",
}
# 只打印到调试输出、用户永远看不到的字符串：清空它们，腾出地方给放不下的中文
DONORS = [
    "found window to rename, setting new name...",
    "Starting UxPlay engine with arguments:",
    "Beacon didn't terminate, killing",
    "Beacon stopped and cleaned up",
    "Beacon process started watching:",
    "Stopping beacon process",
    "Unable to determine module directory",
    "GetModuleFileNameW failed",
    "onAirplayStarted()!",
]
# 托盘提示里显示的程序名（第二处；第一处是存设置用的文件夹名，不能改）
APP_NAME_HIT = 2


def slot(buf: bytearray, start: int, n: int) -> int:
    """原字符串长度 n，加上后面全是 0 的对齐空白，返回能放下的最大字节数（留 1 个给结尾 0）。"""
    end = start + n
    while end < len(buf) and buf[end] == 0 and end - start < n + 32:
        end += 1
    return end - start - 1


def ui_region(buf: bytearray) -> tuple[int, int]:
    """界面文字都挤在托盘菜单文字附近，只在这一段里改，免得碰到别处同名的字符串。"""
    a = buf.find(b"\0Enable Autostart\0")
    if a < 0:
        raise SystemExit("这个版本的投屏组件认不出来，没法汉化")
    return a - 0x1000, a + 0x1000


def find_cstr(buf: bytearray, text: str, nth: int = 1) -> int:
    """在界面文字区里找到第 nth 个“前后都是 0”的完整字符串。"""
    needle = text.encode()
    lo, hi = ui_region(buf)
    pos, hit = lo, 0
    while (i := buf.find(needle, pos, hi)) != -1:
        pos = i + 1
        if (i == 0 or buf[i - 1] == 0) and buf[i + len(needle)] == 0:
            hit += 1
            if hit == nth:
                return i
    return -1


class PE:
    """够用就行的 PE 解析：文件偏移 <-> 内存地址（RVA）。"""

    def __init__(self, buf: bytearray):
        e = int.from_bytes(buf[0x3C:0x40], "little")
        nsec = int.from_bytes(buf[e + 6:e + 8], "little")
        opt = int.from_bytes(buf[e + 20:e + 22], "little")
        self.secs = []
        for k in range(nsec):
            h = e + 24 + opt + 40 * k
            name = bytes(buf[h:h + 8]).rstrip(b"\0").decode("ascii", "replace")
            va, raw_size, raw_ptr = (int.from_bytes(buf[h + o:h + o + 4], "little") for o in (12, 16, 20))
            self.secs.append((name, va, raw_ptr, raw_size))

    def rva(self, off: int) -> int:
        for _, va, ptr, size in self.secs:
            if ptr <= off < ptr + size:
                return va + off - ptr
        raise ValueError(off)

    def section(self, name: str):
        return next((ptr, size, va) for n, va, ptr, size in self.secs if n == name)


def refs_to(buf: bytearray, pe: PE, target_off: int) -> list[int]:
    """找出代码里所有 `lea 寄存器, [rip+偏移]` 指向这个字符串的地方，返回偏移量字段的位置。"""
    t_rva = pe.rva(target_off)
    ptr, size, va = pe.section(".text")
    hits = []
    for m in re.finditer(rb"[\x48\x4c]\x8d", buf[ptr:ptr + size]):
        p = ptr + m.start() + 3  # REX, 8D, ModRM 之后就是 4 字节偏移
        if (buf[p - 1] & 0xC7) != 0x05:
            continue
        disp = int.from_bytes(buf[p:p + 4], "little", signed=True)
        if va + (p - ptr) + 4 + disp == t_rva:
            hits.append(p)
    return hits


# 丢了一包声音时，原版停下来等手机补寄，攒满 32 包（0.35 秒）才肯跳过它，比余粮还久，每丢一包就卡一下。
# 改成攒满 10 包（0.11 秒）：补寄来得及的照样补上，来不及的只少 0.01 秒。
WAIT_PACKETS = 10


def clock_code(at: int, now: int, offset: int) -> bytes:
    """一小段机器码，放在地址 at：每来一段声音，算出它该在电脑的什么时间放（结果放 rax）。
    now 是组件里“现在几点”函数的地址，offset 是存“两边钟差多少”的格子的地址。

        新差 = 现在几点 - 手机写的时间          # 路上越快，这个数越小
        还没有旧差，或新差更小，或差出 0.5 秒以上：旧差 = 新差
        否则：旧差 += (新差 - 旧差) / 512       # 慢慢跟（约 6 秒），路上偶尔慢一下不会带偏，钟走得快慢不同也跟得上
        返回 手机写的时间 + 旧差"""
    rel = lambda end, target: (target - at - end).to_bytes(4, "little", signed=True)  # noqa: E731
    return (b"\x48\x83\xec\x28"                    # sub rsp,28h
            b"\xe8" + rel(9, now) +                # call now
            b"\x48\x8b\x4b\x20"                    # mov rcx,[rbx+20h]  手机写的时间
            b"\x48\x29\xc8"                        # sub rax,rcx        新差
            b"\x48\x8b\x15" + rel(23, offset) +   # mov rdx,[offset]   旧差
            b"\x49\x89\xc0\x49\x29\xd0"            # mov r8,rax; sub r8,rdx
            b"\x48\x85\xd2\x74\x17"                # test rdx,rdx; je 换
            b"\x4d\x85\xc0\x7e\x12"                # test r8,r8; jle 换
            b"\x49\x81\xf8\x00\x65\xcd\x1d\x7f\x09"  # cmp r8,500000000; jg 换
            b"\x49\xc1\xf8\x09\x4c\x01\xc2\xeb\x03"  # sar r8,9; add rdx,r8; jmp 存
            b"\x48\x89\xc2"                        # 换：mov rdx,rax
            b"\x48\x89\x15" + rel(67, offset) +   # 存：mov [offset],rdx
            b"\x48\x8d\x04\x11"                    # lea rax,[rcx+rdx]
            b"\x48\x83\xc4\x28\xc3")              # add rsp,28h; ret


def steady_sound(buf: bytearray, pe: PE, spare: list):
    """修镜像声音一卡一卡，改三处：
    1. 照手机写的时间放。画面和声音原本共用 -vsync 一个开关，我们用 -vsync no 让画面一到就显示，声音也就变成一到就放，
       没有余粮。手机写好了每一段该什么时候放，照着放，再统一晚一点（mirror.py 里的 -vsync 200），就有余粮。
       程序调用 audio_renderer_init(…, &audio_sync, &video_sync, …) 时，把最后这个地址改指向一个永远是 1 的字节。
    2. 随时对表。原版只在刚连上时对一次手机和电脑的钟：那一下要是刚好慢了，或者两边钟快慢不同，余粮就越来越不准。
       改成每一段都对，做法见 clock_code。
    3. 丢包少等一会儿，见 WAIT_PACKETS。
    4. 只用 IPv4。电脑在 IPv6 上通常有两个地址（固定的和临时的）：手机连的是一个，组件用 UDP 回信时 Windows 却常从另一个发，
       手机不认就扔掉。结果请手机补寄丢掉的声音、和手机对时间，全都没有回音。IPv4 只有一个地址，不会认错。"""
    def only(pattern: bytes) -> int:
        hits = list(re.finditer(pattern, buf, re.S))
        if len(hits) != 1:
            raise SystemExit("这个版本的投屏组件认不出声音部分，没法修断音")
        return hits[0].start(1)

    # lea r9,[video_sync]; lea r8,[audio_sync]; mov rcx,[render_logger]; mov [rsp+20h],rax; call audio_renderer_init
    p = only(rb"\x4c\x8d\x0d(....)\x4c\x8d\x05....\x48\x8b\x0d....\x48\x89\x44\x24\x20\xe8")
    # audio_process：mov rax,[remote_clock_offset]; test rax,rax; je 对表; add rax,[rbx+20h]; movzx edx,[rbx+8]
    sync = only(rb"(\x48\x8b\x05....\x48\x85\xc0\x74\x72\x48\x03\x43\x20)\x0f\xb6\x53\x08")
    # “对表”那一段：mov rax,[rbx+18h]; test rax,rax; je 过去；过去之后是 call get_local_time
    first = sync + 12 + 0x72
    if buf[first:first + 9] != b"\x48\x8b\x43\x18\x48\x85\xc0\x0f\x84":
        raise SystemExit("这个版本的投屏组件认不出对表的地方，没法修断音")
    num = lambda at: int.from_bytes(buf[at:at + 4], "little", signed=True)  # noqa: E731
    call = first + 13 + num(first + 9)
    ptr, size, va = pe.section(".text")
    head = buf.index(b".text\0\0\0")  # 节表里的这一行；+8 是实际长度
    used = int.from_bytes(buf[head + 8:head + 12], "little")
    cave = ptr + used + 15 & ~15  # 代码段末尾的空白，放 clock_code
    if buf[call] != 0xE8 or cave + 76 > ptr + size or any(buf[ptr + used:ptr + size]):
        raise SystemExit("投屏组件里没有放对表代码的地方，没法修断音")
    # raop_buffer_dequeue：… cmp dx,31; jle 继续等
    wait = only(rb"\x0b\x74\x24\x38\x75\x06\x66\x83\xfa(\x1f)\x7e")
    # httpd_start：mov edx,1; mov rcx,rsi; call netutils_init_socket（开 IPv6 的门）; mov [rbx+5Ch],eax; cmp eax,-1
    ipv6 = only(rb"\xba\x01\0\0\0\x48\x89\xf1(\xe8....)\x89\x43\x5c\x83\xf8\xff\x74")
    box = next((b for b in spare if b[1] - b[0] >= 2), None)
    if not box:
        raise SystemExit("投屏组件里没有空位了，没法修断音")
    buf[box[0]] = 1
    buf[p:p + 4] = (pe.rva(box[0]) - pe.rva(p) - 4).to_bytes(4, "little", signed=True)
    box[0] += 2  # 1 后面留一个 0
    code = clock_code(pe.rva(cave), pe.rva(call) + 5 + num(call + 1), pe.rva(sync) + 7 + num(sync + 3))
    buf[cave:cave + len(code)] = code
    buf[head + 8:head + 12] = size.to_bytes(4, "little")
    # 原来那 16 个字节换成 call clock_code，剩下的是什么都不做的 nop
    buf[sync:sync + 16] = (b"\xe8" + (pe.rva(cave) - pe.rva(sync) - 5).to_bytes(4, "little", signed=True)
                           + b"\x0f\x1f\x84\0\0\0\0\0" + b"\x0f\x1f\0")
    buf[wait] = WAIT_PACKETS - 1
    buf[ipv6:ipv6 + 5] = b"\xb8\xff\xff\xff\xff"  # mov eax,-1：当作没开成，组件本来就会接着只用 IPv4
    print("  声音：照手机的时间放，随时对表，丢包最多等 0.11 秒，只用 IPv4")


def patch(src: Path) -> bytearray:
    buf = bytearray(src.read_bytes())
    pe = PE(buf)
    jobs = [(en, find_cstr(buf, en), zh) for en, zh in ZH.items()]
    jobs.append(("uxplay-windows", find_cstr(buf, "uxplay-windows", APP_NAME_HIT), "小小互联投屏"))
    spare = []  # 原地改短后剩下的空格子 [起点, 终点)
    later = []
    for en, i, zh in jobs:
        if i < 0:
            print(f"  跳过（这一版里没有）：{en}")
            continue
        n, data = len(en.encode()), zh.encode()
        cap = slot(buf, i, n)
        if len(data) <= cap:
            buf[i:i + n] = b"\0" * n
            buf[i:i + len(data)] = data
            spare.append([i + len(data) + 1, i + cap + 1])
            print(f"  {en}  →  {zh}")
        else:
            later.append((en, i, zh))
    for en in DONORS if later else []:
        i = find_cstr(buf, en)
        if i >= 0:
            cap = slot(buf, i, len(en))
            buf[i:i + len(en)] = b"\0" * len(en)  # 变成空字符串，调试输出里就是一行空的
            spare.append([i + 1, i + cap + 1])
    # 放不下的：写到别处的空格子里，再把程序里引用它的地方改指过去
    for en, i, zh in later:
        data = zh.encode() + b"\0"
        box = next((b for b in spare if b[1] - b[0] >= len(data)), None)
        refs = refs_to(buf, pe, i)
        if not box or not refs:
            print(f"  放不下，保留英文：{en}")
            continue
        new = box[0]
        buf[new:new + len(data)] = data
        box[0] += len(data)
        delta = pe.rva(new) - pe.rva(i)
        for p in refs:
            disp = int.from_bytes(buf[p:p + 4], "little", signed=True) + delta
            buf[p:p + 4] = disp.to_bytes(4, "little", signed=True)
        print(f"  {en}  →  {zh}（搬家，改了 {len(refs)} 处引用）")
    steady_sound(buf, pe, spare)
    return buf


def add_version_info(exe: Path):
    from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct,
                                                     StringTable, VarFileInfo, VarStruct, VSVersionInfo)
    info = VSVersionInfo(
        ffi=FixedFileInfo(filevers=(1, 0, 3, 0), prodvers=(1, 0, 3, 0)),
        kids=[
            StringFileInfo([StringTable("080404b0", [
                StringStruct("FileDescription", "小小互联投屏"),
                StringStruct("ProductName", "小小互联"),
                StringStruct("FileVersion", "1.0.3"),
                StringStruct("ProductVersion", "1.0.3"),
                StringStruct("OriginalFilename", OUT_NAME),
                StringStruct("LegalCopyright", "基于开源 UxPlay / uxplay-windows（GPL-3.0）"),
            ])]),
            VarFileInfo([VarStruct("Translation", [0x0804, 1200])]),
        ],
    )
    from PyInstaller.utils.win32.versioninfo import write_version_info_to_executable
    write_version_info_to_executable(str(exe), info)


def replace_icon(exe: Path, ico: Path):
    """删掉程序里原来的图标，换成 ico 里的。"""
    from win32ctypes.pywin32 import win32api  # 装 PyInstaller 时自带
    RT_ICON, RT_GROUP_ICON = 3, 14
    old = []
    h = win32api.LoadLibraryEx(str(exe), 0, 2)  # 2 = 只当数据读，不运行
    try:
        for kind in (RT_ICON, RT_GROUP_ICON):
            for name in win32api.EnumResourceNames(h, kind):
                old += [(kind, name, lang) for lang in win32api.EnumResourceLanguages(h, kind, name)]
    finally:
        win32api.FreeLibrary(h)

    data = ico.read_bytes()
    count = int.from_bytes(data[4:6], "little")
    group = bytearray(data[:6])
    images = []
    for k in range(count):  # ico 里每张图的目录 16 字节：前 12 字节照搬，最后 4 字节从“文件位置”换成“图标编号”
        e = data[6 + 16 * k:22 + 16 * k]
        size, pos = int.from_bytes(e[8:12], "little"), int.from_bytes(e[12:16], "little")
        images.append(data[pos:pos + size])
        group += e[:12] + (k + 1).to_bytes(2, "little")

    # win32api.UpdateResource 不能传空数据（删除），所以直接调用系统接口
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.BeginUpdateResourceW.restype = ctypes.c_void_p
    k32.BeginUpdateResourceW.argtypes = [ctypes.c_wchar_p, ctypes.c_int]
    k32.UpdateResourceW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ushort, ctypes.c_char_p, ctypes.c_uint]
    k32.EndUpdateResourceW.argtypes = [ctypes.c_void_p, ctypes.c_int]

    def check(ok):
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
        return ok

    def put(kind, name, lang, blob):  # blob 为 None 就是删除；名字可能是编号，也可能是文字
        text = ctypes.create_unicode_buffer(name) if isinstance(name, str) else None
        check(k32.UpdateResourceW(u, kind, ctypes.addressof(text) if text else name, lang, blob, len(blob or b"")))

    u = check(k32.BeginUpdateResourceW(str(exe), 0))
    for kind, name, lang in old:
        put(kind, name, lang, None)
    for k, img in enumerate(images):
        put(RT_ICON, k + 1, 0, img)
    put(RT_GROUP_ICON, 1, 0, bytes(group))
    check(k32.EndUpdateResourceW(u, 0))


def main():
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else SRC
    if not src.is_file():
        sys.exit(f"没找到投屏组件：{src}\n请先把便携版解压到项目的 uxplay 文件夹")
    dest = src.parent / OUT_NAME  # 放在原组件旁边，它要用同一个文件夹里的 DLL
    print("汉化中：")
    buf = patch(src)
    tmp = dest.with_suffix(".tmp")
    tmp.write_bytes(buf)
    add_version_info(tmp)
    replace_icon(tmp, ICON)
    os.replace(tmp, dest)
    tray_icon = src.parent / "resources" / "icon.ico"  # 组件自己的托盘图标是单独一个文件
    if tray_icon.is_file():
        tray_icon.write_bytes(ICON.read_bytes())
    print("完成：" + str(dest))


if __name__ == "__main__":
    main()
