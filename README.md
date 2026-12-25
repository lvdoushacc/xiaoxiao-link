<div align="center">

<img src="web/logo.svg" width="112" alt="小小互联图标">

# 小小互联

**把 iPhone 投到 Windows 电脑上，顺便互相传文件。手机不用装 APP。**

[**⬇ 下载安装包**](https://github.com/lvdoushacc/xiaoxiao-link/releases/latest) · Windows 10 / 11（64 位）

<img src="docs/home.png" width="32%" alt="主界面，手机已连接">&nbsp;
<img src="docs/home-dark.png" width="32%" alt="深色主界面">&nbsp;
<img src="docs/phone.png" width="30.5%" alt="手机上的传文件网页">

</div>

## 能做什么

| | |
|---|---|
| **屏幕镜像** | 电脑上出现一块 iPhone 屏幕：圆角、没有黑边，手机横过来它也跟着横。显卡支持时最高按 4K、60 帧要画面 |
| **APP 投屏** | 在抖音、B站这类 APP 里点「投屏」，视频直接在电脑上放，电脑上也能暂停、快进、调音量 |
| **传文件** | 手机相机扫一下二维码，照片和文件就能两边互传，只在你自己的无线网里走 |

## 怎么用

手机和电脑连**同一个无线网**，打开小小互联，然后：

- **屏幕镜像**：手机右上角下滑打开控制中心 → 屏幕镜像 → 选「小小互联」
- **APP 投屏**：在视频 APP 里点「投屏」→ 选「小小互联」
- **传文件**：用手机相机扫窗口里的二维码

点窗口的 ✕ 只是藏到右下角，投屏不会断；右键右下角的图标选「退出」才是真的关掉。

<details>
<summary>投屏窗口的快捷操作</summary>

| 操作 | 作用 |
|---|---|
| 按住画面拖 | 移动窗口 |
| 拉边缘 | 调大小 |
| 双击 / <kbd>F</kbd> | 全屏，<kbd>Esc</kbd> 退出 |
| <kbd>M</kbd> | 缩小到任务栏 |
| <kbd>Ctrl</kbd> + <kbd>W</kbd> | 关闭 |

</details>

## 安装

1. 到 [Releases](https://github.com/lvdoushacc/xiaoxiao-link/releases/latest) 下载安装包，双击打开，选好装在哪里。
2. Windows 会要一次管理员权限，用来让防火墙放行；电脑上没有 Bonjour（手机靠它找到电脑）时，也会一起装上。
3. 安装包没有数字签名，Windows 可能提示「未知发布者」。

**手机找不到电脑？** 先看是不是同一个无线网；软件里如果提示「这个网络会拦住手机」，点「信任」就好。

## 从源码运行

需要 Python 3.11。

```powershell
git clone https://github.com/lvdoushacc/xiaoxiao-link
cd xiaoxiao-link
python -m pip install -r requirements.txt
```

投屏组件不在仓库里：下载 [uxplay-windows 2.0.0.1736](https://github.com/leapbtw/uxplay-windows/releases/tag/2.0.0.1736) 的 `uxplay-windows.zip`，解压到 `uxplay` 文件夹（让 `uxplay-windows.exe` 直接在里面），再做一次汉化：

```powershell
python patch_uxplay.py
python main.py
```

打包：运行 `.\build.ps1`，会生成 `dist` 里的程序；装了 [Inno Setup](https://jrsoftware.org/isinfo.php) 还会做出安装包。

<details>
<summary>每个文件是做什么的</summary>

| 文件 | 作用 |
|---|---|
| `main.py` | 主程序：窗口、右下角图标、界面服务 |
| `mirror.py` | 启动投屏组件，设清晰度和帧率 |
| `phoneframe.py` | 把投屏窗口做成 iPhone 屏幕的样子，处理拖动、缩放、按钮 |
| `winfront.py` | 投屏窗口一出现就拉到最前面 |
| `dlna.py` | APP 投屏（DLNA） |
| `server.py` | 传文件，识别无线网 |
| `web/` | 界面：`app.html` 软件、`index.html` 手机网页、`player.html` 播放器 |
| `patch_uxplay.py` | 给投屏组件做汉化版、换图标、修断音 |
| `make_icon.py` | 生成图标 `icon.ico` |
| `build.ps1`、`version_info.txt`、`installer/` | 打包成 exe 和安装包 |

</details>

## 用到的开源项目

- [uxplay-windows](https://github.com/leapbtw/uxplay-windows) 和 [UxPlay](https://github.com/FDH2/UxPlay)（GPL-3.0）：接收屏幕镜像。安装包里带了原版，和一份把界面文字换成中文、图标换成小小互联、修了断音的版本，改法全在 [`patch_uxplay.py`](patch_uxplay.py)
- [mDNSResponder](https://github.com/apple-oss-distributions/mDNSResponder)（Apache-2.0）、[GStreamer](https://gstreamer.freedesktop.org/)（LGPL）：随投屏组件一起提供
- [hls.js](https://github.com/video-dev/hls.js)（Apache-2.0）：播放器

AirPlay、iPhone 是 Apple Inc. 的商标，本项目和 Apple 没有关系。
