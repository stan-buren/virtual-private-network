"""Health checker and manual-mode configuration tests."""

from __future__ import annotations

from unittest.mock import MagicMock

import yaml

from vpn.core.health.checker import HealthChecker


def _checker(results: list[object]) -> HealthChecker:
    shell = MagicMock()
    shell.run.side_effect = results
    return HealthChecker(
        shell=shell,
        targets=["https://example.com"],
        user_agents=["TestAgent/1.0"],
        interval_range=(1, 2),
        sample_size=1,
    )


def test_check_returns_true_on_success() -> None:
    result = MagicMock()
    result.returncode = 0
    assert _checker([result])._check() is True


def test_check_returns_false_on_none_result() -> None:
    assert _checker([None])._check() is False


def test_health_config_enabled_true(tmp_path, monkeypatch) -> None:
    import vpn.config.paths as paths_mod

    cfg = {
        "health": {
            "enabled": True,
            "check_interval_min": 15,
            "check_interval_max": 30,
            "fail_threshold": 3,
            "curl_timeout": 5,
            "targets": ["https://example.com"],
            "user_agents": ["UA"],
        }
    }
    (tmp_path / "health.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    monkeypatch.setattr(paths_mod, "CONFIG_DIR", tmp_path)

    from vpn.config.core.health import HealthConfig

    parsed = HealthConfig._from_yaml()
    assert parsed.enabled is True


class _FakeSock:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload
        self.sent = b""

    def connect(self, _addr) -> None:
        pass

    def sendall(self, data: bytes) -> None:
        self.sent += data

    def shutdown(self, _how) -> None:
        pass

    def recv(self, _n: int) -> bytes:
        return self._payload

    def close(self) -> None:
        pass


def test_ipc_call_roundtrip(monkeypatch) -> None:
    import vpn.cli.ipc as ipc

    payload = b'{"jsonrpc":"2.0","result":{"status":"ok"},"id":1}'
    monkeypatch.setattr(ipc.socket, "socket", lambda *a, **k: _FakeSock(payload))
    assert ipc.call("status") == {"status": "ok"}


def test_ipc_call_raises_on_error(monkeypatch) -> None:
    import pytest

    import vpn.cli.ipc as ipc

    payload = b'{"jsonrpc":"2.0","error":"boom","id":1}'
    monkeypatch.setattr(ipc.socket, "socket", lambda *a, **k: _FakeSock(payload))
    with pytest.raises(RuntimeError, match="boom"):
        ipc.call("status")
