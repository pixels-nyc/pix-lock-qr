"""Unit tests for web/pwa/lock_portal.py."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

PWA_DIR = Path(__file__).resolve().parents[3] / "web" / "pwa"
if str(PWA_DIR) not in sys.path:
    sys.path.insert(0, str(PWA_DIR))

import lock_portal  # noqa: E402


class FakeAuthMod:
    """In-memory stub for lock.mobile_auth."""

    def __init__(self, *, bt_connected: bool = True, bt_present: bool = True, passkeys=None):
        self.challenges = {"valid-nonce": {"mode": "unlock", "used": False}}
        self.bt_connected = bt_connected
        self.bt_present = bt_present
        self.passkeys = list(passkeys or [{"id": "cred-1", "label": "iPhone"}])
        self.unlock_calls = 0
        self.verify_result = (True, "verified")
        self.registered = []

    def validate_qr_challenge(self, nonce: str):
        ch = self.challenges.get(nonce)
        if ch and not ch["used"]:
            return dict(ch)
        return None

    def consume_qr_challenge(self, nonce: str):
        ch = self.challenges.get(nonce)
        if ch and not ch["used"]:
            ch["used"] = True
            return dict(ch)
        return None

    def check_bt_keyring_present(self):
        return {
            "present": self.bt_present,
            "connected": self.bt_connected,
            "device": "iPhone" if self.bt_present else None,
            "mac": "AA:BB:CC:DD:EE:FF" if self.bt_present else None,
            "rssi": -52 if self.bt_connected else None,
            "trusted_count": 1 if self.bt_present else 0,
        }

    def load_passkeys(self):
        return list(self.passkeys)

    def begin_passkey_authentication(self, rp_id: str):
        return {
            "challenge": "auth-challenge-b64u",
            "rpId": rp_id,
            "allowCredentials": [{"type": "public-key", "id": "cred-1"}],
        }

    def verify_passkey_assertion(
        self,
        cred_id: str,
        client_data_b64: str,
        authenticator_data_b64: str,
        signature_b64: str,
        expected_challenge: str,
        expected_rp_id: str,
    ):
        return self.verify_result

    def begin_passkey_registration(self, rp_id: str, user_name: str = "super"):
        return {
            "challenge": "reg-challenge-b64u",
            "rp": {"id": rp_id, "name": "PiX OS"},
            "user": {"id": "c3VwZXI", "name": user_name},
        }

    def finish_passkey_registration(self, cred_id: str, public_key: str, label: str = "Phone", sign_count: int = 0):
        entry = {"id": cred_id, "public_key": public_key, "label": label, "sign_count": sign_count}
        self.passkeys.append(entry)
        self.registered.append(entry)
        return entry

    def unlock_pixelscreenlock_via_token(self):
        self.unlock_calls += 1
        return {"ok": True, "unlocked": True}

    def issue_qr_challenge(self, mode: str = "unlock"):
        nonce = "renewed-nonce"
        ch = {"nonce": nonce, "mode": mode, "used": False, "expires_at": 9999999999.0}
        self.challenges[nonce] = ch
        return dict(ch)


def _make_run_fn(responses: dict[tuple[str, ...], tuple[int, str, str]]):
    calls = []

    def _run(cmd, capture_output=True, text=True, timeout=3):
        calls.append(list(cmd))
        key = tuple(cmd)
        rc, out, err = responses.get(key, (0, "", ""))
        return subprocess.CompletedProcess(cmd, rc, stdout=out, stderr=err)

    return _run, calls


def test_get_media_status_playing_and_muted():
    run_fn, _ = _make_run_fn({
        ("playerctl", "metadata", "--format", "{{status}}\t{{artist}}\t{{title}}"): (
            0,
            "Playing\tDaft Punk\tVoyager\n",
            "",
        ),
        ("wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"): (
            0,
            "Volume: 0.45 [MUTED]\n",
            "",
        ),
    })
    media = lock_portal.get_media_status(run_fn=run_fn)
    assert media["status"] == "Playing"
    assert media["playing"] is True
    assert media["artist"] == "Daft Punk"
    assert media["title"] == "Voyager"
    assert media["volume"] == 0.45
    assert media["volume_pct"] == 45
    assert media["muted"] is True


def test_get_media_status_fallback_when_commands_fail():
    def _failing_run(*args, **kwargs):
        raise FileNotFoundError("playerctl missing")

    media = lock_portal.get_media_status(run_fn=_failing_run)
    assert media == {
        "status": "Stopped",
        "artist": "",
        "title": "",
        "playing": False,
        "volume": None,
        "volume_pct": None,
        "muted": False,
    }


@pytest.mark.parametrize(
    "action,expected_cmd",
    [
        ("play-pause", ["playerctl", "play-pause"]),
        ("next", ["playerctl", "next"]),
        ("previous", ["playerctl", "previous"]),
        ("vol-up", ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "5%+"]),
        ("vol-down", ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "5%-"]),
        ("mute", ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"]),
    ],
)
def test_control_media_supported_actions(action, expected_cmd):
    run_fn, calls = _make_run_fn({
        tuple(expected_cmd): (0, "", ""),
        ("wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"): (0, "Volume: 0.60\n", ""),
    })
    res = lock_portal.control_media(action, run_fn=run_fn)
    assert res["ok"] is True
    assert res["action"] == action
    assert calls[0] == expected_cmd
    assert res["media"]["volume_pct"] == 60


def test_control_media_unsupported_action():
    run_fn, calls = _make_run_fn({})
    res = lock_portal.control_media("eject", run_fn=run_fn)
    assert res["ok"] is False
    assert "unsupported" in res["error"]


def test_list_tmux_sessions():
    run_fn, _ = _make_run_fn({
        ("tmux", "list-sessions", "-F", "#{session_name}\t#{session_windows}\t#{session_attached}"): (
            0,
            "main\t3\t1\nagent-1\t1\t0\n",
            "",
        ),
    })
    sessions = lock_portal.list_tmux_sessions(run_fn=run_fn)
    assert sessions == [
        {"name": "main", "windows": 3, "attached": True},
        {"name": "agent-1", "windows": 1, "attached": False},
    ]


def test_non_matching_routes_return_none():
    auth = FakeAuthMod()
    assert lock_portal.handle_get("/", {}, auth_mod=auth) is None
    assert lock_portal.handle_get("/api/tmux/sessions", {}, auth_mod=auth) is None
    assert lock_portal.handle_post("/api/clipboard", {}, auth_mod=auth) is None


def test_get_lock_qr_html():
    res = lock_portal.handle_get("/lock-qr", {})
    assert res is not None
    status, ctype, body = res
    assert status == 200
    assert ctype == "text/html; charset=utf-8"
    text = body.decode("utf-8")
    assert "Unlock with Passkey" in text
    assert "Bluetooth Keyring Confirm Unlock" in text
    assert "Open in SysControl PWA" in text


def test_lock_portal_ios_safari_webauthn_and_touch_fixes():
    res = lock_portal.handle_get("/lock-qr", {})
    assert res is not None
    _, _, body = res
    text = body.decode("utf-8")
    # Explicit button types and iOS fast-tap handling
    assert 'id="btn-passkey-unlock" type="button"' in text
    assert 'id="btn-bt-unlock" type="button"' in text
    assert 'id="btn-passkey-register" type="button"' in text
    assert "touch-action: manipulation;" in text
    # Inline unlock feedback banner
    assert 'id="unlock-feedback"' in text
    # Prefetched WebAuthn options so Safari keeps transient user activation
    assert "prefetchedAuthOpts" in text
    assert "prefetchedRegOpts" in text
    assert "prefetchPasskeyOptions" in text
    assert "rp_id: window.location.hostname" in text
    assert 'credentials: "same-origin"' in text
    assert "parseJsonSafe" in text


def test_get_state_valid_and_expired_nonce():
    auth = FakeAuthMod()
    run_fn, _ = _make_run_fn({
        ("tmux", "list-sessions", "-F", "#{session_name}\t#{session_windows}\t#{session_attached}"): (
            0,
            "dev\t2\t1\n",
            "",
        ),
    })
    status, _, body = lock_portal.handle_get(
        "/api/lock-qr/state",
        {"t": ["valid-nonce"]},
        auth_mod=auth,
        run_fn=run_fn,
    )
    assert status == 200
    data = json.loads(body)
    assert data["ok"] is True
    assert data["nonce_valid"] is True
    assert data["mode"] == "unlock"
    assert data["bt_keyring"]["connected"] is True
    assert data["passkey_count"] == 1
    assert data["tmux_sessions"] == [{"name": "dev", "windows": 2, "attached": True}]
    assert data["syscontrol_url"] == "/"

    status2, _, body2 = lock_portal.handle_get(
        "/api/lock-qr/state",
        {"t": ["expired-nonce"]},
        auth_mod=auth,
        run_fn=run_fn,
    )
    assert status2 == 200
    data2 = json.loads(body2)
    assert data2["nonce_valid"] is False


def test_get_tmux_sessions_requires_valid_nonce():
    auth = FakeAuthMod()
    run_fn, _ = _make_run_fn({
        ("tmux", "list-sessions", "-F", "#{session_name}\t#{session_windows}\t#{session_attached}"): (
            0,
            "work\t4\t0\n",
            "",
        ),
    })
    status, _, body = lock_portal.handle_get(
        "/api/lock-qr/tmux-sessions",
        {"t": ["valid-nonce"]},
        auth_mod=auth,
        run_fn=run_fn,
    )
    assert status == 200
    assert json.loads(body)["sessions"] == [{"name": "work", "windows": 4, "attached": False}]

    status_err, _, _ = lock_portal.handle_get(
        "/api/lock-qr/tmux-sessions",
        {"t": ["bad-nonce"]},
        auth_mod=auth,
        run_fn=run_fn,
    )
    assert status_err == 403


def test_post_confirm_unlock_bt_connected_and_single_use_replay():
    auth = FakeAuthMod(bt_connected=True, bt_present=True)
    status, _, body = lock_portal.handle_post(
        "/api/lock-qr/confirm-unlock",
        {"t": "valid-nonce"},
        auth_mod=auth,
    )
    assert status == 200
    data = json.loads(body)
    assert data["ok"] is True
    assert data["unlocked"] is True
    assert auth.unlock_calls == 1

    # Replay must fail with 403
    status2, _, _ = lock_portal.handle_post(
        "/api/lock-qr/confirm-unlock",
        {"t": "valid-nonce"},
        auth_mod=auth,
    )
    assert status2 == 403
    assert auth.unlock_calls == 1


def test_post_confirm_unlock_bt_not_connected_vs_force_confirm():
    auth = FakeAuthMod(bt_connected=False, bt_present=True)
    status, _, _ = lock_portal.handle_post(
        "/api/lock-qr/confirm-unlock",
        {"t": "valid-nonce"},
        auth_mod=auth,
    )
    assert status == 403
    assert auth.unlock_calls == 0

    # Nonce was NOT consumed on BT failure, so force_confirm succeeds when BT is trusted/present
    status2, _, body2 = lock_portal.handle_post(
        "/api/lock-qr/confirm-unlock",
        {"t": "valid-nonce", "force_confirm": True},
        auth_mod=auth,
    )
    assert status2 == 200
    assert json.loads(body2)["unlocked"] is True
    assert auth.unlock_calls == 1


def test_post_passkey_begin_and_verify():
    auth = FakeAuthMod()
    status, _, body = lock_portal.handle_post(
        "/api/lock-qr/passkey/begin",
        {"t": "valid-nonce"},
        headers={"Host": "pix.tailnet.ts.net:7681"},
        auth_mod=auth,
    )
    assert status == 200
    opts = json.loads(body)["options"]
    assert opts["rpId"] == "pix.tailnet.ts.net"

    # Failed verification does not unlock and returns 403
    auth.verify_result = (False, "bad signature")
    status_bad, _, _ = lock_portal.handle_post(
        "/api/lock-qr/passkey/verify",
        {
            "t": "valid-nonce",
            "cred_id": "cred-1",
            "client_data_b64": "cd",
            "authenticator_data_b64": "ad",
            "signature_b64": "sig",
            "expected_challenge": "auth-challenge-b64u",
        },
        headers={"Host": "pix.tailnet.ts.net:7681"},
        auth_mod=auth,
    )
    assert status_bad == 403
    assert auth.unlock_calls == 0

    # Valid verification unlocks and consumes nonce
    auth.verify_result = (True, "ok")
    status_ok, _, body_ok = lock_portal.handle_post(
        "/api/lock-qr/passkey/verify",
        {
            "t": "valid-nonce",
            "cred_id": "cred-1",
            "client_data_b64": "cd",
            "authenticator_data_b64": "ad",
            "signature_b64": "sig",
            "expected_challenge": "auth-challenge-b64u",
        },
        headers={"Host": "pix.tailnet.ts.net:7681"},
        auth_mod=auth,
    )
    assert status_ok == 200
    assert json.loads(body_ok)["unlocked"] is True
    assert auth.unlock_calls == 1


def test_post_passkey_register_begin_and_finish():
    auth = FakeAuthMod()
    status, _, body = lock_portal.handle_post(
        "/api/lock-qr/passkey/register/begin",
        {"t": "valid-nonce", "user_name": "super"},
        headers={"Host": "localhost:7681"},
        auth_mod=auth,
    )
    assert status == 200
    assert json.loads(body)["options"]["rp"]["id"] == "localhost"

    status_fin, _, body_fin = lock_portal.handle_post(
        "/api/lock-qr/passkey/register/finish",
        {"t": "valid-nonce", "cred_id": "new-cred", "public_key": "pub-b64", "label": "Pixel 9"},
        auth_mod=auth,
    )
    assert status_fin == 200
    assert json.loads(body_fin)["credential"]["id"] == "new-cred"
    assert len(auth.registered) == 1


def test_post_media_does_not_consume_nonce():
    auth = FakeAuthMod()
    run_fn, calls = _make_run_fn({
        ("playerctl", "play-pause"): (0, "", ""),
        ("playerctl", "next"): (0, "", ""),
    })
    s1, _, b1 = lock_portal.handle_post(
        "/api/lock-qr/media",
        {"t": "valid-nonce", "action": "play-pause"},
        auth_mod=auth,
        run_fn=run_fn,
    )
    s2, _, b2 = lock_portal.handle_post(
        "/api/lock-qr/media",
        {"t": "valid-nonce", "action": "next"},
        auth_mod=auth,
        run_fn=run_fn,
    )
    assert s1 == 200 and json.loads(b1)["ok"] is True
    assert s2 == 200 and json.loads(b2)["ok"] is True
    assert auth.validate_qr_challenge("valid-nonce") is not None



class FakePowerMod:
    """In-memory stub for lock.power_state."""

    def __init__(self):
        self.thaw_calls = 0
        self.soft_suspend_calls = 0
        self.discover_calls = 0
        self.wake_calls = []

    def get_power_state(self, run_fn=None):
        return {
            "hostname": "tp",
            "locked": True,
            "soft_suspended": True,
            "frozen_cgroups": ["agent-1.scope"],
            "frozen_count": 1,
            "tmux_sockets": [{"socket": "default", "sessions": ["main"], "count": 1}],
        }

    def list_fleet_power_nodes(self, run_fn=None):
        return [
            {"hostname": "tp", "ip": "100.64.0.1", "online": True, "is_self": True, "mac": None, "wol_capable": False},
            {"hostname": "lab", "ip": "100.64.0.3", "online": False, "is_self": False, "mac": "AA:BB:CC:DD:EE:03", "wol_capable": True},
        ]

    def thaw_system(self, **kwargs):
        self.thaw_calls += 1
        return {"ok": True, "thawed_count": 1, "thawed_ids": ["agent-1.scope"]}

    def soft_suspend(self, **kwargs):
        self.soft_suspend_calls += 1
        return {"ok": True, "soft_suspended": True, "frozen_count": 1}

    def wake_fleet_node(self, node, **kwargs):
        self.wake_calls.append(("node", node, kwargs))
        return {"node": node, "action": "wol", "ok": True, "watching": bool(kwargs.get("watch", True))}

    def discover_fleet_macs(self, run_fn=None):
        self.discover_calls += 1
        return {
            "ok": True,
            "discovered": 2,
            "updated": 1,
            "nodes": [
                {"hostname": "tp", "ip": "100.64.0.1", "lan_ip": "192.168.40.10", "lan_subnet": "192.168.40.0/24", "mac": "AA:BB:CC:DD:EE:01", "wol_capable": True, "wol_hw_status": "enabled", "online": True, "is_self": True},
                {"hostname": "lab", "ip": "100.64.0.3", "lan_ip": "192.168.40.20", "lan_subnet": "192.168.40.0/24", "mac": "AA:BB:CC:DD:EE:03", "wol_capable": True, "wol_hw_status": "enabled", "online": False, "is_self": False},
            ],
        }

    def wake_all_fleet(self, **kwargs):
        self.wake_calls.append(("all", None))
        return {"ok": True, "total": 2, "woken": 2, "results": []}


def test_get_fleet_and_post_thaw_soft_suspend_wake():
    auth = FakeAuthMod()
    power = FakePowerMod()

    # Expired/missing nonce is rejected
    s_bad, _, _ = lock_portal.handle_get("/api/lock-qr/fleet", {"t": ["bad"]}, auth_mod=auth, power_mod=power)
    assert s_bad == 403

    # Valid nonce returns power + fleet nodes
    s_ok, _, b_ok = lock_portal.handle_get("/api/lock-qr/fleet", {"t": ["valid-nonce"]}, auth_mod=auth, power_mod=power)
    assert s_ok == 200
    data = json.loads(b_ok)
    assert data["power"]["soft_suspended"] is True
    assert len(data["nodes"]) == 2

    # Thaw, soft-suspend, and fleet wake endpoints
    s_thaw, _, b_thaw = lock_portal.handle_post("/api/lock-qr/thaw", {"t": "valid-nonce"}, auth_mod=auth, power_mod=power)
    assert s_thaw == 200 and json.loads(b_thaw)["thawed_count"] == 1
    assert power.thaw_calls == 1

    s_ss, _, b_ss = lock_portal.handle_post("/api/lock-qr/soft-suspend", {"t": "valid-nonce"}, auth_mod=auth, power_mod=power)
    assert s_ss == 200 and json.loads(b_ss)["soft_suspended"] is True
    assert power.soft_suspend_calls == 1

    s_wake, _, b_wake = lock_portal.handle_post("/api/lock-qr/fleet/wake", {"t": "valid-nonce", "node": "lab"}, auth_mod=auth, power_mod=power)
    assert s_wake == 200 and json.loads(b_wake)["action"] == "wol"

    s_all, _, b_all = lock_portal.handle_post("/api/lock-qr/fleet/wake", {"t": "valid-nonce", "all": True}, auth_mod=auth, power_mod=power)
    assert s_all == 200 and json.loads(b_all)["woken"] == 2


def test_post_fleet_discover_and_wake_relay_watch():
    auth = FakeAuthMod()
    power = FakePowerMod()

    # Invalid/missing nonce rejected on discover
    s_bad, _, _ = lock_portal.handle_post("/api/lock-qr/fleet/discover", {"t": "bad"}, auth_mod=auth, power_mod=power)
    assert s_bad == 403
    assert power.discover_calls == 0

    # Valid nonce runs discover_fleet_macs
    s_ok, _, b_ok = lock_portal.handle_post("/api/lock-qr/fleet/discover", {"t": "valid-nonce"}, auth_mod=auth, power_mod=power)
    assert s_ok == 200
    d_ok = json.loads(b_ok)
    assert d_ok["ok"] is True
    assert d_ok["discovered"] == 2
    assert d_ok["updated"] == 1
    assert power.discover_calls == 1

    # Default relay_hop=False, watch=True forwarded to wake_fleet_node
    s_w1, _, b_w1 = lock_portal.handle_post("/api/lock-qr/fleet/wake", {"t": "valid-nonce", "node": "lab"}, auth_mod=auth, power_mod=power)
    assert s_w1 == 200
    assert json.loads(b_w1)["watching"] is True
    assert power.wake_calls[-1][0] == "node"
    assert power.wake_calls[-1][1] == "lab"
    assert power.wake_calls[-1][2]["relay_hop"] is False
    assert power.wake_calls[-1][2]["watch"] is True

    # Explicit relay_hop=True, watch=False forwarded to wake_fleet_node
    s_w2, _, b_w2 = lock_portal.handle_post(
        "/api/lock-qr/fleet/wake",
        {"t": "valid-nonce", "node": "lab", "relay_hop": True, "watch": False},
        auth_mod=auth,
        power_mod=power,
    )
    assert s_w2 == 200
    assert json.loads(b_w2)["watching"] is False
    assert power.wake_calls[-1][2]["relay_hop"] is True
    assert power.wake_calls[-1][2]["watch"] is False


def test_get_state_includes_parallel_fields_portals_tmux_sockets_and_ttl():
    auth = FakeAuthMod()
    auth.challenges["valid-nonce"]["expires_at"] = 9999999999
    power = FakePowerMod()
    run_fn, _ = _make_run_fn({
        ("tmux", "list-sessions", "-F", "#{session_name}\t#{session_windows}\t#{session_attached}"): (
            0,
            "main\t2\t1\n",
            "",
        ),
        ("tmux", "-L", "aaa", "list-sessions", "-F", "#{session_name}\t#{session_windows}\t#{session_attached}"): (
            0,
            "swarm\t1\t0\n",
            "",
        ),
    })

    status, _, body = lock_portal.handle_get(
        "/api/lock-qr/state",
        {"t": ["valid-nonce"]},
        auth_mod=auth,
        run_fn=run_fn,
        power_mod=power,
    )
    assert status == 200
    data = json.loads(body)
    assert data["ok"] is True
    assert data["hub_url"] == "/hub/"
    assert isinstance(data["device"], str) and data["device"]
    assert data["expires_at"] == 9999999999
    assert isinstance(data["ttl_remaining"], (int, float)) and data["ttl_remaining"] > 0
    assert "core" in data["portals"] and "services" in data["portals"]
    assert {"socket": "default", "name": "main", "windows": 2, "attached": True} in data["tmux_all_sockets"]
    assert {"socket": "aaa", "name": "swarm", "windows": 1, "attached": False} in data["tmux_all_sockets"]


def test_get_device_qr_portals_and_post_handoff(monkeypatch):
    auth = FakeAuthMod()
    power = FakePowerMod()

    # /api/lock-qr/portals
    s_bad_p, _, _ = lock_portal.handle_get("/api/lock-qr/portals", {"t": ["bad"]}, auth_mod=auth)
    assert s_bad_p == 403
    s_ok_p, _, b_ok_p = lock_portal.handle_get("/api/lock-qr/portals", {"t": ["valid-nonce"]}, auth_mod=auth)
    assert s_ok_p == 200
    portals_data = json.loads(b_ok_p)
    assert portals_data["ok"] is True
    assert any(p["path"] == "/hub/" for p in portals_data["portals"]["core"])

    # /api/lock-qr/device-qr
    s_bad_qr, _, _ = lock_portal.handle_get("/api/lock-qr/device-qr", {"t": ["bad"]}, auth_mod=auth)
    assert s_bad_qr == 403

    fake_qr_mod = SimpleNamespace(
        resolve_device_qr_urls=lambda device, **kw: {
            "device": device,
            "portal": kw.get("portal"),
            "preferred_url": f"https://tp.tail.ts.net:7681/lock-qr/open?t={kw.get('token')}&next=%2Fhub%2F",
            "urls": {"lock_qr": "https://tp.tail.ts.net:7681/lock-qr"},
        },
        generate_qr_svg=lambda url, run_fn=None: "<svg>mock</svg>",
    )
    monkeypatch.setattr(lock_portal, "_default_qr_surface", fake_qr_mod)

    s_qr, _, b_qr = lock_portal.handle_get(
        "/api/lock-qr/device-qr",
        {"t": ["valid-nonce"], "device": ["lab"], "portal": ["hub"]},
        auth_mod=auth,
        power_mod=power,
    )
    assert s_qr == 200
    qr_data = json.loads(b_qr)
    assert qr_data["ok"] is True
    assert qr_data["device"] == "lab"
    assert qr_data["svg"] == "<svg>mock</svg>"
    assert "preferred_url" in qr_data

    # /api/lock-qr/handoff
    s_bad_h, _, _ = lock_portal.handle_post("/api/lock-qr/handoff", {"t": "bad"}, auth_mod=auth)
    assert s_bad_h == 403

    s_inv_h, _, _ = lock_portal.handle_post(
        "/api/lock-qr/handoff",
        {"t": "valid-nonce", "next": "//evil.example"},
        auth_mod=auth,
    )
    assert s_inv_h == 400

    s_ok_h, _, b_ok_h = lock_portal.handle_post(
        "/api/lock-qr/handoff",
        {"t": "valid-nonce", "next": "/hub/"},
        auth_mod=auth,
    )
    assert s_ok_h == 200
    assert json.loads(b_ok_h)["handoff_url"] == "/lock-qr/open?t=valid-nonce&next=%2Fhub%2F"


def test_lock_portal_html_includes_portals_qr_modal_and_handoff_elements():
    res = lock_portal.handle_get("/lock-qr", {})
    assert res is not None
    _, _, body = res
    text = body.decode("utf-8")
    for needle in (
        'id="tab-portals"',
        'id="portal-search"',
        'id="fleet-search"',
        'id="qr-modal"',
        'id="toast-stack"',
        'id="btn-discover-fleet"',
        "handoffUrl",
        "tmux_all_sockets",
    ):
        assert needle in text


def test_get_state_auth_reason_session_trusted_and_can_renew(monkeypatch):
    auth = FakeAuthMod()
    run_fn, _ = _make_run_fn({})
    fake_hub = SimpleNamespace(
        resolve_tenant_by_token=lambda tok: {"id": "t1"} if tok == "good-hub-tok" else None
    )
    monkeypatch.setattr(lock_portal, "_default_local_hub", fake_hub)

    # 1. Valid QR nonce -> auth_reason="qr", can_renew=True
    s_qr, _, b_qr = lock_portal.handle_get(
        "/api/lock-qr/state", {"t": ["valid-nonce"]}, auth_mod=auth, run_fn=run_fn
    )
    assert s_qr == 200
    d_qr = json.loads(b_qr)
    assert d_qr["auth_reason"] == "qr"
    assert d_qr["session_trusted"] is False
    assert d_qr["can_renew"] is True

    # 2. Missing nonce without hub cookie -> auth_reason="missing", can_renew=False
    s_miss, _, b_miss = lock_portal.handle_get(
        "/api/lock-qr/state", {}, auth_mod=auth, run_fn=run_fn
    )
    assert s_miss == 200
    d_miss = json.loads(b_miss)
    assert d_miss["auth_reason"] == "missing"
    assert d_miss["session_trusted"] is False
    assert d_miss["can_renew"] is False

    # 3. Expired/unknown nonce with trusted hub cookie -> auth_reason="expired", session_trusted=True, can_renew=True
    s_exp, _, b_exp = lock_portal.handle_get(
        "/api/lock-qr/state",
        {"t": ["expired-nonce"]},
        headers={"Cookie": "pixos_hub_token=good-hub-tok"},
        auth_mod=auth,
        run_fn=run_fn,
    )
    assert s_exp == 200
    d_exp = json.loads(b_exp)
    assert d_exp["auth_reason"] == "expired"
    assert d_exp["session_trusted"] is True
    assert d_exp["can_renew"] is True


def test_post_session_renew_nonce_hub_cookie_hub_token_and_403(monkeypatch):
    auth = FakeAuthMod()
    fake_hub = SimpleNamespace(
        resolve_tenant_by_token=lambda tok: {"id": "t1"} if tok == "good-hub-tok" else None
    )
    monkeypatch.setattr(lock_portal, "_default_local_hub", fake_hub)

    # 1. Valid nonce -> renewed_via="nonce"
    s1, _, b1 = lock_portal.handle_post(
        "/api/lock-qr/session/renew",
        {"t": "valid-nonce", "mode": "media"},
        auth_mod=auth,
    )
    assert s1 == 200
    d1 = json.loads(b1)
    assert d1["ok"] is True
    assert d1["renewed_via"] == "nonce"
    assert d1["nonce"] == "renewed-nonce"
    assert d1["mode"] == "media"

    # 2. Trusted hub_token -> renewed_via="hub_token"
    s2, _, b2 = lock_portal.handle_post(
        "/api/lock-qr/session/renew",
        {"hub_token": "good-hub-tok", "mode": "unlock"},
        auth_mod=auth,
    )
    assert s2 == 200
    d2 = json.loads(b2)
    assert d2["ok"] is True
    assert d2["renewed_via"] == "hub_token"

    # 3. Trusted hub cookie -> renewed_via="hub_cookie"
    s3, _, b3 = lock_portal.handle_post(
        "/api/lock-qr/session/renew",
        {"mode": "tmux"},
        headers={"Cookie": "pixos_hub_token=good-hub-tok"},
        auth_mod=auth,
    )
    assert s3 == 200
    d3 = json.loads(b3)
    assert d3["ok"] is True
    assert d3["renewed_via"] == "hub_cookie"

    # 4. Neither valid -> 403 JSON
    s4, _, b4 = lock_portal.handle_post(
        "/api/lock-qr/session/renew",
        {"t": "bad-nonce", "hub_token": "wrong"},
        headers={"Cookie": "pixos_hub_token=wrong"},
        auth_mod=auth,
    )
    assert s4 == 403
    assert json.loads(b4)["ok"] is False


def test_lock_portal_html_contains_ux_recovery_and_refresh_markers():
    res = lock_portal.handle_get("/lock-qr", {})
    assert res is not None
    _, _, body = res
    text = body.decode("utf-8")
    for needle in (
        'id="qr-recovery-card"',
        'id="btn-header-refresh"',
        'id="media-vol-bar"',
        "visibilitychange",
        "pixos_lock_qr_session",
        "/api/lock-qr/session/renew",
        "waypipe-launcher-card",
        'data-qr-portal="waypipe"',
    ):
        assert needle in text


def test_waypipe_endpoints_status_launch_and_stop():
    auth = FakeAuthMod()
    http_calls = []
    thaw_calls = []

    def fake_http(method, url, payload=None):
        http_calls.append((method, url, payload))
        if url == "http://127.0.0.1:7690/api/waypipe/sessions":
            return {"ok": True, "sessions": [{"id": "wp-phone-1", "command": "firefox", "token": "tok-123"}]}
        if url == "http://127.0.0.1:7683/api/waypipe/sessions":
            return {"ok": True, "sessions": [{"id": "wp-desk-1", "command": "alacritty"}]}
        if url == "http://127.0.0.1:7683/api/waypipe/apps":
            return {"ok": True, "apps": ["firefox", "alacritty", "code"]}
        if url == "http://127.0.0.1:7690/api/waypipe/launch":
            return {"ok": True, "session_id": "wp-1", "token": "tok-launch"}
        if url in (
            "http://127.0.0.1:7683/api/waypipe/launch",
            "http://127.0.0.1:7690/api/waypipe/stop",
            "http://127.0.0.1:7683/api/waypipe/terminate",
        ):
            return {"ok": True, "session_id": "wp-1"}
        return {"ok": False, "error": f"unexpected {url}"}

    fake_power = SimpleNamespace(
        thaw_system=lambda **kw: thaw_calls.append(kw) or {"ok": True}
    )

    # 1. GET /api/lock-qr/waypipe (403 without nonce, 200 with valid nonce)
    s_unauth, _, _ = lock_portal.handle_get("/api/lock-qr/waypipe", {}, auth_mod=auth, http_fn=fake_http)
    assert s_unauth == 403

    s_get, _, b_get = lock_portal.handle_get(
        "/api/lock-qr/waypipe", {"t": ["valid-nonce"]}, auth_mod=auth, http_fn=fake_http
    )
    assert s_get == 200
    d_get = json.loads(b_get)
    assert d_get["ok"] is True
    assert d_get["phone_sessions"][0]["id"] == "wp-phone-1"
    assert d_get["phone_sessions"][0]["command"] == "firefox"
    assert d_get["phone_sessions"][0]["stream_url"].endswith("/decentralized/vnc?token=tok-123&kind=waypipe")
    assert d_get["desktop_sessions"][0]["id"] == "wp-desk-1"
    assert d_get["desktop_sessions"][0]["command"] == "alacritty"
    assert d_get["desktop_sessions"][0]["stream_url"].endswith("/7683/")
    assert d_get["stream_path"].endswith("/decentralized/#waypipe")
    assert d_get["apps"] == ["firefox", "alacritty", "code"]

    # 2. POST /api/lock-qr/waypipe/launch target="phone" -> no thaw
    s_phone, _, b_phone = lock_portal.handle_post(
        "/api/lock-qr/waypipe/launch",
        {"t": "valid-nonce", "command": "firefox", "host": "tp", "target": "phone", "width": 1280, "height": 720},
        auth_mod=auth,
        power_mod=fake_power,
        http_fn=fake_http,
    )
    assert s_phone == 200
    d_phone = json.loads(b_phone)
    assert d_phone["ok"] is True
    assert d_phone["target"] == "phone"
    assert d_phone["thawed"] is False
    assert d_phone["token"] == "tok-launch"
    assert d_phone["stream_path"].endswith("/decentralized/vnc?token=tok-launch&kind=waypipe")
    assert thaw_calls == []
    assert ("POST", "http://127.0.0.1:7690/api/waypipe/launch", {"host": "tp", "command": "firefox", "width": 1280, "height": 720}) in http_calls

    # 3. POST /api/lock-qr/waypipe/launch target="desktop" -> auto-thaw (unlock=False)
    s_desk, _, b_desk = lock_portal.handle_post(
        "/api/lock-qr/waypipe/launch",
        {"t": "valid-nonce", "command": "alacritty", "host": "lab", "target": "desktop", "audio": True},
        auth_mod=auth,
        power_mod=fake_power,
        http_fn=fake_http,
    )
    assert s_desk == 200
    d_desk = json.loads(b_desk)
    assert d_desk["ok"] is True
    assert d_desk["target"] == "desktop"
    assert d_desk["thawed"] is True
    assert len(thaw_calls) == 1
    assert thaw_calls[0]["unlock"] is False
    assert ("POST", "http://127.0.0.1:7683/api/waypipe/launch", {"host": "lab", "command": "alacritty", "video": True, "audio": True}) in http_calls

    # 4. POST /api/lock-qr/waypipe/stop
    s_stop_p, _, b_stop_p = lock_portal.handle_post(
        "/api/lock-qr/waypipe/stop",
        {"t": "valid-nonce", "session_id": "wp-phone-1", "target": "phone"},
        auth_mod=auth,
        http_fn=fake_http,
    )
    assert s_stop_p == 200
    assert json.loads(b_stop_p)["ok"] is True
    assert ("POST", "http://127.0.0.1:7690/api/waypipe/stop", {"session_id": "wp-phone-1"}) in http_calls

    s_stop_d, _, b_stop_d = lock_portal.handle_post(
        "/api/lock-qr/waypipe/stop",
        {"t": "valid-nonce", "session_id": "wp-desk-1", "target": "desktop"},
        auth_mod=auth,
        http_fn=fake_http,
    )
    assert s_stop_d == 200
    assert json.loads(b_stop_d)["ok"] is True
    assert ("POST", "http://127.0.0.1:7683/api/waypipe/terminate", {"session_id": "wp-desk-1"}) in http_calls


def test_unlock_confirm_and_passkey_return_next_nonce_for_waypipe():
    def fake_http(method, url, payload=None):
        if url == "http://127.0.0.1:7690/api/waypipe/sessions":
            return {"ok": True, "sessions": []}
        if url == "http://127.0.0.1:7683/api/waypipe/sessions":
            return {"ok": True, "sessions": []}
        if url == "http://127.0.0.1:7683/api/waypipe/apps":
            return {"ok": True, "apps": ["firefox"]}
        if url == "http://127.0.0.1:7690/api/waypipe/launch":
            return {"ok": True, "session_id": "wp-1"}
        return {"ok": False, "error": f"unexpected {url}"}

    # 1. BT confirm-unlock consumes original nonce, returns next_nonce, and next_nonce works for waypipe
    auth = FakeAuthMod(bt_connected=True, bt_present=True)
    s_bt, _, b_bt = lock_portal.handle_post(
        "/api/lock-qr/confirm-unlock",
        {"t": "valid-nonce"},
        auth_mod=auth,
    )
    assert s_bt == 200
    d_bt = json.loads(b_bt)
    assert d_bt["unlocked"] is True
    next_nonce = d_bt.get("next_nonce")
    assert next_nonce and next_nonce != "valid-nonce"

    # Replay of original nonce must still return 403
    s_replay, _, _ = lock_portal.handle_post(
        "/api/lock-qr/confirm-unlock",
        {"t": "valid-nonce"},
        auth_mod=auth,
    )
    assert s_replay == 403

    # Original consumed nonce fails on waypipe GET, next_nonce succeeds on GET and launch
    s_old_wp, _, _ = lock_portal.handle_get(
        "/api/lock-qr/waypipe", {"t": ["valid-nonce"]}, auth_mod=auth, http_fn=fake_http
    )
    assert s_old_wp == 403

    s_new_wp, _, b_new_wp = lock_portal.handle_get(
        "/api/lock-qr/waypipe", {"t": [next_nonce]}, auth_mod=auth, http_fn=fake_http
    )
    assert s_new_wp == 200
    assert json.loads(b_new_wp)["ok"] is True

    s_new_launch, _, b_new_launch = lock_portal.handle_post(
        "/api/lock-qr/waypipe/launch",
        {"t": next_nonce, "command": "firefox", "host": "tp", "target": "phone"},
        auth_mod=auth,
        http_fn=fake_http,
    )
    assert s_new_launch == 200
    assert json.loads(b_new_launch)["ok"] is True

    # 2. passkey/verify consumes original nonce, returns next_nonce, and next_nonce works for waypipe
    auth2 = FakeAuthMod()
    s_pk, _, b_pk = lock_portal.handle_post(
        "/api/lock-qr/passkey/verify",
        {
            "t": "valid-nonce",
            "cred_id": "cred-1",
            "client_data_b64": "cd",
            "authenticator_data_b64": "ad",
            "signature_b64": "sig",
            "expected_challenge": "auth-challenge-b64u",
        },
        headers={"Host": "pix.tailnet.ts.net:7681"},
        auth_mod=auth2,
    )
    assert s_pk == 200
    d_pk = json.loads(b_pk)
    assert d_pk["unlocked"] is True
    pk_next = d_pk.get("next_nonce")
    assert pk_next and pk_next != "valid-nonce"

    s_pk_replay, _, _ = lock_portal.handle_post(
        "/api/lock-qr/passkey/verify",
        {
            "t": "valid-nonce",
            "cred_id": "cred-1",
            "client_data_b64": "cd",
            "authenticator_data_b64": "ad",
            "signature_b64": "sig",
            "expected_challenge": "auth-challenge-b64u",
        },
        headers={"Host": "pix.tailnet.ts.net:7681"},
        auth_mod=auth2,
    )
    assert s_pk_replay == 403

    s_pk_wp, _, _ = lock_portal.handle_get(
        "/api/lock-qr/waypipe", {"t": [pk_next]}, auth_mod=auth2, http_fn=fake_http
    )
    assert s_pk_wp == 200

    s_pk_launch, _, b_pk_launch = lock_portal.handle_post(
        "/api/lock-qr/waypipe/launch",
        {"t": pk_next, "command": "firefox", "host": "tp", "target": "phone"},
        auth_mod=auth2,
        http_fn=fake_http,
    )
    assert s_pk_launch == 200
    assert json.loads(b_pk_launch)["ok"] is True


def test_waypipe_launch_succeeds_with_trusted_hub_cookie_after_nonce_consumed(monkeypatch):
    auth = FakeAuthMod(bt_connected=True, bt_present=True)
    fake_hub = SimpleNamespace(
        resolve_tenant_by_token=lambda tok: {"id": "t1"} if tok == "good-hub-tok" else None
    )
    monkeypatch.setattr(lock_portal, "_default_local_hub", fake_hub)

    def fake_http(method, url, payload=None):
        if url == "http://127.0.0.1:7690/api/waypipe/launch":
            return {"ok": True, "session_id": "wp-cookie-1"}
        return {"ok": False, "error": f"unexpected {url}"}

    # Consume original nonce via unlock
    s_unlock, _, _ = lock_portal.handle_post(
        "/api/lock-qr/confirm-unlock",
        {"t": "valid-nonce"},
        auth_mod=auth,
    )
    assert s_unlock == 200

    # Without cookie, consumed nonce fails with 403
    s_no_cookie, _, _ = lock_portal.handle_post(
        "/api/lock-qr/waypipe/launch",
        {"t": "valid-nonce", "command": "firefox", "host": "tp", "target": "phone"},
        auth_mod=auth,
        http_fn=fake_http,
    )
    assert s_no_cookie == 403

    # With trusted pixos_hub_token cookie, control route succeeds even with consumed nonce
    s_cookie, _, b_cookie = lock_portal.handle_post(
        "/api/lock-qr/waypipe/launch",
        {"t": "valid-nonce", "command": "firefox", "host": "tp", "target": "phone"},
        headers={"Cookie": "pixos_hub_token=good-hub-tok"},
        auth_mod=auth,
        http_fn=fake_http,
    )
    assert s_cookie == 200
    assert json.loads(b_cookie)["ok"] is True


def test_lock_portal_html_contains_adopt_new_nonce_and_next_nonce():
    res = lock_portal.handle_get("/lock-qr", {})
    assert res is not None
    _, _, body = res
    text = body.decode("utf-8")
    assert "adoptNewNonce" in text
    assert "next_nonce" in text
    for marker in ("hero-telemetry-strip", "heads-vnc-card", "btn-freeze-idle"):
        assert marker in text


class _FakeStateMod:
    def __init__(self):
        self.parked_calls = []

    def collect_resource_telemetry(self):
        return {"cpu_pct": 18.5, "mem_used_pct": 42.0, "battery_pct": 85, "on_ac": True, "warnings": []}

    def collect_heads_and_claims(self):
        return [
            {
                "head_id": "headless-1",
                "label": "Agent Browser",
                "node": "tp",
                "kind": "headless-slot",
                "tier": "active",
                "claimed_by": "agent-1",
                "protected": True,
                "parked": False,
                "view_mode_default": "peek",
            },
            {
                "head_id": "vnc:s1",
                "label": "VNC :1",
                "node": "tp",
                "kind": "vnc",
                "tier": "warm",
                "claimed_by": None,
                "protected": False,
                "parked": False,
                "view_mode_default": "interactive",
            },
        ]

    def set_head_parked(self, head_id: str, parked: bool = True):
        self.parked_calls.append((head_id, parked))
        return {"ok": True, "head_id": head_id, "parked": parked}


def test_lock_qr_state_and_heads_include_telemetry_and_heads():
    auth = FakeAuthMod()
    smod = _FakeStateMod()

    st_code, _, st_body = lock_portal.handle_get(
        "/api/lock-qr/state",
        {"t": ["valid-nonce"]},
        auth_mod=auth,
        state_mod=smod,
        run_fn=_make_run_fn({})[0],
    )
    assert st_code == 200
    st_data = json.loads(st_body)
    assert st_data["telemetry"]["cpu_pct"] == 18.5
    assert len(st_data["heads"]) == 2

    h_unauth, _, _ = lock_portal.handle_get("/api/lock-qr/heads", {"t": ["bad-nonce"]}, auth_mod=auth, state_mod=smod)
    assert h_unauth == 403

    h_code, _, h_body = lock_portal.handle_get(
        "/api/lock-qr/heads",
        {"t": ["valid-nonce"]},
        auth_mod=auth,
        state_mod=smod,
    )
    assert h_code == 200
    h_data = json.loads(h_body)
    assert h_data["ok"] is True
    assert h_data["claimed_count"] == 1
    assert h_data["telemetry"]["mem_used_pct"] == 42.0
    assert len(h_data["heads"]) == 2


def test_lock_qr_head_action_park_unpark_and_freeze_idle():
    auth = FakeAuthMod()
    smod = _FakeStateMod()
    suspend_calls = []

    fake_power = SimpleNamespace(
        soft_suspend=lambda **kw: (suspend_calls.append(kw) or {"ok": True, "frozen_count": 2, "protected_claims_count": 1})
    )

    s_park, _, b_park = lock_portal.handle_post(
        "/api/lock-qr/head-action",
        {"t": "valid-nonce", "action": "park", "head_id": "headless-1"},
        auth_mod=auth,
        state_mod=smod,
    )
    assert s_park == 200
    d_park = json.loads(b_park)
    assert d_park["ok"] is True
    assert d_park["parked"] is True

    s_unpark, _, b_unpark = lock_portal.handle_post(
        "/api/lock-qr/head-action",
        {"t": "valid-nonce", "action": "unpark", "head_id": "headless-1"},
        auth_mod=auth,
        state_mod=smod,
    )
    assert s_unpark == 200
    assert json.loads(b_unpark)["parked"] is False
    assert smod.parked_calls == [("headless-1", True), ("headless-1", False)]

    s_freeze, _, b_freeze = lock_portal.handle_post(
        "/api/lock-qr/head-action",
        {"t": "valid-nonce", "action": "freeze-idle"},
        auth_mod=auth,
        power_mod=fake_power,
        state_mod=smod,
    )
    assert s_freeze == 200
    d_freeze = json.loads(b_freeze)
    assert d_freeze["ok"] is True
    assert d_freeze["action"] == "freeze-idle"
    assert d_freeze["result"]["frozen_count"] == 2
    assert len(suspend_calls) == 1
    assert suspend_calls[0]["lock_screen"] is False
    assert suspend_calls[0]["dpms_off"] is False
    assert suspend_calls[0]["freeze_cgroups"] is True

    s_bad, _, _ = lock_portal.handle_post(
        "/api/lock-qr/head-action",
        {"t": "valid-nonce", "action": "bogus"},
        auth_mod=auth,
        state_mod=smod,
    )
    assert s_bad == 400


def _fake_tailnet_mod(trusted: bool = True, source: str = "tailnet", peer_name: str = "iphone"):
    def _resolve(ip: str):
        return {
            "trusted": trusted,
            "source": source if trusted else "untrusted",
            "peer_name": peer_name if trusted else "",
            "ip": ip,
            "unlock_policy": "step_up",
            "reason": "ok" if trusted else "non_tailnet_ip",
        }

    return SimpleNamespace(resolve_tailnet_peer=_resolve)


def test_resolve_peer_trust_safe_defaults():
    assert lock_portal._resolve_peer_trust("")["trusted"] is False
    assert lock_portal._resolve_peer_trust("", tailnet_mod=_fake_tailnet_mod(True))["trusted"] is False
    broken = SimpleNamespace(resolve_tailnet_peer=lambda ip: (_ for _ in ()).throw(RuntimeError("boom")))
    res = lock_portal._resolve_peer_trust("100.64.0.10", tailnet_mod=broken)
    assert res["trusted"] is False
    assert res["source"] == "untrusted"


def test_state_reports_auth_source_and_tailnet_peer(monkeypatch):
    auth = FakeAuthMod()
    smod = _FakeStateMod()
    monkeypatch.setattr(lock_portal, "_default_local_hub", None)

    # 1. QR nonce
    c_qr, _, b_qr = lock_portal.handle_get(
        "/api/lock-qr/state",
        {"t": ["valid-nonce"]},
        auth_mod=auth,
        state_mod=smod,
        tailnet_mod=_fake_tailnet_mod(False),
        client_ip="192.168.1.50",
        run_fn=_make_run_fn({})[0],
    )
    assert c_qr == 200
    d_qr = json.loads(b_qr)
    assert d_qr["auth_source"] == "qr"
    assert d_qr["control_authorized"] is True
    assert d_qr["can_renew"] is True

    # 2. Trusted Tailnet peer without nonce
    c_ts, _, b_ts = lock_portal.handle_get(
        "/api/lock-qr/state",
        {},
        auth_mod=auth,
        state_mod=smod,
        tailnet_mod=_fake_tailnet_mod(True, source="tailnet", peer_name="iphone"),
        client_ip="100.64.0.42",
        run_fn=_make_run_fn({})[0],
    )
    assert c_ts == 200
    d_ts = json.loads(b_ts)
    assert d_ts["nonce_valid"] is False
    assert d_ts["auth_source"] == "tailnet"
    assert d_ts["session_trusted"] is True
    assert d_ts["control_authorized"] is True
    assert d_ts["can_renew"] is True
    assert d_ts["tailnet_peer"]["peer_name"] == "iphone"

    # 3. Loopback peer without nonce
    c_lb, _, b_lb = lock_portal.handle_get(
        "/api/lock-qr/state",
        {},
        auth_mod=auth,
        state_mod=smod,
        tailnet_mod=_fake_tailnet_mod(True, source="loopback", peer_name="localhost"),
        client_ip="127.0.0.1",
        run_fn=_make_run_fn({})[0],
    )
    assert c_lb == 200
    assert json.loads(b_lb)["auth_source"] == "loopback"

    # 4. LAN non-Tailnet IP without nonce
    c_lan, _, b_lan = lock_portal.handle_get(
        "/api/lock-qr/state",
        {},
        auth_mod=auth,
        state_mod=smod,
        tailnet_mod=_fake_tailnet_mod(False),
        client_ip="192.168.1.50",
        run_fn=_make_run_fn({})[0],
    )
    assert c_lan == 200
    d_lan = json.loads(b_lan)
    assert d_lan["auth_source"] == "none"
    assert d_lan["session_trusted"] is False
    assert d_lan["control_authorized"] is False
    assert d_lan["can_renew"] is False


def test_two_tier_tailnet_control_vs_unlock_and_lan_guardrail(monkeypatch):
    auth = FakeAuthMod(bt_connected=True, bt_present=True)
    monkeypatch.setattr(lock_portal, "_default_local_hub", None)
    ts_mod = _fake_tailnet_mod(True, source="tailnet", peer_name="iphone")
    lan_mod = _fake_tailnet_mod(False)

    # Trusted Tailnet peer without nonce can access control routes
    s_portals, _, _ = lock_portal.handle_get(
        "/api/lock-qr/portals", {}, auth_mod=auth, tailnet_mod=ts_mod, client_ip="100.64.0.42"
    )
    assert s_portals == 200

    s_media, _, _ = lock_portal.handle_post(
        "/api/lock-qr/media",
        {"action": "play-pause"},
        auth_mod=auth,
        tailnet_mod=ts_mod,
        client_ip="100.64.0.42",
        run_fn=_make_run_fn({("playerctl", "play-pause"): (0, "", "")})[0],
    )
    assert s_media == 200

    # Trusted Tailnet peer without nonce CANNOT confirm-unlock or register passkey
    s_unlock, _, _ = lock_portal.handle_post(
        "/api/lock-qr/confirm-unlock",
        {},
        auth_mod=auth,
        tailnet_mod=ts_mod,
        client_ip="100.64.0.42",
    )
    assert s_unlock == 403

    s_reg, _, _ = lock_portal.handle_post(
        "/api/lock-qr/passkey/register/begin",
        {},
        auth_mod=auth,
        tailnet_mod=ts_mod,
        client_ip="100.64.0.42",
    )
    assert s_reg == 403

    # Non-Tailnet LAN IP without nonce gets 403 on control and renew
    s_lan_ctrl, _, _ = lock_portal.handle_get(
        "/api/lock-qr/tmux-sessions", {}, auth_mod=auth, tailnet_mod=lan_mod, client_ip="192.168.1.50"
    )
    assert s_lan_ctrl == 403

    s_lan_renew, _, _ = lock_portal.handle_post(
        "/api/lock-qr/session/renew", {}, auth_mod=auth, tailnet_mod=lan_mod, client_ip="192.168.1.50"
    )
    assert s_lan_renew == 403


def test_session_renew_via_tailnet_and_loopback_and_logout(monkeypatch):
    auth = FakeAuthMod()
    monkeypatch.setattr(lock_portal, "_default_local_hub", None)

    s_ts, _, b_ts = lock_portal.handle_post(
        "/api/lock-qr/session/renew",
        {"mode": "portals"},
        auth_mod=auth,
        tailnet_mod=_fake_tailnet_mod(True, source="tailnet", peer_name="iphone"),
        client_ip="100.64.0.42",
    )
    assert s_ts == 200
    d_ts = json.loads(b_ts)
    assert d_ts["renewed_via"] == "tailnet_peer"
    assert d_ts["nonce"] == "renewed-nonce"
    assert d_ts["tailnet_peer"]["peer_name"] == "iphone"

    s_lb, _, b_lb = lock_portal.handle_post(
        "/api/lock-qr/session/renew",
        {"mode": "portals"},
        auth_mod=auth,
        tailnet_mod=_fake_tailnet_mod(True, source="loopback", peer_name="localhost"),
        client_ip="127.0.0.1",
    )
    assert s_lb == 200
    assert json.loads(b_lb)["renewed_via"] == "loopback"

    s_out, _, b_out = lock_portal.handle_post("/api/lock-qr/session/logout", {}, auth_mod=auth)
    assert s_out == 200
    assert json.loads(b_out) == {"ok": True, "logged_out": True}


def test_passkey_reinstate_without_nonce_and_handoff_direct(monkeypatch):
    auth = FakeAuthMod()
    monkeypatch.setattr(lock_portal, "_default_local_hub", None)
    lan_mod = _fake_tailnet_mod(False)
    ts_mod = _fake_tailnet_mod(True, source="tailnet", peer_name="iphone")

    # passkey/begin without nonce fails when untrusted & no purpose=reauth
    s_deny, _, _ = lock_portal.handle_post(
        "/api/lock-qr/passkey/begin", {}, auth_mod=auth, tailnet_mod=lan_mod, client_ip="192.168.1.50"
    )
    assert s_deny == 403

    # passkey/begin with purpose=reauth succeeds without nonce
    s_beg, _, b_beg = lock_portal.handle_post(
        "/api/lock-qr/passkey/begin",
        {"purpose": "reauth"},
        auth_mod=auth,
        tailnet_mod=lan_mod,
        client_ip="192.168.1.50",
    )
    assert s_beg == 200
    assert json.loads(b_beg)["options"]["challenge"] == "auth-challenge-b64u"

    # passkey/verify with purpose=reauth reinstates session without unlocking
    s_ver, _, b_ver = lock_portal.handle_post(
        "/api/lock-qr/passkey/verify",
        {
            "purpose": "reauth",
            "cred_id": "cred-1",
            "client_data_b64": "cd",
            "authenticator_data_b64": "ad",
            "signature_b64": "sig",
            "expected_challenge": "auth-challenge-b64u",
        },
        auth_mod=auth,
        tailnet_mod=lan_mod,
        client_ip="192.168.1.50",
    )
    assert s_ver == 200
    d_ver = json.loads(b_ver)
    assert d_ver["ok"] is True
    assert d_ver["reinstated"] is True
    assert d_ver["unlocked"] is False
    assert d_ver["next_nonce"] == "renewed-nonce"
    assert auth.unlock_calls == 0

    # passkey/verify with purpose=reauth and unlock=True also unlocks
    s_ver_u, _, b_ver_u = lock_portal.handle_post(
        "/api/lock-qr/passkey/verify",
        {
            "purpose": "reauth",
            "unlock": True,
            "cred_id": "cred-1",
            "client_data_b64": "cd",
            "authenticator_data_b64": "ad",
            "signature_b64": "sig",
            "expected_challenge": "auth-challenge-b64u",
        },
        auth_mod=auth,
    )
    assert s_ver_u == 200
    assert json.loads(b_ver_u)["unlocked"] is True
    assert auth.unlock_calls == 1

    # handoff without nonce via trusted Tailnet returns direct next_path
    s_ho, _, b_ho = lock_portal.handle_post(
        "/api/lock-qr/handoff",
        {"next": "/hub/"},
        auth_mod=auth,
        tailnet_mod=ts_mod,
        client_ip="100.64.0.42",
    )
    assert s_ho == 200
    assert json.loads(b_ho)["handoff_url"] == "/hub/"

    # handoff with valid nonce still wraps /lock-qr/open
    s_ho_qr, _, b_ho_qr = lock_portal.handle_post(
        "/api/lock-qr/handoff",
        {"t": "valid-nonce", "next": "/hub/"},
        auth_mod=auth,
    )
    assert s_ho_qr == 200
    assert json.loads(b_ho_qr)["handoff_url"] == "/lock-qr/open?t=valid-nonce&next=%2Fhub%2F"


def test_waypipe_stream_url_includes_kind_and_view_only():
    assert (
        lock_portal._waypipe_stream_url("tp", "tok-1")
        == "/tailnet/tp/decentralized/vnc?token=tok-1&kind=waypipe"
    )
    assert (
        lock_portal._waypipe_stream_url("tp", "tok-1", view_only=True)
        == "/tailnet/tp/decentralized/vnc?token=tok-1&kind=waypipe&view_only=1"
    )
    assert (
        lock_portal._waypipe_stream_url("tp", "tok-1", view_only=True, kind="vnc")
        == "/tailnet/tp/decentralized/vnc?token=tok-1&kind=vnc&view_only=1"
    )
    assert lock_portal._waypipe_stream_url("tp", "") == "/tailnet/tp/decentralized/#waypipe"


def test_head_thumb_endpoint_resizes_caches_and_handles_unavailable(tmp_path: Path, monkeypatch):
    import io
    from PIL import Image

    auth = FakeAuthMod()

    # Unauthorized without nonce/session
    s_unauth, _, _ = lock_portal.handle_get("/api/lock-qr/head-thumb", {"head": ["headless-1"]}, auth_mod=auth)
    assert s_unauth == 403

    # Missing head param
    s_missing, _, b_missing = lock_portal.handle_get(
        "/api/lock-qr/head-thumb", {"t": ["valid-nonce"]}, auth_mod=auth
    )
    assert s_missing == 400
    assert json.loads(b_missing)["error"] == "missing head"

    # Create a large 800x600 PNG in tmp_path/slot_local_1.png
    img_buf = io.BytesIO()
    Image.new("RGB", (800, 600), color=(20, 120, 220)).save(img_buf, format="PNG")
    (tmp_path / "slot_local_1.png").write_bytes(img_buf.getvalue())

    run_fn, calls = _make_run_fn({
        ("atop", "thumbs", "--slots", "1"): (0, json.dumps({"ok": True, "captured": [1]}), ""),
        ("atop", "thumbs", "--slots", "2"): (0, json.dumps({"ok": True, "captured": []}), ""),
    })

    s_ok, ctype, body = lock_portal.get_head_thumbnail("headless-1", run_fn=run_fn, thumb_dir=tmp_path)
    assert s_ok == 200
    assert ctype == "image/jpeg"
    with Image.open(io.BytesIO(body)) as out_img:
        assert max(out_img.size) <= 480

    # Frozen/unavailable head returns 404 JSON
    s_miss, ctype_miss, b_miss = lock_portal.get_head_thumbnail("headless-2", run_fn=run_fn, thumb_dir=tmp_path)
    assert s_miss == 404
    assert "application/json" in ctype_miss
    assert json.loads(b_miss)["ok"] is False

    # 10s in-memory TTL cache hit when run_fn is None
    lock_portal._HEAD_THUMB_CACHE.clear()
    monkeypatch.setattr(lock_portal.Path, "home", classmethod(lambda cls: tmp_path))
    nori_dir = tmp_path / ".cache" / "nori-thumbs"
    nori_dir.mkdir(parents=True)
    (nori_dir / "slot_local_1.png").write_bytes(img_buf.getvalue())
    sub_calls = []

    def fake_sub_run(cmd, capture_output=True, text=True, timeout=1.4):
        sub_calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"ok": True, "captured": [1]}), stderr="")

    monkeypatch.setattr(lock_portal.subprocess, "run", fake_sub_run)
    s1, _, b1 = lock_portal.handle_get(
        "/api/lock-qr/head-thumb", {"t": ["valid-nonce"], "head": ["headless-1"]}, auth_mod=auth
    )
    s2, _, b2 = lock_portal.handle_get(
        "/api/lock-qr/head-thumb", {"t": ["valid-nonce"], "head": ["headless-1"]}, auth_mod=auth
    )
    assert s1 == 200 and s2 == 200 and b1 == b2
    assert len(sub_calls) == 1


def test_head_steer_endpoint_actions():
    auth = FakeAuthMod()
    run_fn, calls = _make_run_fn({
        ("atop", "steer", "pause", "1", "--json"): (0, json.dumps({"ok": True, "paused": True}), ""),
        ("atop", "steer", "yield", "1", "--json", "--note", "take over"): (0, json.dumps({"ok": True}), ""),
        ("atop", "force-input", "--slot", "1"): (0, "unlocked", ""),
        ("atop", "prewarm", "--slot", "1"): (0, json.dumps({"ok": True, "warm": True}), ""),
        ("atop", "prewarm", "--slot", "1", "--rollback"): (0, json.dumps({"ok": True, "frozen": True}), ""),
    })

    for action, extra in [
        ("pause", {}),
        ("yield", {"note": "take over"}),
        ("force-input", {}),
        ("prewarm", {}),
        ("freeze", {}),
    ]:
        status, _, body = lock_portal.handle_post(
            "/api/lock-qr/head-steer",
            {"t": "valid-nonce", "head": "headless-1", "action": action, **extra},
            auth_mod=auth,
            run_fn=run_fn,
        )
        assert status == 200
        data = json.loads(body)
        assert data["ok"] is True
        assert data["action"] == action
        assert data["slot"] == "1"

    # Invalid action -> 400
    s_bad, _, _ = lock_portal.handle_post(
        "/api/lock-qr/head-steer",
        {"t": "valid-nonce", "head": "headless-1", "action": "bogus"},
        auth_mod=auth,
        run_fn=run_fn,
    )
    assert s_bad == 400

    # Unavailable atop -> 503
    def broken_run(*args, **kwargs):
        raise OSError("no atop")

    s_unavail, _, b_unavail = lock_portal.handle_post(
        "/api/lock-qr/head-steer",
        {"t": "valid-nonce", "head": "headless-1", "action": "pause"},
        auth_mod=auth,
        run_fn=broken_run,
    )
    assert s_unavail == 503
    assert json.loads(b_unavail)["ok"] is False


def test_voice_status_and_control_endpoints():
    auth = FakeAuthMod()
    run_fn, calls = _make_run_fn({
        ("superwhisper", "status"): (0, json.dumps({"idle_sleeping": False, "phase": "idle"}), ""),
        ("superwhisper", "models", "show"): (0, json.dumps({"active": {"mode": "cloud"}}), ""),
        ("superwhisper", "general", "show"): (0, json.dumps({
            "config": {"tone": "semi-formal", "language": "en"},
            "options": {"tones": [{"label": "Casual", "value": "casual"}]},
        }), ""),
        ("superwhisper", "read"): (0, json.dumps({"text": "hello world"}), ""),
        ("superwhisper", "models", "select", "offline"): (0, json.dumps({"ok": True}), ""),
        ("superwhisper", "general", "set", "tone", json.dumps("casual")): (0, json.dumps({"ok": True}), ""),
    })

    s_st, _, b_st = lock_portal.handle_get(
        "/api/lock-qr/voice/status", {"t": ["valid-nonce"]}, auth_mod=auth, run_fn=run_fn
    )
    assert s_st == 200
    d_st = json.loads(b_st)
    assert d_st["available"] is True
    assert d_st["phase"] == "idle"
    assert d_st["mode"] == "cloud"
    assert d_st["tone"] == "semi-formal"
    assert d_st["language"] == "en"
    assert d_st["last_dictation"] == "hello world"

    # Graceful fallback when superwhisper is unavailable
    def broken_run(*args, **kwargs):
        raise OSError("superwhisper missing")

    s_fb, _, b_fb = lock_portal.handle_get(
        "/api/lock-qr/voice/status", {"t": ["valid-nonce"]}, auth_mod=auth, run_fn=broken_run
    )
    assert s_fb == 200
    assert json.loads(b_fb)["available"] is False

    # Control actions
    for payload in [
        {"t": "valid-nonce", "action": "select_mode", "value": "offline"},
        {"t": "valid-nonce", "action": "set_tone", "value": "casual"},
        {"t": "valid-nonce", "action": "read"},
    ]:
        s_ctl, _, b_ctl = lock_portal.handle_post(
            "/api/lock-qr/voice/control", payload, auth_mod=auth, run_fn=run_fn
        )
        assert s_ctl == 200
        assert json.loads(b_ctl)["ok"] is True

    # Invalid action -> 400, unavailable -> 503
    s_inv, _, _ = lock_portal.handle_post(
        "/api/lock-qr/voice/control", {"t": "valid-nonce", "action": "bad"}, auth_mod=auth, run_fn=run_fn
    )
    assert s_inv == 400
    s_down, _, _ = lock_portal.handle_post(
        "/api/lock-qr/voice/control", {"t": "valid-nonce", "action": "read"}, auth_mod=auth, run_fn=broken_run
    )
    assert s_down == 503



