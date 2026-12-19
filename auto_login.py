#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""西电校园网（深澜 srun）自动认证。

每月 1 号凌晨断网后自动重新登录：
  python auto_login.py --once
常驻检测掉线并重连：
  python auto_login.py --watch
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import ipaddress
import json
import logging
import math
import os
import re
import socket
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Iterator

# 西电门户默认参数（来自 https://w.xidian.edu.cn/srun_portal_success?ac_id=8&theme=pro）
DEFAULT_DOMAIN = "w.xidian.edu.cn"
DEFAULT_AC_ID = "8"
DEFAULT_N = "200"
DEFAULT_TYPE = "1"
DEFAULT_ENC = "srun_bx1"
DEFAULT_INFO_PREFIX = "SRBX1"
DEFAULT_HTTPS = True

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/122.0.0.0 Safari/537.36"
)

_LOG = logging.getLogger("xidian-srun")


# ---------------------------------------------------------------------------
# srun 加密（与门户 JS / BitSrunLoginGo 一致）
# ---------------------------------------------------------------------------

def _ordat(msg: str, idx: int) -> int:
    return ord(msg[idx]) if len(msg) > idx else 0


def _sencode(msg: str, key: bool) -> list[int]:
    l = len(msg)
    pwd = [
        _ordat(msg, i)
        | _ordat(msg, i + 1) << 8
        | _ordat(msg, i + 2) << 16
        | _ordat(msg, i + 3) << 24
        for i in range(0, l, 4)
    ]
    if key:
        pwd.append(l)
    return pwd


def _lencode(msg: list[int], key: bool) -> str:
    l = len(msg)
    ll = (l - 1) << 2
    if key:
        m = msg[l - 1]
        if m < ll - 3 or m > ll:
            return ""
        ll = m
    out: list[str] = []
    for word in msg:
        out.append(
            chr(word & 0xFF)
            + chr((word >> 8) & 0xFF)
            + chr((word >> 16) & 0xFF)
            + chr((word >> 24) & 0xFF)
        )
    s = "".join(out)
    return s[0:ll] if key else s


def _u32(x: int) -> int:
    return x & 0xFFFFFFFF


def xencode(msg: str, key: str) -> str:
    """与门户 xencode.js / BitSrunLoginGo 一致的 32 位 TEA 变体。"""
    if msg == "":
        return ""
    pwd = [_u32(w) for w in _sencode(msg, True)]
    pwdk = [_u32(w) for w in _sencode(key, False)]
    if len(pwdk) < 4:
        pwdk = pwdk + [0] * (4 - len(pwdk))
    n = len(pwd) - 1
    z = pwd[n]
    y = pwd[0]
    c = 0x86014019 | 0x183639A0  # 0x9E3779B9
    q = math.floor(6 + 52 / (n + 1))
    d = 0
    while q > 0:
        d = _u32(d + c) & (0x8CE0D9BF | 0x731F2640)
        e = (d >> 2) & 3
        p = 0
        while p < n:
            y = pwd[p + 1]
            m = _u32(z >> 5) ^ _u32(y << 2)
            m = _u32(m + _u32(_u32(y >> 3) ^ _u32(z << 4) ^ _u32(d ^ y)))
            m = _u32(m + _u32(pwdk[(p & 3) ^ e] ^ z))
            pwd[p] = _u32(pwd[p] + m) & (0xEFB8D130 | 0x10472ECF)
            z = pwd[p]
            p += 1
        y = pwd[0]
        m = _u32(z >> 5) ^ _u32(y << 2)
        m = _u32(m + _u32(_u32(y >> 3) ^ _u32(z << 4) ^ _u32(d ^ y)))
        m = _u32(m + _u32(pwdk[(p & 3) ^ e] ^ z))
        pwd[n] = _u32(pwd[n] + m) & (0xBB390742 | 0x44C6F8BD)
        z = pwd[n]
        q -= 1
    return _lencode(pwd, False)


_PADCHAR = "="
_ALPHA = "LVoJPiCN2R8G90yg+hmFHuacZ1OWMnrsSTXkYpUq/3dlbfKwv6xztjI7DeBE45QA"


def srun_base64(s: str) -> str:
    if len(s) == 0:
        return s
    x: list[str] = []
    imax = len(s) - len(s) % 3
    for i in range(0, imax, 3):
        b10 = (ord(s[i]) << 16) | (ord(s[i + 1]) << 8) | ord(s[i + 2])
        x.append(_ALPHA[b10 >> 18])
        x.append(_ALPHA[(b10 >> 12) & 63])
        x.append(_ALPHA[(b10 >> 6) & 63])
        x.append(_ALPHA[b10 & 63])
    if len(s) - imax == 1:
        b10 = ord(s[imax]) << 16
        x.append(_ALPHA[b10 >> 18] + _ALPHA[(b10 >> 12) & 63] + _PADCHAR + _PADCHAR)
    elif len(s) - imax == 2:
        b10 = (ord(s[imax]) << 16) | (ord(s[imax + 1]) << 8)
        x.append(
            _ALPHA[b10 >> 18]
            + _ALPHA[(b10 >> 12) & 63]
            + _ALPHA[(b10 >> 6) & 63]
            + _PADCHAR
        )
    return "".join(x)


def srun_md5(password: str, token: str) -> str:
    return hmac.new(token.encode(), password.encode(), hashlib.md5).hexdigest()


def srun_sha1(value: str) -> str:
    return hashlib.sha1(value.encode()).hexdigest()


# ---------------------------------------------------------------------------
# HTTP / JSONP
# ---------------------------------------------------------------------------

