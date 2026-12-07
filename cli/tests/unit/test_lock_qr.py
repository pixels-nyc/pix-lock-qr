#!/usr/bin/env python3
"""Unit tests for `lock.qr_surface` (`cli/src/lock/qr_surface.py`)."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

CLI_DIR = Path(__file__).resolve().parent.parent.parent
SRC_DIR = CLI_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from lock import qr_surface


class TestRuntimePaths:
    def test_runtime_dir_prefers_xdg_runtime_dir(self, monkeypatch, tmp_path):
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
        assert qr_surface.runtime_dir() == tmp_path

    def test_runtime_dir_falls_back_to_run_user_uid(self, monkeypatch):
        monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
        monkeypatch.setattr(os, "getuid", lambda: 1234)
        assert qr_surface.runtime_dir() == Path("/run/user/1234")

    def test_qr_and_custom_image_paths_default_and_explicit(self, monkeypatch, tmp_path):
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
        assert qr_surface.qr_image_path() == tmp_path / "pixelscreenlock-qr.png"
        assert qr_surface.custom_image_path() == tmp_path / "pixelscreenlock-img.png"

        other = tmp_path / "custom"
        assert qr_surface.qr_image_path(other) == other / "pixelscreenlock-qr.png"
        assert qr_surface.custom_image_path(other) == other / "pixelscreenlock-img.png"


class TestBuildQrUrl:
    @pytest.mark.parametrize("mode", ["unlock", "tmux", "media"])
    def test_valid_modes_and_trailing_slash_stripping(self, mode):
        url = qr_surface.build_qr_url("https://pixos.local///", "tok_123", mode=mode)
        assert url == f"https://pixos.local/lock-qr?t=tok_123&mode={mode}"

    def test_default_mode_is_unlock_and_token_is_quoted(self):
        url = qr_surface.build_qr_url("https://host:8443", "a/b+c d&e=f")
        assert url == "https://host:8443/lock-qr?t=a%2Fb%2Bc%20d%26e%3Df&mode=unlock"

    def test_invalid_mode_raises_value_error(self):
        with pytest.raises(ValueError, match="Invalid QR mode"):
            qr_surface.build_qr_url("https://host", "tok", mode="admin")


class TestGenerateQrPng:
    def test_mocked_qrencode_atomic_replace_and_args(self, tmp_path):
        out = tmp_path / "nested" / "qr.png"
        seen_cmds = []

        def fake_run(cmd):
            seen_cmds.append(list(cmd))
            out_idx = cmd.index("-o") + 1
            Path(cmd[out_idx]).write_bytes(b"\x89PNG\r\n\x1a\nFAKE")
            return subprocess.CompletedProcess(cmd, 0)

        result = qr_surface.generate_qr_png(
            "https://pixos.local/lock-qr?t=abc&mode=unlock",
            out_path=out,
            size=10,
            run_fn=fake_run,
        )

        assert result == out
        assert out.read_bytes() == b"\x89PNG\r\n\x1a\nFAKE"
        assert len(seen_cmds) == 1
        cmd = seen_cmds[0]
        assert cmd[:7] == ["qrencode", "-t", "PNG", "-s", "10", "-m", "2"]
        assert cmd[7] == "-o"
        assert cmd[8] != str(out)
        assert Path(cmd[8]).parent == out.parent
        assert cmd[9] == "https://pixos.local/lock-qr?t=abc&mode=unlock"
        # No leftover temp files
        assert [p.name for p in out.parent.iterdir()] == ["qr.png"]

    def test_qrencode_nonzero_exit_raises_and_preserves_existing_target(self, tmp_path):
        out = tmp_path / "qr.png"
        out.write_bytes(b"existing")

        def failing_run(cmd):
            return subprocess.CompletedProcess(cmd, 2, stderr="bad input")

        with pytest.raises(RuntimeError, match="exited with code 2"):
            qr_surface.generate_qr_png("https://x", out_path=out, run_fn=failing_run)

        assert out.read_bytes() == b"existing"
        assert [p.name for p in tmp_path.iterdir()] == ["qr.png"]

    def test_qrencode_oserror_raises_runtime_error_and_cleans_temp(self, tmp_path):
        out = tmp_path / "qr.png"

        def missing_bin(cmd):
            raise FileNotFoundError("qrencode not found")

        with pytest.raises(RuntimeError, match="qrencode failed"):
            qr_surface.generate_qr_png("https://x", out_path=out, run_fn=missing_bin)

        assert not out.exists()
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.skipif(shutil.which("qrencode") is None, reason="qrencode not installed")
    def test_real_qrencode_smoke(self, tmp_path):
        out = tmp_path / "real-qr.png"
        result = qr_surface.generate_qr_png(
            "https://pixos.local/lock-qr?t=smoke&mode=unlock",
            out_path=out,
            size=6,
        )
        assert result == out
        data = out.read_bytes()
        assert data.startswith(b"\x89PNG\r\n\x1a\n")
        assert len(data) > 100


class TestSetLockImage:
    def test_copies_atomically_to_default_runtime_path(self, monkeypatch, tmp_path):
        rdir = tmp_path / "run"
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(rdir))
        src = tmp_path / "photo.png"
        src.write_bytes(b"\x89PNG-DATA")

        res = qr_surface.set_lock_image(src)
        expected = rdir / "pixelscreenlock-img.png"
        assert res == expected
        assert expected.read_bytes() == b"\x89PNG-DATA"
        assert [p.name for p in rdir.iterdir()] == ["pixelscreenlock-img.png"]

    def test_missing_source_raises_file_not_found(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            qr_surface.set_lock_image(tmp_path / "does-not-exist.png", out_path=tmp_path / "out.png")


class TestTriggerLockscreenReload:
    def test_returns_true_on_zero_and_false_on_nonzero(self):
        cmds = []

        def ok_run(cmd):
            cmds.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0)

        assert qr_surface.trigger_lockscreen_reload(run_fn=ok_run) is True
        assert cmds == [["pkill", "-USR2", "-x", "pixelscreenlock"]]

        def fail_run(cmd):
            return subprocess.CompletedProcess(cmd, 1)

        assert qr_surface.trigger_lockscreen_reload(run_fn=fail_run) is False

    def test_sends_banner_to_pixelscreenlock_sock(self, monkeypatch, tmp_path):
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
        sock_path = tmp_path / "pixelscreenlock.sock"
        received = []

        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(sock_path))
        srv.listen(1)

        def accept_once():
            conn, _ = srv.accept()
            with conn:
                received.append(conn.recv(4096))

        t = threading.Thread(target=accept_once, daemon=True)
        t.start()

        try:
            ok = qr_surface.trigger_lockscreen_reload(
                banner="Scan QR to unlock",
                run_fn=lambda cmd: subprocess.CompletedProcess(cmd, 0),
            )
            t.join(timeout=2.0)
        finally:
            srv.close()

        assert ok is True
        assert len(received) == 1
        assert json.loads(received[0].decode("utf-8").strip()) == {
            "op": "banner",
            "text": "Scan QR to unlock",
        }

    def test_banner_socket_failure_is_best_effort(self, monkeypatch, tmp_path):
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
        ok = qr_surface.trigger_lockscreen_reload(
            banner="No daemon running",
            run_fn=lambda cmd: subprocess.CompletedProcess(cmd, 0),
        )
        assert ok is True


class TestWriteQrHyprlockSnippet:
    def test_writes_expected_image_block_and_commented_custom_block(self, tmp_path):
        conf = tmp_path / "hypr" / "pixelscreenlock-qr.conf"
        rdir = tmp_path / "runtime"

        written = qr_surface.write_qr_hyprlock_snippet(path=conf, rdir=rdir)
        assert written == conf
        text = conf.read_text(encoding="utf-8")

        assert f"path = {rdir / 'pixelscreenlock-qr.png'}" in text
        assert "reload_time = 2" in text
        assert "size = 220" in text
        assert "rounding = 12" in text
        assert "position = 0, -260" in text
        assert "halign = center" in text
        assert "valign = center" in text
        assert f"#     path = {rdir / 'pixelscreenlock-img.png'}" in text


class TestResolveQrBaseUrl:
    def test_explicit_override_strips_trailing_slash(self):
        assert qr_surface.resolve_qr_base_url("https://custom.host:8443///") == "https://custom.host:8443"

    def test_prefers_tailscale_https_serve_proxying_7681(self, monkeypatch):
        def fake_run(cmd, **kwargs):
            if cmd[:3] == ["tailscale", "serve", "status"]:
                payload = {
                    "Web": {
                        "tp.tail.ts.net:8443": {
                            "Handlers": {"/": {"Proxy": "http://127.0.0.1:7681"}}
                        }
                    }
                }
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")
            raise AssertionError(f"unexpected cmd: {cmd}")

        monkeypatch.setattr(subprocess, "run", fake_run)
        assert qr_surface.resolve_qr_base_url() == "https://tp.tail.ts.net:8443"

    def test_falls_back_to_tailscale_ipv4_7681_when_serve_absent(self, monkeypatch):
        def fake_run(cmd, **kwargs):
            if cmd[:3] == ["tailscale", "serve", "status"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"Web": {}}), stderr="")
            if cmd[:2] == ["tailscale", "status"]:
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=json.dumps(
                        {"Self": {"DNSName": "tp.tail.ts.net.", "TailscaleIPs": ["100.64.1.2"]}}
                    ),
                    stderr="",
                )
            raise AssertionError(f"unexpected cmd: {cmd}")

        monkeypatch.setattr(subprocess, "run", fake_run)
        assert qr_surface.resolve_qr_base_url() == "http://100.64.1.2:7681"


class TestRefreshLockscreenQr:
    def test_issues_challenge_renders_png_and_writes_snippet(self, monkeypatch, tmp_path):
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setattr(qr_surface, "resolve_qr_base_url", lambda base=None: "https://tp.tail.ts.net:7681")
        monkeypatch.setattr(
            qr_surface,
            "generate_qr_png",
            lambda url, out_path=None: (tmp_path / "pixelscreenlock-qr.png"),
        )
        res = qr_surface.refresh_lockscreen_qr(mode="unlock", write_snippet=True, reload=False)
        assert res is not None
        assert res["mode"] == "unlock"
        assert res["url"].startswith("https://tp.tail.ts.net:7681/lock-qr?t=")
        assert (tmp_path / ".config" / "hypr" / "pixelscreenlock-qr.conf").is_file()


class TestDeviceQrProfile:
    def test_load_defaults_when_missing_and_save_roundtrip(self, monkeypatch, tmp_path):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        default_prof = qr_surface.load_device_qr_profile(hostname="tp.tail.ts.net")
        assert default_prof["hostname"] == "tp"
        assert default_prof["mode"] == "unlock"
        assert default_prof["portal"] == "lock-qr"

        saved_path = qr_surface.save_device_qr_profile(
            {"mode": "fleet", "portal": "hub", "banner": "Scan to unlock"},
            hostname="tp.tail.ts.net",
        )
        assert saved_path == tmp_path / "pixos" / "lock-qr.json"

        # Add global defaults alongside device override to verify merge precedence
        raw = json.loads(saved_path.read_text(encoding="utf-8"))
        raw["defaults"] = {"mode": "tmux", "size": 260}
        saved_path.write_text(json.dumps(raw), encoding="utf-8")

        loaded = qr_surface.load_device_qr_profile(hostname="tp")
        assert loaded["mode"] == "fleet"  # device override wins over global default
        assert loaded["portal"] == "hub"
        assert loaded["size"] == 260
        assert loaded["banner"] == "Scan to unlock"

    def test_invalid_mode_falls_back_to_unlock(self, tmp_path):
        cfg = tmp_path / "lock-qr.json"
        cfg.write_text(json.dumps({"devices": {"tp": {"mode": "bogus"}}}), encoding="utf-8")
        loaded = qr_surface.load_device_qr_profile(hostname="tp", cfg_path=cfg)
        assert loaded["mode"] == "unlock"


class TestBuildQrUrlWithDevice:
    def test_includes_url_encoded_device_param(self):
        url = qr_surface.build_qr_url(
            "https://tp.tail.ts.net:7681/",
            "tok_1",
            mode="fleet",
            device="tp node",
        )
        assert url == "https://tp.tail.ts.net:7681/lock-qr?t=tok_1&mode=fleet&device=tp%20node"


class TestGenerateQrSvg:
    def test_mocked_qrencode_svg_strips_preamble(self):
        cmds = []

        def ok_run(cmd):
            cmds.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0, stdout='<?xml version="1.0"?><svg viewBox="0 0 10 10"></svg>', stderr="")

        svg = qr_surface.generate_qr_svg("https://pixos.local/hub/", run_fn=ok_run)
        assert svg.startswith("<svg")
        assert cmds == [["qrencode", "-t", "SVG", "-m", "2", "--inline", "https://pixos.local/hub/"]]

    def test_falls_back_without_inline_flag(self):
        cmds = []

        def fallback_run(cmd):
            cmds.append(list(cmd))
            if "--inline" in cmd:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="unknown option --inline")
            return subprocess.CompletedProcess(cmd, 0, stdout="<svg>ok</svg>", stderr="")

        svg = qr_surface.generate_qr_svg("https://pixos.local/hub/", run_fn=fallback_run)
        assert svg == "<svg>ok</svg>"
        assert len(cmds) == 2
        assert "--inline" not in cmds[1]

    def test_raises_runtime_error_when_qrencode_fails(self):
        def bad_run(cmd):
            return subprocess.CompletedProcess(cmd, 2, stdout="", stderr="failed")

        with pytest.raises(RuntimeError, match="qrencode SVG exited with code 2"):
            qr_surface.generate_qr_svg("https://pixos.local/hub/", run_fn=bad_run)


class TestResolveDeviceQrUrls:
    SAMPLE_NODES = [
        {"hostname": "tp", "ip": "100.64.0.1", "lan_ip": "192.168.40.10", "is_self": True, "online": True},
        {"hostname": "lab", "ip": "100.64.0.2", "lan_ip": "192.168.40.20", "is_self": False, "online": True},
    ]

    def test_remote_node_portals_with_and_without_token(self):
        res_hub = qr_surface.resolve_device_qr_urls(
            "lab",
            nodes=self.SAMPLE_NODES,
            portal="hub",
            mode="fleet",
            token="nonce-1",
            local_base_url="https://tp.tail.ts.net:7681",
        )
        assert res_hub["device"] == "lab"
        assert res_hub["is_self"] is False
        assert res_hub["preferred_url"] == "https://tp.tail.ts.net:7681/lock-qr/open?t=nonce-1&next=%2Fhub%2F"
        assert res_hub["urls"]["direct_pwa"] == "http://100.64.0.2:7681/"
        assert res_hub["urls"]["lan_pwa"] == "http://192.168.40.20:7681/"
        assert res_hub["urls"]["bridged_node"] == "https://tp.tail.ts.net:7681/node/lab"

        res_pwa = qr_surface.resolve_device_qr_urls(
            "lab",
            nodes=self.SAMPLE_NODES,
            portal="pwa",
            local_base_url="https://tp.tail.ts.net:7681",
        )
        assert res_pwa["preferred_url"] == "http://100.64.0.2:7681/"

        res_node = qr_surface.resolve_device_qr_urls(
            "lab",
            nodes=self.SAMPLE_NODES,
            portal="node",
            token="nonce-1",
            local_base_url="https://tp.tail.ts.net:7681",
        )
        assert res_node["preferred_url"] == "https://tp.tail.ts.net:7681/lock-qr/open?t=nonce-1&next=%2Fnode%2Flab"

        res_waypipe_no_tok = qr_surface.resolve_device_qr_urls(
            "lab",
            nodes=self.SAMPLE_NODES,
            portal="waypipe",
            local_base_url="https://tp.tail.ts.net:7681",
        )
        assert res_waypipe_no_tok["preferred_url"] == "https://tp.tail.ts.net:7681/tailnet/lab/decentralized/"
        assert res_waypipe_no_tok["urls"]["waypipe_mobile"] == "https://tp.tail.ts.net:7681/tailnet/lab/decentralized/"

        res_waypipe_tok = qr_surface.resolve_device_qr_urls(
            "lab",
            nodes=self.SAMPLE_NODES,
            portal="waypipe",
            token="nonce-1",
            local_base_url="https://tp.tail.ts.net:7681",
        )
        assert res_waypipe_tok["preferred_url"] == (
            "https://tp.tail.ts.net:7681/lock-qr/open?t=nonce-1&next=%2Ftailnet%2Flab%2Fdecentralized%2F"
        )
        assert res_waypipe_tok["urls"]["handoff_waypipe"] == res_waypipe_tok["preferred_url"]

    def test_invalid_portal_raises_value_error(self):
        with pytest.raises(ValueError, match="Invalid QR portal"):
            qr_surface.resolve_device_qr_urls("tp", portal="invalid", local_base_url="http://127.0.0.1:7681")


class TestExecLockQrRefresh:
    def test_exec_lock_refreshes_qr_for_pixelscreenlock(self, monkeypatch):
        from lock import backends

        refresh_calls = []
        monkeypatch.setattr(backends, "get_active_backend", lambda: "pixelscreenlock")
        monkeypatch.setattr(backends, "resolve_backend_command", lambda chosen: ["pixelscreenlock", "--immediate"])
        monkeypatch.setattr(backends.shutil, "which", lambda name: None)
        monkeypatch.setattr(
            backends.subprocess,
            "run",
            lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 0),
        )
        monkeypatch.setattr(
            qr_surface,
            "refresh_lockscreen_qr",
            lambda **kwargs: refresh_calls.append(kwargs) or {"ok": True},
        )

        res = backends.exec_lock(dry_run=False)
        assert res["status"] == "locked"
        assert res["backend"] == "pixelscreenlock"
        assert refresh_calls == [{"write_snippet": True, "reload": False}]
