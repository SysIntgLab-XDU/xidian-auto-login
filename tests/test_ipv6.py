#!/usr/bin/env python3
"""IPv6 检测/刷新相关逻辑冒烟测试（不碰真实网络）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from auto_login import detect_iface, has_global_ipv6, ipv6_ok, refresh_ipv6  # noqa: E402


def main() -> int:
    iface = detect_iface()
    print("iface:", repr(iface))
    assert isinstance(iface, str)  # Windows 允许为空（=全部适配器）

    print("has_global_ipv6:", has_global_ipv6(iface or None))
    print("ipv6_ok:", ipv6_ok(timeout=0.3))
    ok, detail = refresh_ipv6(iface, use_sudo=False, wait_sec=0.2)
    print("refresh_ipv6:", ok, detail[:240])
    assert isinstance(ok, bool) and isinstance(detail, str)
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