def _parse_jsonp(text: str) -> dict[str, Any]:
    text = text.strip()
    # not_online_error 等纯文本响应：视为未在线
    if text and not text.startswith("{") and not text.startswith("jQuery") and "(" not in text[:20]:
        return {"error": text, "client_ip": ""}
    m = re.match(r"^[^(]*\((.*)\)\s*;?\s*$", text, re.DOTALL)
    if m:
        text = m.group(1).strip()
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError(f"unexpected JSONP payload: {text[:200]}")
    return data


def _config_bool(value: Any, name: str) -> bool:
    if isinstance(value, bool):
        return value
    raise ValueError(f"配置项 {name} 必须是 JSON 布尔值 true/false，不能是字符串。")


class SrunClient:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.domain = cfg.get("domain", DEFAULT_DOMAIN)
        self.ac_id = str(cfg.get("ac_id", DEFAULT_AC_ID))
        self.n = str(cfg.get("n", DEFAULT_N))
        self.vtype = str(cfg.get("type", DEFAULT_TYPE))
        self.enc = cfg.get("enc", DEFAULT_ENC)
        self.info_prefix = cfg.get("info_prefix", DEFAULT_INFO_PREFIX)
        self.https = _config_bool(cfg.get("https", DEFAULT_HTTPS), "https")
        self.os_name = cfg.get("os", "Windows 10")
        self.name = cfg.get("name", "windows")
        self.double_stack = "1" if _config_bool(cfg.get("double_stack", True), "double_stack") else "0"
        self.timeout = float(cfg.get("timeout", 8))
        self.verify_ssl = _config_bool(cfg.get("verify_ssl", True), "verify_ssl")

        username = str(cfg["username"]).strip()
        user_type = str(cfg.get("user_type", "")).strip().lstrip("@")
        if user_type and "@" not in username:
            username = f"{username}@{user_type}"
        self.username = username
        self.password = str(cfg["password"])

        scheme = "https" if self.https else "http"
        self.base = f"{scheme}://{self.domain}"

    def _get(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        params = dict(params)
        params.setdefault(
            "callback",
            f"jQuery{''.join(str((int(time.time() * 1000) + i) % 10) for i in range(21))}_"
            f"{int(time.time() * 1000)}",
        )
        params.setdefault("_", str(int(time.time() * 1000)))
        url = f"{self.base}/{path}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        ctx = None
        if self.base.startswith("https") and not self.verify_ssl:
            import ssl

            ctx = ssl._create_unverified_context()
        try:
            # 校园认证必须直连，避免系统代理改变门户看到的客户端 IP。
            handlers: list[urllib.request.BaseHandler] = [urllib.request.ProxyHandler({})]
            if ctx is not None:
                handlers.append(urllib.request.HTTPSHandler(context=ctx))
            opener = urllib.request.build_opener(*handlers)
            with opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read(1_000_001)
                if len(raw) > 1_000_000:
                    raise RuntimeError(f"请求 {path} 的响应超过 1 MB，已中止。")
                body = raw.decode("utf-8", errors="replace")
        except urllib.error.URLError as exc:
            raise RuntimeError(f"请求 {path} 失败: {exc}") from exc
        redacted = re.sub(
            r'("(?:access_token|challenge|password|username)"\s*:\s*")[^"]*',
            r"\1***",
            body,
            flags=re.IGNORECASE,
        )
        _LOG.debug("GET %s -> %s", path, redacted[:300])
        return _parse_jsonp(body)

    def user_info(self) -> dict[str, Any]:
        return self._get("cgi-bin/rad_user_info", {})

    def get_challenge(self, ip: str) -> str:
        res = self._get(
            "cgi-bin/get_challenge",
            {"username": self.username, "ip": ip},
        )
        token = res.get("challenge")
        if not token:
            raise RuntimeError(f"获取 challenge 失败: {res}")
        return str(token)

    def login(self, ip: str, double_stack: str | None = None) -> dict[str, Any]:
        token = self.get_challenge(ip)
        info_obj = {
            "username": self.username,
            "password": self.password,
            "ip": ip,
            "acid": self.ac_id,
            "enc_ver": self.enc,
        }
        info = json.dumps(info_obj, separators=(",", ":"))
        prefix = f"{{{self.info_prefix}}}" if self.info_prefix else ""
        encrypted_info = prefix + srun_base64(xencode(info, token))
        md5_str = srun_md5(self.password, token)
        encrypted_md5 = "{MD5}" + md5_str
        chkstr = (
            token + self.username
            + token + md5_str
            + token + self.ac_id
            + token + ip
            + token + self.n
            + token + self.vtype
            + token + encrypted_info
        )
        chksum = srun_sha1(chkstr)
        ds = self.double_stack if double_stack is None else str(double_stack)
        return self._get(
            "cgi-bin/srun_portal",
            {
                "action": "login",
                "username": self.username,
                "password": encrypted_md5,
                "ac_id": self.ac_id,
                "ip": ip,
                "info": encrypted_info,
                "chksum": chksum,
                "n": self.n,
                "type": self.vtype,
                "os": self.os_name,
                "name": self.name,
                "double_stack": ds,
            },
        )

    def logout(self) -> dict[str, Any]:
        return self._get(
            "cgi-bin/srun_portal",
            {
                "action": "logout",
                "username": self.username,
                "ac_id": self.ac_id,
                "ip": "",
            },
        )


def local_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("114.114.114.114", 80))
        return s.getsockname()[0]
    except OSError:
        return "0.0.0.0"
    finally:
        s.close()


