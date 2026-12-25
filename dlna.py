"""DLNA 接收端：让电脑在手机 APP 的「投屏 / TV」列表里出现，像一台智能电视。

APP 投屏的流程：
1. APP 在局域网里喊一声“有电视吗？”（SSDP 广播）→ 我们回答“我是「小小互联」，说明书在这”。
2. APP 读说明书（设备描述 XML），然后发指令（SOAP）：设置视频地址、播放、暂停、拖进度、查进度……
3. 我们把这些指令变成“播放器应该处于什么状态”，播放器网页每隔一会儿来取状态并照做，
   再把当前进度报回来，APP 查进度时就告诉它。
"""
import asyncio
import re
import socket
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from email.utils import formatdate
from html import escape
from urllib.parse import urlparse

import aiohttp
from aiohttp import web

SSDP_GROUP = ("239.255.255.250", 1900)
DEVICE = "urn:schemas-upnp-org:device:MediaRenderer:1"
SVC = {
    "AVTransport": "urn:schemas-upnp-org:service:AVTransport:1",
    "RenderingControl": "urn:schemas-upnp-org:service:RenderingControl:1",
    "ConnectionManager": "urn:schemas-upnp-org:service:ConnectionManager:1",
}
SERVER_HDR = "Windows/10 UPnP/1.0 XiaoXiaoHuLian/1.0"
SINK_PROTOCOLS = ",".join(f"http-get:*:{m}:*" for m in (
    "video/mp4", "video/x-flv", "video/mpeg", "video/quicktime", "video/x-matroska", "video/webm",
    "application/vnd.apple.mpegurl", "application/x-mpegurl", "audio/mpeg", "audio/mp4", "audio/aac",
    "image/jpeg", "image/png", "*"))


def hms(sec: float) -> str:
    sec = max(0, int(sec or 0))
    return f"{sec // 3600}:{sec // 60 % 60:02d}:{sec % 60:02d}"


def parse_hms(s: str) -> float:
    parts = [float(p) for p in re.findall(r"[\d.]+", s or "")]
    v = 0.0
    for p in parts[-3:]:
        v = v * 60 + p
    return v


