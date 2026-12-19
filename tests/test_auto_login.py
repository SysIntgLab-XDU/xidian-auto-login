"""Fast, offline regression tests. No real sockets, adapters, or task changes."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import auto_login as app  # noqa: E402


class FakeClient:
    def __init__(self, online: bool = True) -> None:
        self.online = online
        self.logins: list[tuple[str, str | None]] = []

    def user_info(self) -> dict[str, object]:
        if self.online:
            return {"error": "ok", "client_ip": "10.0.0.2"}
        return {"error": "not_online_error", "client_ip": "10.0.0.2"}

    def login(self, ip: str, double_stack: str | None = None) -> dict[str, str]:
        self.logins.append((ip, double_stack))
        self.online = True
        return {"error": "ok", "suc_msg": "login_ok"}


def test_config_booleans_are_strict() -> None:
    with pytest.raises(ValueError, match="https"):
        app.SrunClient({"username": "u", "password": "p", "https": "false"})
    with pytest.raises(ValueError, match="double_stack"):
        app.SrunClient({"username": "u", "password": "p", "double_stack": "false"})


def test_double_stack_defaults_to_enabled() -> None:
    client = app.SrunClient({"username": "u", "password": "p"})
    assert client.double_stack == "1"

def test_explicit_offline_error_wins_over_stale_fields() -> None:
    info = {"error": "not_online_error", "user_name": "u", "sum_bytes": 123}
    assert app.is_online(info) is False
    assert app.is_online({"error": "ok"}) is True


def test_detect_iface_uses_default_route_result(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app.sys, "platform", "win32")
    monkeypatch.setattr(app, "_powershell", lambda *a, **k: (0, "Ethernet 2\n"))
    assert app.detect_iface() == "Ethernet 2"


def test_campus_address_is_bound_to_adapter_and_filters_ula(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app.sys, "platform", "win32")
    monkeypatch.setattr(
        app,
        "_win_global_ipv6",
        lambda iface: ["fd7a:115c:a1e0::1", "2001:250:1006:aaaa::2"],
    )
    assert app._campus_ipv6_addr("以太网") == "2001:250:1006:aaaa::2"


def test_empty_iface_stops_destructive_repair(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected(*args, **kwargs):
        raise AssertionError("No command may run without a resolved adapter")

    monkeypatch.setattr(app, "_run_cmd", unexpected)
    monkeypatch.setattr(app, "_powershell", unexpected)
    assert app._win_refresh_ipv6(None, "", 1.0)[0] is False


def test_ipv6_failure_never_reports_success(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app, "detect_iface", lambda: "Ethernet")
    monkeypatch.setattr(app.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(app, "ipv6_diagnose", lambda **kwargs: (False, "probe failed"))
    monkeypatch.setattr(app, "_ipv6_repair_allowed", lambda: True)
    monkeypatch.setattr(app, "_ipv6_repair_touch", lambda: None)
    monkeypatch.setattr(app, "refresh_ipv6", lambda *a, **k: (False, "repair failed"))

    ok, message = app.ensure_online(FakeClient(), iface="Ethernet", ipv6_wait=0)
    assert ok is False
    assert "ipv6=FAIL" in message
    assert "ipv4=verified" in message


def test_ipv6_repair_must_stabilize(monkeypatch: pytest.MonkeyPatch) -> None:
    # Initial check + three debounce retries + post-repair stable check all fail.
    sequence = iter([(False, "down")] * 5)
    monkeypatch.setattr(app, "detect_iface", lambda: "Ethernet")
    monkeypatch.setattr(app.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(app, "ipv6_diagnose", lambda **kwargs: next(sequence))
    monkeypatch.setattr(app, "_ipv6_repair_allowed", lambda: True)
    monkeypatch.setattr(app, "_ipv6_repair_touch", lambda: None)
    monkeypatch.setattr(app, "refresh_ipv6", lambda *a, **k: (True, "nominal success"))

    ok, message = app.ensure_online(FakeClient(), iface="Ethernet", ipv6_wait=0)
    assert ok is False
    assert "stable_probe=False" in message


def test_ipv6_repair_success_requires_both_stable_and_ipv4(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sequence = iter([(False, "down")] * 4 + [(True, "stable")])
    monkeypatch.setattr(app, "detect_iface", lambda: "Ethernet")
    monkeypatch.setattr(app.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(app, "ipv6_diagnose", lambda **kwargs: next(sequence))
    monkeypatch.setattr(app, "_ipv6_repair_allowed", lambda: True)
    monkeypatch.setattr(app, "_ipv6_repair_touch", lambda: None)
    monkeypatch.setattr(app, "refresh_ipv6", lambda *a, **k: (True, "renewed"))

    ok, message = app.ensure_online(FakeClient(), iface="Ethernet", ipv6_wait=0)
    assert ok is True
    assert "ipv6=stable" in message
    assert "ipv4=verified" in message


def test_cooldown_prevents_repeated_repairs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app, "detect_iface", lambda: "Ethernet")
    monkeypatch.setattr(app.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(app, "ipv6_diagnose", lambda **kwargs: (False, "down"))
    monkeypatch.setattr(app, "_ipv6_repair_allowed", lambda: False)

    def no_repair(*args, **kwargs):
        raise AssertionError("repair must respect cooldown")

    monkeypatch.setattr(app, "refresh_ipv6", no_repair)
    ok, message = app.ensure_online(FakeClient(), iface="Ethernet", ipv6_wait=0)
    assert ok is False
    assert "冷却中" in message


def test_keepalive_renew_runs_before_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[str] = []
    monkeypatch.setattr(app.sys, "platform", "win32")
    monkeypatch.setattr(app, "detect_iface", lambda: "Ethernet")
    monkeypatch.setattr(app, "_ipv6_keepalive_due", lambda _seconds: True)
    monkeypatch.setattr(app.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        app,
        "_win_renew6",
        lambda iface: (called.append(iface) or True, "renew6 ok"),
    )
    monkeypatch.setattr(app, "ipv6_diagnose", lambda **kwargs: (True, "https ok"))

    ok, message = app.ensure_online(
        FakeClient(), iface="Ethernet", ipv6_wait=0, ipv6_keepalive=240
    )
    assert ok is True
    assert called == ["Ethernet"]
    assert "ipv6=ok" in message


def test_gateway_pin_precedes_renew(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app, "has_global_ipv6", lambda iface=None: True)
    monkeypatch.setattr(app.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(app, "_win_pin_gateway", lambda iface: (True, "pinned"))
    monkeypatch.setattr(app, "ipv6_diagnose", lambda **kwargs: (True, "up"))

    def no_renew(argv, **kwargs):
        raise AssertionError(f"renew/relogin must not run before a pinned probe: {argv}")

    monkeypatch.setattr(app, "_run_cmd", no_renew)
    ok, detail = app._win_refresh_ipv6(None, "Ethernet", 0)
    assert ok is True
    assert "1.gateway_pin=True" in detail
    assert "1.probe=True" in detail


def test_system_fix_task_retries_pin_before_renew(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app, "has_global_ipv6", lambda iface=None: True)
    monkeypatch.setattr(app.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(app, "_win_pin_gateway", lambda iface: (False, "access denied"))
    monkeypatch.setattr(app, "_heavy_fix_allowed", lambda: True)
    monkeypatch.setattr(app, "_win_run_fix_task", lambda *a, **k: True)
    monkeypatch.setattr(app, "ipv6_diagnose", lambda **kwargs: (True, "up"))

    def no_renew(argv, **kwargs):
        raise AssertionError(f"renew must wait for SYSTEM pin task: {argv}")

    monkeypatch.setattr(app, "_run_cmd", no_renew)
    ok, detail = app._win_refresh_ipv6(None, "Ethernet", 0)
    assert ok is True
    assert "2.fix_task=XidianFixIPv6" in detail


def test_temporary_renew_while_unpinned_is_not_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app, "has_global_ipv6", lambda iface=None: True)
    monkeypatch.setattr(app.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(app, "_win_pin_gateway", lambda iface: (False, "not admin"))
    monkeypatch.setattr(app, "_heavy_fix_allowed", lambda: True)
    monkeypatch.setattr(app, "_win_run_fix_task", lambda *a, **k: False)
    monkeypatch.setattr(app, "_run_cmd", lambda argv, **kwargs: (0, ""))
    monkeypatch.setattr(app, "ipv6_diagnose", lambda **kwargs: (True, "temporary up"))

    ok, detail = app._win_refresh_ipv6(None, "Ethernet", 0)
    assert ok is False
    assert "renew6_up_but_gateway_not_pinned" in detail


def test_fix_ipv6_cli_passes_client_for_relogin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_client = object()
    called: dict[str, object] = {}
    monkeypatch.setattr(app, "setup_logging", lambda *a, **k: None)
    monkeypatch.setattr(
        app, "load_config", lambda path: {"username": "u", "password": "p"}
    )
    monkeypatch.setattr(app, "SrunClient", lambda cfg: fake_client)
    monkeypatch.setattr(app, "detect_iface", lambda: "Ethernet")

    def fake_refresh(ifname, **kwargs):
        called["ifname"] = ifname
        called["client"] = kwargs.get("client")
        return True, "ok"

    monkeypatch.setattr(app, "refresh_ipv6", fake_refresh)
    assert app.main(["--fix-ipv6", "--no-log-file"]) == 0
    assert called == {"ifname": "Ethernet", "client": fake_client}


def test_diagnose_requires_default_source_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app, "detect_iface", lambda: "Ethernet")
    monkeypatch.setattr(app, "_campus_ipv6_addr", lambda iface=None: "2001:250:1006:aaaa::1")
    calls: list[str | None] = []

    def fake_probe(src, host, port, timeout, label):
        calls.append(src)
        if src is None:
            return False, f"{label} {host} -> timeout"
        return True, f"{label} {host} -> ok local={src}"

    monkeypatch.setattr(app, "_ipv6_tcp_probe", fake_probe)
    ok, detail = app.ipv6_diagnose(timeout=3.0, iface="Ethernet")
    assert ok is False
    assert calls[0] is None
    assert "default_source_selection_failed_but_bound_source_ok" in detail


def test_diagnose_accepts_working_default_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app, "detect_iface", lambda: "Ethernet")
    monkeypatch.setattr(app, "_campus_ipv6_addr", lambda iface=None: "2001:250:1006:aaaa::1")
    calls: list[str | None] = []

    def fake_probe(src, host, port, timeout, label):
        calls.append(src)
        return True, f"{label} {host} -> ok local=2001:250:1006:aaaa::1"

    monkeypatch.setattr(app, "_ipv6_tcp_probe", fake_probe)
    ok, detail = app.ipv6_diagnose(timeout=3.0, iface="Ethernet")
    assert ok is True
    assert calls == [None]
    assert "default_source_selection_failed" not in detail