def extract_ip(info: dict[str, Any]) -> str | None:
    for key in ("client_ip", "online_ip", "ip"):
        val = info.get(key)
        if isinstance(val, str) and val and val != "0.0.0.0":
            return val
    return None


def is_online(info: dict[str, Any]) -> bool:
    err = info.get("error")
    if isinstance(err, str):
        return err == "ok"
    # 部分版本在线时无 error 字段，但有用户名/流量字段。
    return bool(info.get("user_name") or info.get("sum_bytes") is not None)


# ---------------------------------------------------------------------------
# IPv6 连通性检测与地址刷新（Linux）
# 手动等价命令：
#   sudo ip -6 addr flush dev eth0 scope global
#   sudo rdisc6 -1 eth0
# ---------------------------------------------------------------------------

IPV6_PROBES: list[tuple[str, int]] = [
    ("2400:3200::1", 53),  # AliDNS
    ("240c::6666", 53),   # DNSPod
]
IPV6_PROBE_TCP: list[tuple[str, int]] = [
    ("2400:3200::1", 53),
    ("240c::6666", 53),
]
IPV6_WEB_PROBES: list[tuple[str, int]] = [
    ("www.baidu.com", 443),
    ("www.qq.com", 443),
]


def _run_cmd(
    argv: list[str], timeout: float = 15.0, encoding: str | None = None
) -> tuple[int, str]:
    import locale

    # Windows 上 ipconfig/netsh 等输出是系统 ANSI/GBK，不能当 UTF-8 解。
    enc = encoding or "utf-8"
    if encoding is None and sys.platform == "win32":
        enc = locale.getpreferredencoding(False) or "mbcs"
    try:
        p = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding=enc,
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        return 127, f"command not found: {argv[0]}"
    except subprocess.TimeoutExpired:
        return 124, f"timeout: {' '.join(argv)}"
    return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()


def _powershell(script: str, timeout: float = 15.0) -> tuple[int, str]:
    prefix = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
    return _run_cmd(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", prefix + script],
        timeout=timeout,
        encoding="utf-8",
    )


def detect_iface() -> str:
    if sys.platform == "win32":
        # 优先「以太网 / Ethernet」物理网卡，排除 Tailscale/Mihomo 等虚拟适配器
        ps = r"""
$physical = Get-NetAdapter -ErrorAction SilentlyContinue |
  Where-Object {
    $_.Status -eq 'Up' -and
    ($_.Name -like '*以太网*' -or $_.Name -like '*Ethernet*' -or $_.Name -like '*本地连接*') -and
    ($_.Name -notmatch 'Tailscale|Mihomo|Virtual|VPN|TAP|Wintun')
  } | Select-Object -First 1
if ($physical) { Write-Output $physical.Name; exit 0 }
# 回退：活动默认路由所在网卡
$route = Get-NetRoute -AddressFamily IPv6 -DestinationPrefix '::/0' -ErrorAction SilentlyContinue |
  Where-Object { $_.NextHop -ne '::' } |
  Sort-Object @{ Expression = { $_.RouteMetric + $_.InterfaceMetric } } |
  Select-Object -First 1
if (-not $route) {
  $route = Get-NetRoute -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue |
    Sort-Object @{ Expression = { $_.RouteMetric + $_.InterfaceMetric } } |
    Select-Object -First 1
}
if ($route) {
  $adapter = Get-NetAdapter -InterfaceIndex $route.InterfaceIndex -ErrorAction SilentlyContinue
  if ($adapter -and $adapter.Status -eq 'Up') { Write-Output $adapter.Name }
}
"""
        code, out = _powershell(ps)
        return out.splitlines()[-1].strip() if code == 0 and out else ""
    code, out = _run_cmd(["ip", "-6", "route", "show", "default"])
    if code == 0 and out:
        m = re.search(r"\bdev\s+(\S+)", out)
        if m:
            return m.group(1)
    code, out = _run_cmd(["ip", "route", "show", "default"])
    if code == 0 and out:
        m = re.search(r"\bdev\s+(\S+)", out)
        if m:
            return m.group(1)
    return ""


def _win_global_ipv6(iface: str) -> list[str]:
    alias = iface.replace("'", "''")
    ps = (
        f"$a='{alias}'; Get-NetIPAddress -InterfaceAlias $a -AddressFamily IPv6 "
        "-ErrorAction SilentlyContinue | Where-Object { $_.AddressState -eq 'Preferred' } | "
        "Select-Object -ExpandProperty IPAddress | ConvertTo-Json -Compress"
    )
    code, out = _powershell(ps)
    if code != 0 or not out:
        return []
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return []
    values = data if isinstance(data, list) else [data]
    return [str(v).split("%", 1)[0] for v in values if v]


def has_global_ipv6(iface: str | None = None) -> bool:
    ifname = iface or detect_iface()
    if not ifname:
        return False
    if sys.platform == "win32":
        return bool(_campus_ipv6_addr(ifname))
    argv = ["ip", "-6", "addr", "show", "dev", ifname, "scope", "global"]
    code, out = _run_cmd(argv)
    return code == 0 and bool(re.search(r"\binet6\s+[0-9a-fA-F:]+/\d+", out))