# ---------------- 服务说明书（SCPD） ----------------
# 动作: [(参数名, in/out, 相关状态变量)]
ACTIONS = {
    "AVTransport": {
        "SetAVTransportURI": [("InstanceID", "in", "A_ARG_TYPE_InstanceID"), ("CurrentURI", "in", "AVTransportURI"),
                              ("CurrentURIMetaData", "in", "AVTransportURIMetaData")],
        "SetNextAVTransportURI": [("InstanceID", "in", "A_ARG_TYPE_InstanceID"), ("NextURI", "in", "NextAVTransportURI"),
                                  ("NextURIMetaData", "in", "NextAVTransportURIMetaData")],
        "GetMediaInfo": [("InstanceID", "in", "A_ARG_TYPE_InstanceID"), ("NrTracks", "out", "NumberOfTracks"),
                         ("MediaDuration", "out", "CurrentMediaDuration"), ("CurrentURI", "out", "AVTransportURI"),
                         ("CurrentURIMetaData", "out", "AVTransportURIMetaData"), ("NextURI", "out", "NextAVTransportURI"),
                         ("NextURIMetaData", "out", "NextAVTransportURIMetaData"), ("PlayMedium", "out", "PlaybackStorageMedium"),
                         ("RecordMedium", "out", "RecordStorageMedium"), ("WriteStatus", "out", "RecordMediumWriteStatus")],
        "GetTransportInfo": [("InstanceID", "in", "A_ARG_TYPE_InstanceID"), ("CurrentTransportState", "out", "TransportState"),
                             ("CurrentTransportStatus", "out", "TransportStatus"), ("CurrentSpeed", "out", "TransportPlaySpeed")],
        "GetPositionInfo": [("InstanceID", "in", "A_ARG_TYPE_InstanceID"), ("Track", "out", "CurrentTrack"),
                            ("TrackDuration", "out", "CurrentTrackDuration"), ("TrackMetaData", "out", "CurrentTrackMetaData"),
                            ("TrackURI", "out", "CurrentTrackURI"), ("RelTime", "out", "RelativeTimePosition"),
                            ("AbsTime", "out", "AbsoluteTimePosition"), ("RelCount", "out", "RelativeCounterPosition"),
                            ("AbsCount", "out", "AbsoluteCounterPosition")],
        "GetDeviceCapabilities": [("InstanceID", "in", "A_ARG_TYPE_InstanceID"), ("PlayMedia", "out", "PossiblePlaybackStorageMedia"),
                                  ("RecMedia", "out", "PossibleRecordStorageMedia"), ("RecQualityModes", "out", "PossibleRecordQualityModes")],
        "GetTransportSettings": [("InstanceID", "in", "A_ARG_TYPE_InstanceID"), ("PlayMode", "out", "CurrentPlayMode"),
                                 ("RecQualityMode", "out", "CurrentRecordQualityMode")],
        "Stop": [("InstanceID", "in", "A_ARG_TYPE_InstanceID")],
        "Play": [("InstanceID", "in", "A_ARG_TYPE_InstanceID"), ("Speed", "in", "TransportPlaySpeed")],
        "Pause": [("InstanceID", "in", "A_ARG_TYPE_InstanceID")],
        "Seek": [("InstanceID", "in", "A_ARG_TYPE_InstanceID"), ("Unit", "in", "A_ARG_TYPE_SeekMode"),
                 ("Target", "in", "A_ARG_TYPE_SeekTarget")],
        "Next": [("InstanceID", "in", "A_ARG_TYPE_InstanceID")],
        "Previous": [("InstanceID", "in", "A_ARG_TYPE_InstanceID")],
        "SetPlayMode": [("InstanceID", "in", "A_ARG_TYPE_InstanceID"), ("NewPlayMode", "in", "CurrentPlayMode")],
        "GetCurrentTransportActions": [("InstanceID", "in", "A_ARG_TYPE_InstanceID"), ("Actions", "out", "CurrentTransportActions")],
    },
    "RenderingControl": {
        "ListPresets": [("InstanceID", "in", "A_ARG_TYPE_InstanceID"), ("CurrentPresetNameList", "out", "PresetNameList")],
        "SelectPreset": [("InstanceID", "in", "A_ARG_TYPE_InstanceID"), ("PresetName", "in", "A_ARG_TYPE_PresetName")],
        "GetMute": [("InstanceID", "in", "A_ARG_TYPE_InstanceID"), ("Channel", "in", "A_ARG_TYPE_Channel"), ("CurrentMute", "out", "Mute")],
        "SetMute": [("InstanceID", "in", "A_ARG_TYPE_InstanceID"), ("Channel", "in", "A_ARG_TYPE_Channel"), ("DesiredMute", "in", "Mute")],
        "GetVolume": [("InstanceID", "in", "A_ARG_TYPE_InstanceID"), ("Channel", "in", "A_ARG_TYPE_Channel"), ("CurrentVolume", "out", "Volume")],
        "SetVolume": [("InstanceID", "in", "A_ARG_TYPE_InstanceID"), ("Channel", "in", "A_ARG_TYPE_Channel"), ("DesiredVolume", "in", "Volume")],
    },
    "ConnectionManager": {
        "GetProtocolInfo": [("Source", "out", "SourceProtocolInfo"), ("Sink", "out", "SinkProtocolInfo")],
        "GetCurrentConnectionIDs": [("ConnectionIDs", "out", "CurrentConnectionIDs")],
        "GetCurrentConnectionInfo": [("ConnectionID", "in", "A_ARG_TYPE_ConnectionID"), ("RcsID", "out", "A_ARG_TYPE_RcsID"),
                                     ("AVTransportID", "out", "A_ARG_TYPE_AVTransportID"), ("ProtocolInfo", "out", "A_ARG_TYPE_ProtocolInfo"),
                                     ("PeerConnectionManager", "out", "A_ARG_TYPE_ConnectionManager"),
                                     ("PeerConnectionID", "out", "A_ARG_TYPE_ConnectionID"), ("Direction", "out", "A_ARG_TYPE_Direction"),
                                     ("Status", "out", "A_ARG_TYPE_ConnectionStatus")],
    },
}
INT_VARS = {"A_ARG_TYPE_InstanceID": "ui4", "NumberOfTracks": "ui4", "CurrentTrack": "ui4", "RelativeCounterPosition": "i4",
            "AbsoluteCounterPosition": "i4", "Volume": "ui2", "Mute": "boolean", "A_ARG_TYPE_ConnectionID": "i4",
            "A_ARG_TYPE_RcsID": "i4", "A_ARG_TYPE_AVTransportID": "i4"}