def _campus_ipv6_addr(iface: str | None = None) -> str | None:
    """只返回活动校园网接口上的 Preferred 全局 IPv6，不回退到 ULA/VPN。"""
    ifname = iface or detect_iface()
    if not ifname:
        return None
    if sys.platform == "win32":
        addrs = _win_global_ipv6(ifname)
    else:
        code, out = _run_cmd(
            ["ip", "-6", "-o", "addr", "show", "dev", ifname, "scope", "global"]
        )
        addrs = []
        if code == 0:
            for m in re.finditer(r"inet6\s+([0-9a-fA-F:]+)/\d+", out):
                addrs.append(m.group(1).split("%", 1)[0])
    for value in addrs:
        try:
            addr = ipaddress.IPv6Address(value)
        except ipaddress.AddressValueError:
            continue
        if addr.is_global and not addr.is_private and not addr.is_link_local:
            return str(addr)
    return None


def _udp_dns_ok(src: str | None, timeout: float = 2.0) -> bool:
    return _udp_dns_probe(src, timeout)[0]


def _udp_dns_probe(
    src: str | None, timeout: float = 2.0, host: str = "2400:3200::1"
) -> tuple[bool, str]:
    txid = time.time_ns() & 0xFFFF
    q = struct.pack("!HHHHHH", txid, 0x0100, 1, 0, 0, 0) + (
        b"\x07example\x03com\x00\x00\x01\x00\x01"
    )
    try:
        s = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
        s.settimeout(timeout)
        try:
            if src:
                try:
                    s.bind((src, 0))
                except OSError as exc:
                    return False, f"bind({src}) fail: {exc}"
            s.connect((host, 53, 0, 0))
            s.send(q)
            data = s.recv(512)
            local = s.getsockname()[0].lower()
            note = f"udp {host} local={local} n={len(data)}"
            if len(data) < 12:
                return False, note + " short_response"
            rid, flags, qd, an, _, _ = struct.unpack("!HHHHHH", data[:12])
            if rid != txid or not (flags & 0x8000) or qd != 1:
                return False, note + " invalid_dns_header"
            if flags & 0x000F or an < 1:
                return False, note + f" dns_rcode={flags & 0x000F} answers={an}"
            try:
                local_addr = ipaddress.IPv6Address(local.split("%", 1)[0])
            except ipaddress.AddressValueError:
                return False, note + " invalid_source"
            if not local_addr.is_global or local_addr.is_private:
                return False, note + " non_global_source"
            return True, note
        finally:
            s.close()
    except OSError as exc:
        return False, f"udp {host} err: {exc}"


def _ipv6_tcp_probe(
    src: str | None, host: str, port: int, timeout: float, label: str
) -> tuple[bool, str]:
    try:
        targets = [
            item[4][0]
            for item in socket.getaddrinfo(
                host, port, socket.AF_INET6, socket.SOCK_STREAM
            )
        ]
    except OSError as exc:
        return False, f"{label} {host} resolve_err={exc}"
    seen: set[str] = set()
    last = "no_aaaa"
    for target in targets:
        target = target.split("%", 1)[0]
        if target in seen:
            continue
        seen.add(target)
        try:
            s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            s.settimeout(timeout)
            try:
                if src:
                    s.bind((src, 0))
                s.connect((target, port, 0, 0))
                local = s.getsockname()[0].lower()
                local_addr = ipaddress.IPv6Address(local.split("%", 1)[0])
                if not local_addr.is_global or local_addr.is_private:
                    last = f"{label} {host} non_global_source={local}"
                    continue
                return True, f"{label} {host} -> [{target}]:{port} local={local}"
            finally:
                s.close()
        except OSError as exc:
            last = f"{label} {host} -> [{target}] err={exc}"
    return False, last


def ipv6_diagnose(timeout: float = 3.0, iface: str | None = None) -> tuple[bool, str]:
    """优先用真实 HTTPS 目标验证；DNS/53 被校园策略阻断时不再误判整体故障。"""
    src = _campus_ipv6_addr(iface)
    if not src:
        return False, f"no_preferred_global_ipv6 dev={iface or detect_iface() or 'unknown'}"
    notes: list[str] = []
    for host, port in IPV6_WEB_PROBES:
        ok, note = _ipv6_tcp_probe(src, host, port, timeout, "https_tcp")
        notes.append(note)
        if ok:
            return True, " | ".join(notes)
    for host, _ in IPV6_PROBES:
        ok, note = _udp_dns_probe(src, timeout=min(timeout, 2.0), host=host)
        notes.append(note)
        if ok:
            return True, " | ".join(notes)
    # 绑定源地址失败时，允许系统重新选源，但仍要求全局 IPv6。
    for host, _ in IPV6_PROBES:
        ok, note = _udp_dns_probe(None, timeout=min(timeout, 2.0), host=host)
        notes.append("unbound " + note)
        if ok:
            return True, " | ".join(notes)
    for host, port in IPV6_PROBE_TCP:
        for bind_src in ((src, None) if src else (None,)):
            try:
                s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
                s.settimeout(timeout)
                try:
                    if bind_src:
                        s.bind((bind_src, 0))
                    s.connect((host, port, 0, 0))
                    local = s.getsockname()[0].lower()
                    local_addr = ipaddress.IPv6Address(local.split("%", 1)[0])
                    if not local_addr.is_global or local_addr.is_private:
                        continue
                    notes.append(f"tcp {host} local={local} ok")
                    return True, " | ".join(notes)
                finally:
                    s.close()
            except OSError as exc:
                notes.append(f"tcp {host} bind={bool(bind_src)} err={exc}")
    return False, " | ".join(notes)


def ipv6_ok(timeout: float = 3.0, iface: str | None = None) -> bool:
    return ipv6_diagnose(timeout=timeout, iface=iface)[0]