EVENTED = {"LastChange"}


def scpd(service: str) -> str:
    acts, vars_ = [], set()
    for name, args in ACTIONS[service].items():
        a = "".join(f"<argument><name>{n}</name><direction>{d}</direction><relatedStateVariable>{v}</relatedStateVariable></argument>"
                    for n, d, v in args)
        vars_.update(v for _, _, v in args)
        acts.append(f"<action><name>{name}</name><argumentList>{a}</argumentList></action>")
    if service in ("AVTransport", "RenderingControl"):
        vars_.add("LastChange")
    sv = "".join(f'<stateVariable sendEvents="{"yes" if v in EVENTED else "no"}"><name>{v}</name>'
                 f'<dataType>{INT_VARS.get(v, "string")}</dataType></stateVariable>' for v in sorted(vars_))
    return ('<?xml version="1.0" encoding="utf-8"?><scpd xmlns="urn:schemas-upnp-org:service-1-0">'
            '<specVersion><major>1</major><minor>0</minor></specVersion>'
            f'<actionList>{"".join(acts)}</actionList><serviceStateTable>{sv}</serviceStateTable></scpd>')


class Renderer:
    """一台“假电视”。播放器网页通过 player_state()/report() 和它同步。"""

    def __init__(self, name: str, udn: str, ip: str, port: int = 8767, on_log=None, on_play=None):
        self.name, self.udn, self.ip, self.port = name, udn, ip, port
        self.on_log = on_log or (lambda s: None)
        self.on_play = on_play or (lambda: None)
        # 播放状态
        self.uri, self.meta, self.title = "", "", ""
        self.uri_seq = 0               # 每换一个视频 +1，播放器据此重新加载
        self.want = "STOPPED"          # APP 希望的状态：PLAYING / PAUSED_PLAYBACK / STOPPED
        self.seek_to, self.seek_seq = 0.0, 0
        self.volume, self.mute = 80, False
        self.position, self.duration = 0.0, 0.0
        self.actual = "NO_MEDIA_PRESENT"  # 播放器实际状态
        self._subs: dict[str, dict] = {}  # SID -> {callback, service, seq}
        self._loop = None
        self._stop = threading.Event()

    # ---------- 播放器同步 ----------
    @property
    def state(self) -> str:
        if not self.uri:
            return "NO_MEDIA_PRESENT"
        if self.want == "PLAYING" and self.actual == "TRANSITIONING":
            return "TRANSITIONING"  # 视频还在加载
        return self.want

    def player_state(self) -> dict:
        return {"uri": self.uri, "uri_seq": self.uri_seq, "title": self.title, "want": self.want,
                "seek_to": self.seek_to, "seek_seq": self.seek_seq, "volume": self.volume, "mute": self.mute}

    def report(self, position: float, duration: float, actual: str):
        before = self.state
        self.position, self.duration = position or 0.0, duration or 0.0
        self.actual = actual
        if actual == "ENDED" and self.want == "PLAYING":
            self.want = "STOPPED"
            self.on_log("APP 投屏：播放完了")
        if self.state != before:
            self._notify_avt()

    def control(self, want=None, volume=None, mute=None):
        """在电脑的播放器上按了按钮：改成新状态，再告诉手机。"""
        if self.uri and want in ("PLAYING", "PAUSED_PLAYBACK") and want != self.want:
            self.want = want
            self._notify_avt()
        if volume is not None:
            self.volume = max(0, min(100, int(volume)))
        if mute is not None:
            self.mute = bool(mute)

    # ---------- SOAP 动作 ----------
    def handle(self, service: str, action: str, args: dict) -> dict:
        if service == "AVTransport":
            if action == "SetAVTransportURI":
                self.uri = (args.get("CurrentURI") or "").strip()
                self.meta = args.get("CurrentURIMetaData") or ""
                m = re.search(r"<dc:title>(.*?)</dc:title>", self.meta, re.S)
                self.title = (m.group(1).strip() if m else "") or urlparse(self.uri).path.rsplit("/", 1)[-1] or "视频"
                self.uri_seq += 1
                self.position = self.duration = 0.0
                self.actual = "TRANSITIONING"
                self.want = "PLAYING"  # 大多数 APP 设置地址后紧接着会发 Play；先准备好
                self.on_log(f"APP 投屏：收到视频「{self.title}」")
                self.on_play()
                self._notify_avt()
                return {}
            if action == "Play":
                self.want = "PLAYING"
                self.on_play()
                self._notify_avt()
                return {}
            if action == "Pause":
                self.want = "PAUSED_PLAYBACK"
                self._notify_avt()
                return {}
            if action == "Stop":
                self.want = "STOPPED"
                self.on_log("APP 投屏：已停止")
                self._notify_avt()
                return {}
            if action == "Seek":
                if (args.get("Unit") or "REL_TIME") in ("REL_TIME", "ABS_TIME"):
                    self.seek_to = parse_hms(args.get("Target", "0"))
                    self.seek_seq += 1
                    self.position = self.seek_to
                return {}
            if action == "GetTransportInfo":
                return {"CurrentTransportState": self.state, "CurrentTransportStatus": "OK", "CurrentSpeed": "1"}
            if action == "GetPositionInfo":
                return {"Track": "1" if self.uri else "0", "TrackDuration": hms(self.duration),
                        "TrackMetaData": self.meta, "TrackURI": self.uri, "RelTime": hms(self.position),
                        "AbsTime": hms(self.position), "RelCount": "2147483647", "AbsCount": "2147483647"}
            if action == "GetMediaInfo":
                return {"NrTracks": "1" if self.uri else "0", "MediaDuration": hms(self.duration), "CurrentURI": self.uri,
                        "CurrentURIMetaData": self.meta, "NextURI": "", "NextURIMetaData": "", "PlayMedium": "NETWORK",
                        "RecordMedium": "NOT_IMPLEMENTED", "WriteStatus": "NOT_IMPLEMENTED"}
            if action == "GetTransportSettings":
                return {"PlayMode": "NORMAL", "RecQualityMode": "NOT_IMPLEMENTED"}
            if action == "GetDeviceCapabilities":
                return {"PlayMedia": "NETWORK", "RecMedia": "NOT_IMPLEMENTED", "RecQualityModes": "NOT_IMPLEMENTED"}
            if action == "GetCurrentTransportActions":
                return {"Actions": "Play,Pause,Stop,Seek" if self.uri else ""}
            return {}  # Next / Previous / SetPlayMode / SetNextAVTransportURI：不支持，客气地应一声
        if service == "RenderingControl":
            if action == "GetVolume":
                return {"CurrentVolume": str(self.volume)}
            if action == "SetVolume":
                self.volume = max(0, min(100, int(float(args.get("DesiredVolume") or self.volume))))
                return {}
            if action == "GetMute":
                return {"CurrentMute": "1" if self.mute else "0"}
            if action == "SetMute":
                self.mute = (args.get("DesiredMute") or "0").lower() in ("1", "true", "yes")
                return {}
            if action == "ListPresets":
                return {"CurrentPresetNameList": "FactoryDefaults"}
            return {}
        if service == "ConnectionManager":
            if action == "GetProtocolInfo":
                return {"Source": "", "Sink": SINK_PROTOCOLS}
            if action == "GetCurrentConnectionIDs":
                return {"ConnectionIDs": "0"}
            if action == "GetCurrentConnectionInfo":
                return {"RcsID": "0", "AVTransportID": "0", "ProtocolInfo": "", "PeerConnectionManager": "",
                        "PeerConnectionID": "-1", "Direction": "Input", "Status": "OK"}
        return {}

    # ---------- 事件通知（GENA） ----------
    def _last_change(self, service: str) -> str:
        if service == "AVTransport":
            inner = (f'<InstanceID val="0"><TransportState val="{self.state}"/>'
                     f'<CurrentTrackURI val="{escape(self.uri)}"/>'
                     f'<CurrentTrackDuration val="{hms(self.duration)}"/></InstanceID>')
            ev = f'<Event xmlns="urn:schemas-upnp-org:metadata-1-0/AVT/">{inner}</Event>'
        else:
            inner = (f'<InstanceID val="0"><Volume channel="Master" val="{self.volume}"/>'
                     f'<Mute channel="Master" val="{1 if self.mute else 0}"/></InstanceID>')
            ev = f'<Event xmlns="urn:schemas-upnp-org:metadata-1-0/RCS/">{inner}</Event>'
        return ('<?xml version="1.0"?><e:propertyset xmlns:e="urn:schemas-upnp-org:event-1-0">'
                f'<e:property><LastChange>{escape(ev)}</LastChange></e:property></e:propertyset>')

    def _notify_avt(self):
        for sid, sub in list(self._subs.items()):
            if sub["service"] == "AVTransport":
                self._send_event(sid)

    def _send_event(self, sid: str):
        sub = self._subs.get(sid)
        if not sub or not self._loop:
            return
        body = self._last_change(sub["service"])
        seq = sub["seq"]
        sub["seq"] += 1

        async def go():
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as s:
                    await s.request("NOTIFY", sub["callback"], data=body.encode(), headers={
                        "CONTENT-TYPE": 'text/xml; charset="utf-8"', "NT": "upnp:event",
                        "NTS": "upnp:propchange", "SID": sid, "SEQ": str(seq)})
            except Exception:  # noqa: BLE001  APP 不在了就算了
                self._subs.pop(sid, None)

        asyncio.run_coroutine_threadsafe(go(), self._loop)

    # ---------- HTTP（说明书 + 指令 + 订阅） ----------
    def description(self) -> str:
        svcs = "".join(
            f"<service><serviceType>{t}</serviceType><serviceId>urn:upnp-org:serviceId:{n}</serviceId>"
            f"<SCPDURL>/dlna/{n}.xml</SCPDURL><controlURL>/dlna/{n}/control</controlURL>"
            f"<eventSubURL>/dlna/{n}/event</eventSubURL></service>" for n, t in SVC.items())
        return ('<?xml version="1.0" encoding="utf-8"?>'
                '<root xmlns="urn:schemas-upnp-org:device-1-0" xmlns:dlna="urn:schemas-dlna-org:device-1-0">'
                '<specVersion><major>1</major><minor>0</minor></specVersion><device>'
                f'<deviceType>{DEVICE}</deviceType><friendlyName>{escape(self.name)}</friendlyName>'
                '<manufacturer>小小互联</manufacturer><manufacturerURL>http://localhost/</manufacturerURL>'
                '<modelDescription>小小互联 电脑投屏接收端</modelDescription><modelName>小小互联</modelName>'
                '<modelNumber>1</modelNumber><serialNumber>1</serialNumber>'
                f'<UDN>uuid:{self.udn}</UDN><dlna:X_DLNADOC>DMR-1.50</dlna:X_DLNADOC>'
                f'<serviceList>{svcs}</serviceList></device></root>')

    def http_app(self) -> web.Application:
        app = web.Application()

        seen_ips: set[str] = set()

        async def desc(r):
            ip = r.remote or ""
            if ip not in seen_ips:  # 每台设备记一次，方便知道手机到底有没有找到电脑
                seen_ips.add(ip)
                self.on_log(f"APP 投屏：{ip} 找到了「{self.name}」")
            return web.Response(text=self.description(), content_type="text/xml", charset="utf-8")

        async def scpd_xml(r):
            name = r.match_info["svc"]
            if name not in SVC:
                raise web.HTTPNotFound()
            return web.Response(text=scpd(name), content_type="text/xml", charset="utf-8")

        async def control(r):
            name = r.match_info["svc"]
            if name not in SVC:
                raise web.HTTPNotFound()
            body = await r.read()
            action = (r.headers.get("SOAPACTION", "").strip('"').split("#")[-1]) or ""
            args = {}
            try:
                root = ET.fromstring(body)
                call = next(iter(root.find("{http://schemas.xmlsoap.org/soap/envelope/}Body")))
                action = action or call.tag.split("}")[-1]
                args = {c.tag.split("}")[-1]: (c.text or "") for c in call}
            except Exception:  # noqa: BLE001
                pass
            if not action.startswith("Get"):  # 查询类指令很频繁，不记
                self.on_log(f"APP 投屏：收到指令 {action}")
            try:
                out = self.handle(name, action, args)
            except Exception as e:  # noqa: BLE001
                self.on_log(f"APP 投屏指令 {action} 出错：{e}")
                out = {}
            vals = "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in out.items())
            xml = ('<?xml version="1.0" encoding="utf-8"?>'
                   '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
                   's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
                   f'<u:{action}Response xmlns:u="{SVC[name]}">{vals}</u:{action}Response></s:Body></s:Envelope>')
            return web.Response(text=xml, content_type="text/xml", charset="utf-8", headers={"EXT": ""})

        async def event(r):
            name = r.match_info["svc"]
            if r.method == "UNSUBSCRIBE":
                self._subs.pop(r.headers.get("SID", ""), None)
                return web.Response()
            sid = r.headers.get("SID")
            if sid and sid in self._subs:  # 续订
                return web.Response(headers={"SID": sid, "TIMEOUT": "Second-1800"})
            cb = re.findall(r"<([^>]+)>", r.headers.get("CALLBACK", ""))
            if not cb:
                raise web.HTTPPreconditionFailed()
            sid = f"uuid:{uuid.uuid4()}"
            self._subs[sid] = {"callback": cb[0], "service": name, "seq": 0}
            asyncio.get_running_loop().call_later(0.2, self._send_event, sid)  # 订阅后先发一次当前状态
            return web.Response(headers={"SID": sid, "TIMEOUT": "Second-1800", "SERVER": SERVER_HDR})

        app.router.add_get("/dlna/desc.xml", desc)
        app.router.add_get("/dlna/{svc}.xml", scpd_xml)
        app.router.add_post("/dlna/{svc}/control", control)
        app.router.add_route("SUBSCRIBE", "/dlna/{svc}/event", event)
        app.router.add_route("UNSUBSCRIBE", "/dlna/{svc}/event", event)
        return app

    # ---------- SSDP（被发现） ----------
    def _targets(self):
        """(NT/ST, USN) 列表：根设备、自己、设备类型、三个服务。"""
        u = f"uuid:{self.udn}"
        items = [("upnp:rootdevice", f"{u}::upnp:rootdevice"), (u, u), (DEVICE, f"{u}::{DEVICE}")]
        items += [(t, f"{u}::{t}") for t in SVC.values()]
        return items

    @property
    def location(self) -> str:
        return f"http://{self.ip}:{self.port}/dlna/desc.xml"

    def _notify(self, sock, alive=True):
        for nt, usn in self._targets():
            msg = ("NOTIFY * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\n"
                   + ("CACHE-CONTROL: max-age=1800\r\n" f"LOCATION: {self.location}\r\nSERVER: {SERVER_HDR}\r\n"
                      "NTS: ssdp:alive\r\n" if alive else "NTS: ssdp:byebye\r\n")
                   + f"NT: {nt}\r\nUSN: {usn}\r\n\r\n")
            try:
                sock.sendto(msg.encode(), SSDP_GROUP)
            except OSError:
                pass

    def _ssdp_loop(self):
        recv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        recv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        recv.bind(("", 1900))
        joined = None
        send = None
        recv.settimeout(1.0)
        last_alive = 0.0
        while not self._stop.is_set():
            if joined != self.ip:  # 第一次或者换了网卡：在这块网卡上加入广播组
                try:
                    if joined:
                        try:
                            recv.setsockopt(socket.IPPROTO_IP, socket.IP_DROP_MEMBERSHIP,
                                            socket.inet_aton(SSDP_GROUP[0]) + socket.inet_aton(joined))
                        except OSError:  # 换了无线网，旧地址已经没了，不用退
                            pass
                        joined = None
                    recv.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                                    socket.inet_aton(SSDP_GROUP[0]) + socket.inet_aton(self.ip))
                    if send:
                        send.close()
                    send = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
                    send.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 4)
                    send.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(self.ip))
                    send.bind((self.ip, 0))
                    joined = self.ip
                    last_alive = 0
                except OSError as e:
                    self.on_log(f"APP 投屏：网卡 {self.ip} 加入广播失败：{e}")
                    time.sleep(3)
                    continue
            if time.time() - last_alive > 30:  # 定期喊一声“我在”
                self._notify(send)
                last_alive = time.time()
            try:
                data, addr = recv.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                continue
            text = data.decode("utf-8", "replace")
            if not text.startswith("M-SEARCH"):
                continue
            st = (re.search(r"(?im)^ST:\s*(.+?)\s*$", text) or [None, ""])[1]
            mx = (re.search(r"(?im)^MX:\s*(\d+)", text) or [None, "1"])[1]
            matches = [(t, u) for t, u in self._targets() if st in ("ssdp:all", t)]
            if not matches:
                continue
            time.sleep(min(int(mx or 1), 2) * 0.05)
            for t, usn in matches:
                resp = ("HTTP/1.1 200 OK\r\nCACHE-CONTROL: max-age=1800\r\n"
                        f"DATE: {formatdate(usegmt=True)}\r\nEXT:\r\nLOCATION: {self.location}\r\n"
                        f"SERVER: {SERVER_HDR}\r\nST: {t}\r\nUSN: {usn}\r\nContent-Length: 0\r\n\r\n")
                try:
                    send.sendto(resp.encode(), addr)
                except OSError:
                    pass
        if send:
            self._notify(send, alive=False)
            send.close()
        recv.close()

    # ---------- 启停 ----------
    def start(self):
        ready = threading.Event()
        err = []

        def run():
            loop = self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                runner = web.AppRunner(self.http_app(), access_log=None)
                loop.run_until_complete(runner.setup())
                for port in range(self.port, self.port + 20):
                    try:
                        loop.run_until_complete(web.TCPSite(runner, "0.0.0.0", port).start())
                        self.port = port
                        break
                    except OSError:
                        continue
            except Exception as e:  # noqa: BLE001
                err.append(e)
                ready.set()
                return
            ready.set()
            loop.run_forever()

        threading.Thread(target=run, daemon=True).start()
        ready.wait(10)
        if err:
            raise err[0]
        threading.Thread(target=self._ssdp_loop, daemon=True).start()

    def stop(self):
        self._stop.set()