def probe_report(timeout: float = 3.0, iface: str | None = None) -> str:
    """--probe：列出各探测结果，便于在故障机上对照。"""
    ifname = iface or detect_iface()
    src = _campus_ipv6_addr(ifname)
    ok, detail = ipv6_diagnose(timeout, ifname)
    return f"iface={ifname or 'unknown'} | campus_src={src} | has_global={has_global_ipv6(ifname)} | ipv6_ok={ok} | {detail}"


_HEAVY_FIX_COOLDOWN = 1800.0  # 30 分钟内最多一次管理员修复/重启网卡
_HEAVY_FIX_STAMP = Path(__file__).resolve().parent / ".last_heavy_fix"
_IPV6_REPAIR_COOLDOWN = 300.0  # 任何修复阶梯至少间隔 5 分钟，防止持续抖动
_IPV6_REPAIR_STAMP = Path(__file__).resolve().parent / ".last_ipv6_repair"
_IPV6_KEEPALIVE_STAMP = Path(__file__).resolve().parent / ".last_ipv6_keepalive"
_INSTANCE_LOCK = Path(__file__).resolve().parent / ".instance.lock"


@contextmanager
def _process_lock() -> Iterator[bool]:
    """跨计划任务和手动入口互斥；拿不到锁时不进入修复流程。"""
    try:
        handle = _INSTANCE_LOCK.open("a+b")
    except OSError as exc:
        _LOG.warning("无法创建实例锁，跳过本轮: %s", exc)
        yield False
        return
    locked = False
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        locked = True
    except OSError:
        handle.close()
        yield False
        return
    try:
        yield locked
    finally:
        try:
            handle.seek(0)
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def _ipv6_repair_allowed() -> bool:
    try:
        last = float(_IPV6_REPAIR_STAMP.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return True
    return (time.time() - last) >= _IPV6_REPAIR_COOLDOWN


def _ipv6_repair_touch() -> None:
    try:
        _IPV6_REPAIR_STAMP.write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass


def _ipv6_keepalive_due(interval_sec: float) -> bool:
    if interval_sec <= 0:
        return False
    try:
        last = float(_IPV6_KEEPALIVE_STAMP.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return True
    return (time.time() - last) >= interval_sec


def _ipv6_keepalive_touch() -> None:
    try:
        _IPV6_KEEPALIVE_STAMP.write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass


def _win_renew6(iface: str) -> tuple[bool, str]:
    """非破坏性续租，用于校园 DHCPv6/RA 会话短寿命的保活。"""
    if not iface:
        return False, "no active adapter"
    code, out = _run_cmd(["ipconfig", "/renew6", iface], timeout=30.0)
    if code != 0:
        return False, f"exit={code} {out[:200]}"
    _ipv6_keepalive_touch()
    return True, "renew6 ok"


def _heavy_fix_allowed() -> bool:
    try:
        last = float(_HEAVY_FIX_STAMP.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return True
    return (time.time() - last) >= _HEAVY_FIX_COOLDOWN


def _heavy_fix_touch() -> None:
    try:
        _HEAVY_FIX_STAMP.write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass


def _win_pin_gateway(iface: str) -> tuple[bool, str]:
    """Pin the current IPv6 default gateway in the active neighbor table.

    Must run before renew6/relogin: those actions can restore connectivity
    briefly and mask a stale/Probed gateway neighbor, only for it to fail again.
    """
    helper = Path(__file__).resolve().parent / "fix_ipv6_admin.ps1"
    if not helper.exists():
        return False, f"helper missing: {helper}"
    code, out = _run_cmd(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(helper),
            "-InterfaceAlias",
            iface,
            "-PinOnly",
        ],
        timeout=25.0,
    )
    return code == 0, f"exit={code} {out[:300]}"


def _win_run_fix_task(task_name: str = "XidianFixIPv6", wait_sec: float = 25.0) -> bool:
    """触发管理员计划任务静默修复（install.ps1 -WithFixTask / recreate_tasks 注册的）。"""
    if not _heavy_fix_allowed():
        _LOG.debug("heavy fix cooldown, skip %s", task_name)
        return False
    code, out = _run_cmd(["schtasks", "/Run", "/TN", task_name], timeout=15.0)
    if code != 0:
        _LOG.debug("schtasks /Run %s 失败: %s", task_name, out[:120])
        return False
    _heavy_fix_touch()
    _LOG.info("已触发管理员修复任务 %s（无 UAC）", task_name)
    time.sleep(wait_sec)
    return True


def _relogin_dual_stack(client: SrunClient) -> tuple[bool, str]:
    """注销并强制双栈重新登录（实测可修复「有 v6 地址但不通」）。"""
    try:
        client.logout()
    except Exception as exc:
        _LOG.debug("logout before relogin: %s", exc)
    ip = local_ip()
    try:
        res = client.login(ip, double_stack="1")
    except Exception as exc:
        return False, f"relogin error: {exc}"
    error = res.get("error")
    suc = res.get("suc_msg")
    if error == "ok" or suc in {"login_ok", "sucess", "success"}:
        try:
            info = client.user_info()
        except Exception as exc:
            return False, f"dual_relogin verification error: {exc}"
        if is_online(info):
            return True, f"dual_relogin verified ip={extract_ip(info) or ip}"
        return False, f"dual_relogin response ok but session offline: {info.get('error')}"
    msg = res.get("error_msg") or res.get("ecode") or res.get("error") or res
    return False, f"dual_relogin fail: {msg}"


def _win_refresh_ipv6(
    client: SrunClient | None,
    iface: str,
    wait_sec: float,
) -> tuple[bool, str]:
    """Windows IPv6 repair ladder.

    1. Pin the current IPv6 default gateway neighbor (fixes reboot / re-enumeration
       when the interface index changes or the static neighbor is lost).
    2. Let the SYSTEM task retry the pin if direct invocation needs elevation.
    3. Only then: renew6 -> dual-stack relogin -> adapter restart.
    """
    notes: list[str] = []
    if not iface:
        return False, "无法确定活动网卡，已停止修复（不会操作全部适配器）。"
    notes.append(f"iface={iface}")
    notes.append(f"had_addr={has_global_ipv6(iface)}")

    def _ipcfg(*args: str) -> tuple[int, str]:
        return _run_cmd(["ipconfig", *args, iface], timeout=30.0)

    def _check(stage: str) -> bool:
        time.sleep(2.0)
        ok, detail = ipv6_diagnose(iface=iface)
        notes.append(f"{stage}.probe={ok} {detail[:500]}")
        return ok

    # 1) Pin the gateway neighbor before anything that can restore traffic briefly.
    pin_ok, pin_msg = _win_pin_gateway(iface)
    notes.append(f"1.gateway_pin={pin_ok} {pin_msg[:350]}")
    if pin_ok and _check("1"):
        return True, "; ".join(notes)

    # 2) If direct invocation lacked permission/helper, let the SYSTEM task pin it.
    if not pin_ok and _heavy_fix_allowed():
        if _win_run_fix_task("XidianFixIPv6", wait_sec=max(wait_sec, 20.0)):
            notes.append("2.fix_task=XidianFixIPv6")
            if _check("2"):
                return True, "; ".join(notes)
        else:
            notes.append("2.fix_task=unavailable")
    elif not pin_ok:
        notes.append("2.fix_task=cooldown")

    # 3) Non-destructive DHCPv6 renew. A temporary recovery without a pinned
    # gateway neighbor is not considered a fix.
    code, out = _ipcfg("/renew6")
    notes.append(f"3.renew6 exit={code}")
    if code != 0 and out:
        notes.append(out[:160])
    if _check("3"):
        if pin_ok:
            return True, "; ".join(notes)
        notes.append("3.renew6_up_but_gateway_not_pinned")
        return False, "; ".join(notes)

    # 4) Dual-stack relogin, verifying the session through rad_user_info.
    if client is not None:
        ok, msg = _relogin_dual_stack(client)
        notes.append("4." + msg)
        if ok and _check("4"):
            if pin_ok:
                return True, "; ".join(notes)
            notes.append("4.relogin_up_but_gateway_not_pinned")
            return False, "; ".join(notes)

    # 5) Last resort: restart only the active adapter, with a 30-minute cooldown.
    if not _heavy_fix_allowed():
        notes.append("5.restart=cooldown")
    else:
        escaped = iface.replace("'", "''")
        code, out = _run_cmd(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                f"Restart-NetAdapter -Name '{escaped}' -Confirm:$false -ErrorAction Stop",
            ],
            timeout=30.0,
        )
        _heavy_fix_touch()
        notes.append(f"5.restart-adapter exit={code}")
        if code != 0 and out:
            notes.append(out[:160])
        time.sleep(wait_sec)
        # After a restart the interface index may change; pin the new gateway.
        pin_again, pin_msg = _win_pin_gateway(iface)
        notes.append(f"5.gateway_pin_after_restart={pin_again} {pin_msg[:250]}")
        if pin_again and ipv6_ok(iface=iface):
            notes.append("ok=after_restart")
            return True, "; ".join(notes)

    ok, detail = ipv6_diagnose(iface=iface)
    notes.append(f"has_addr={has_global_ipv6(iface)}")
    notes.append(f"final_probe={ok} {detail[:500]}")
    return ok, "; ".join(notes)


def refresh_ipv6(
    iface: str,
    use_sudo: bool = True,
    wait_sec: float = 8.0,
    client: SrunClient | None = None,
) -> tuple[bool, str]:
    """刷新 IPv6。Windows 走四级阶梯；Linux 为 flush+rdisc6。"""
    if sys.platform == "win32":
        return _win_refresh_ipv6(client, iface or "", wait_sec)

    if sys.platform != "linux":
        return False, f"IPv6 刷新不支持 {sys.platform}"

    notes: list[str] = []

    def _exec(argv: list[str]) -> tuple[int, str]:
        if use_sudo and os.geteuid() != 0:
            return _run_cmd(["sudo", "-n"] + argv)
        return _run_cmd(argv)

    if not iface:
        iface = detect_iface()
    notes.append(f"iface={iface}")
    notes.append(f"had_addr={has_global_ipv6(iface)}")

    code, out = _exec(["ip", "-6", "addr", "flush", "dev", iface, "scope", "global"])
    notes.append(f"flush exit={code}")
    if out:
        notes.append(out[:120])

    code, out = _exec(["rdisc6", "-1", iface])
    if code == 127:
        notes.append("rdisc6 not found")
        code2, out2 = _exec(["dhclient", "-6", "-1", iface])
        if code2 == 127:
            code3, _ = _exec(["ndisc6", "-1", "fe80::1", iface])
            notes.append(f"ndisc6 exit={code3}")
        else:
            notes.append(f"dhclient -6 exit={code2}")
            if out2:
                notes.append(out2[:120])
    else:
        notes.append(f"rdisc6 exit={code}")
        if out:
            notes.append(out[:120])

    time.sleep(wait_sec)
    ok = ipv6_ok()
    notes.append(f"has_addr={has_global_ipv6(iface)}")
    notes.append(f"ipv6_ok={ok}")
    return ok, "; ".join(notes)


def ensure_online(
    client: SrunClient,
    *,
    iface: str | None = None,
    check_ipv6: bool = True,
    ipv6_sudo: bool = True,
    ipv6_wait: float = 8.0,
    ipv6_keepalive: float = 0.0,
) -> tuple[bool, str]:
    """IPv4 与启用的 IPv6 检查都通过才返回成功。"""
    try:
        info = client.user_info()
    except Exception as exc:
        _LOG.debug("rad_user_info 失败: %s", exc)
        info = {}

    if is_online(info):
        ip = extract_ip(info) or local_ip()
        base = f"已在线 ip={ip}"
    else:
        ip = extract_ip(info) or local_ip()
        _LOG.info("未在线，开始登录 ip=%s", ip)
        try:
            res = client.login(ip)
        except Exception as exc:
            return False, f"登录请求失败: {exc}"

        error = res.get("error")
        suc_msg = res.get("suc_msg")
        if error != "ok" and suc_msg not in {"login_ok", "sucess", "success"}:
            msg = res.get("error_msg") or res.get("ecode") or res.get("error") or res
            return False, f"登录失败: {msg}"
        try:
            info = client.user_info()
        except Exception as exc:
            return False, f"登录后状态验证失败: {exc}"
        if not is_online(info):
            return False, f"登录响应成功但会话仍离线: {info.get('error')}"
        ip = extract_ip(info) or ip
        base = f"登录成功并验证 ip={ip}"

    if not check_ipv6:
        return True, base

    ifname = iface or detect_iface()
    if not ifname:
        return False, f"{base} ipv6=FAIL: 无法确定活动网卡，未执行任何修复。"
    if sys.platform == "win32" and ipv6_keepalive > 0 and _ipv6_keepalive_due(ipv6_keepalive):
        renewed, renew_note = _win_renew6(ifname)
        _LOG.info("IPv6 保活续租 dev=%s %s", ifname, renew_note)
        if renewed:
            time.sleep(2.0)
    ok6, detail = ipv6_diagnose(iface=ifname)
    if ok6:
        return True, f"{base} ipv6=ok"

    # 多轮、多目标确认；短抖动不再触发 renew/logout/restart。
    for delay in (2.0, 4.0, 8.0):
        time.sleep(delay)
        ok6, detail = ipv6_diagnose(iface=ifname)
        if ok6:
            return True, f"{base} ipv6=ok_after_retry"
    if not _ipv6_repair_allowed():
        return False, f"{base} ipv6=FAIL: 修复冷却中；{detail[:700]}"

    _LOG.warning("IPv6 多轮探测均失败，开始修复 dev=%s", ifname)
    try:
        _ipv6_repair_touch()
        ok6, repair_detail = refresh_ipv6(
            ifname,
            use_sudo=ipv6_sudo,
            wait_sec=ipv6_wait,
            client=client,
        )
    except Exception as exc:
        return False, f"{base} ipv6=FAIL: 修复异常: {exc}"
    detail = f"{detail[:300]}; {repair_detail}"

    # 修复后的瞬时成功不算成功，必须再次稳定通过。
    if ok6:
        time.sleep(3.0)
        ok6, stable_detail = ipv6_diagnose(iface=ifname)
        detail += f"; stable_probe={ok6} {stable_detail[:500]}"

    # 修复可能注销 IPv4，最终必须重新查询并在必要时恢复一次。
    try:
        after = client.user_info()
        if not is_online(after):
            ip = extract_ip(after) or ip
            client.login(ip, double_stack="1")
            after = client.user_info()
    except Exception as exc:
        return False, f"{base} ipv4=UNKNOWN after repair: {exc}; {detail[:500]}"
    if not is_online(after):
        return False, f"{base} ipv4=FAIL after repair; {detail[:500]}"

    if ok6:
        return True, f"{base} ipv4=verified ipv6=stable({ifname})"
    return False, f"{base} ipv4=verified ipv6=FAIL({ifname}); {detail[:1000]}"


def load_config(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise SystemExit(
            f"找不到配置文件 {path}\n"
            f"请复制 config.example.json 为 config.json 并填写账号密码。"
        )
    cfg = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(cfg, dict):
        raise SystemExit("config.json 顶层必须是 JSON 对象。")
    if not cfg.get("username") or not cfg.get("password"):
        raise SystemExit("config.json 中必须填写 username 与 password。")
    return cfg


def setup_logging(log_file: Path | None, verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_file is not None:
        handlers.append(
            RotatingFileHandler(
                log_file, maxBytes=5_000_000, backupCount=3, encoding="utf-8"
            )
        )
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=handlers,
    )


def run_once(
    client: SrunClient,
    max_attempts: int,
    interval: float,
    *,
    iface: str | None = None,
    check_ipv6: bool = True,
    ipv6_sudo: bool = True,
    ipv6_wait: float = 8.0,
    ipv6_keepalive: float = 0.0,
) -> int:
    for attempt in range(1, max_attempts + 1):
        ok, msg = ensure_online(
            client,
            iface=iface,
            check_ipv6=check_ipv6,
            ipv6_sudo=ipv6_sudo,
            ipv6_wait=ipv6_wait,
            ipv6_keepalive=ipv6_keepalive,
        )
        if ok:
            _LOG.info("%s", msg)
            return 0
        _LOG.warning("第 %s/%s 次失败：%s", attempt, max_attempts, msg)
        if attempt < max_attempts:
            time.sleep(interval)
    _LOG.error("重试 %s 次仍未成功，请手动打开门户检查账号密码。", max_attempts)
    return 1


def run_watch(
    client: SrunClient,
    interval: float,
    *,
    iface: str | None = None,
    check_ipv6: bool = True,
    ipv6_sudo: bool = True,
    ipv6_wait: float = 8.0,
    ipv6_keepalive: float = 0.0,
) -> int:
    _LOG.info("守护模式启动，每 %s 秒检查一次", interval)
    while True:
        ok, msg = ensure_online(
            client,
            iface=iface,
            check_ipv6=check_ipv6,
            ipv6_sudo=ipv6_sudo,
            ipv6_wait=ipv6_wait,
            ipv6_keepalive=ipv6_keepalive,
        )
        if ok:
            _LOG.debug("%s", msg)
        else:
            _LOG.warning("%s", msg)
        time.sleep(interval)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="西电校园网 srun 自动登录")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(__file__).resolve().parent / "config.json",
        help="配置文件路径",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="登录一次（带重试）后退出，适合计划任务",
    )
    parser.add_argument(
        "--watch",
        action="store_true",
        help="常驻检测掉线并自动重连",
    )
    parser.add_argument("--max-attempts", type=int, default=30, help="--once 时最大尝试次数")
    parser.add_argument("--interval", type=float, default=30.0, help="重试/检查间隔（秒）")
    parser.add_argument("--status", action="store_true", help="只查询在线状态")
    parser.add_argument("--probe", action="store_true", help="打印 IPv6 各项探测结果")
    parser.add_argument("--logout", action="store_true", help="注销当前会话")
    parser.add_argument(
        "--iface",
        default="",
        help="网卡/适配器名（Linux 如 eth0；Windows 如 以太网，留空=按默认路由自动选择）",
    )
    parser.add_argument(
        "--no-ipv6",
        action="store_true",
        help="跳过 IPv6 检查/刷新",
    )
    parser.add_argument(
        "--ipv6-keepalive",
        type=float,
        default=None,
        help="Windows 非破坏性 renew6 保活间隔秒数；0=关闭",
    )
    parser.add_argument(
        "--ipv6-wait",
        type=float,
        default=8.0,
        help="刷新 IPv6 后等待秒数再复测",
    )
    parser.add_argument(
        "--no-sudo",
        action="store_true",
        help="IPv6 刷新不使用 sudo（需 root 或已有权限）",
    )
    parser.add_argument(
        "--fix-ipv6",
        action="store_true",
        help="仅刷新 IPv6 地址并退出",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="调试日志")
    parser.add_argument("--no-log-file", action="store_true", help="不写入 login.log")
    args = parser.parse_args(argv)

    log_file = None if args.no_log_file else Path(__file__).resolve().parent / "login.log"
    setup_logging(log_file, args.verbose)

    cfg = load_config(args.config)
    client = SrunClient(cfg)

    # IPv6 选项：CLI 优先，否则用配置文件
    iface = args.iface or str(cfg.get("iface", "") or "")
    check_ipv6 = (not args.no_ipv6) and _config_bool(cfg.get("ipv6_check", True), "ipv6_check")
    ipv6_sudo = (not args.no_sudo) and _config_bool(cfg.get("ipv6_sudo", True), "ipv6_sudo")
    ipv6_wait = args.ipv6_wait if args.ipv6_wait != 8.0 else float(cfg.get("ipv6_wait", 8.0))
    raw_keepalive = (
        args.ipv6_keepalive
        if args.ipv6_keepalive is not None
        else float(cfg.get("ipv6_keepalive", 0.0))
    )
    ipv6_keepalive = float(raw_keepalive)
    if not 0 <= ipv6_keepalive <= 3600:
        raise SystemExit("ipv6_keepalive 必须在 0..3600 秒之间（0 表示关闭）。")
    if not iface:
        iface = None

    if args.fix_ipv6:
        ifname = iface or detect_iface()
        if not check_ipv6:
            check_ipv6 = True
        ok6, detail = refresh_ipv6(
            ifname,
            use_sudo=ipv6_sudo,
            wait_sec=ipv6_wait,
            client=client,
        )
        _LOG.info("IPv6 刷新完成 dev=%s ok=%s detail=%s", ifname, ok6, detail)
        return 0 if ok6 else 1

    if args.probe:
        _LOG.info("%s", probe_report(3.0, iface))
        return 0

    if args.status:
        info = client.user_info()
        online = is_online(info)
        ip = extract_ip(info) or local_ip()
        v6 = "skip"
        if check_ipv6:
            v6 = "ok" if ipv6_ok(iface=iface) else "down"
        _LOG.info(
            "在线=%s ip=%s ipv6=%s raw=%s",
            online,
            ip,
            v6,
            {
                key: ("***" if key in {"access_token", "challenge", "password", "user_name"} else value)
                for key, value in info.items()
            },
        )
        return 0 if online else 2

    if args.logout:
        res = client.logout()
        _LOG.info("注销结果: %s", res)
        return 0

    kw = dict(
        iface=iface,
        check_ipv6=check_ipv6,
        ipv6_sudo=ipv6_sudo,
        ipv6_wait=ipv6_wait,
        ipv6_keepalive=ipv6_keepalive,
    )
    with _process_lock() as locked:
        if not locked:
            _LOG.info("另一个登录/修复实例正在运行，本次跳过。")
            return 0
        if args.watch:
            return run_watch(client, args.interval, **kw)

        # 默认 / --once：适合每月 1 号计划任务，断网瞬间自动重试
        return run_once(client, args.max_attempts, args.interval, **kw)


if __name__ == "__main__":
    sys.exit(main())
