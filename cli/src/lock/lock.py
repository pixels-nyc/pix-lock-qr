#!/usr/bin/env python3
"""lock — PiX OS centralized lockscreen, PAM, and fingerprint management CLI.

Verbs:
  status [--json]                   unified lockscreen, PAM, and fingerprint status
  now [--force] [--backend NAME]    lock the session (respecting idle/VNC guards)
  exec [--backend NAME]             idempotently launch active backend (hypridle lock_cmd)
  doctor [--json]                   check lockscreen, idle daemon, PAM, and fprintd health
  setup                             interactive guided setup for backend, fingerprint, and PAM
  tui                               interactive curses TUI (backend, PAM, fingerprints)
  backend list|get|set NAME         manage lockscreen backends (hyprlock, swaylock, ...)
  pam status|mode ...               manage PAM auth modes (standard, strict, password)
  fprint status|enroll|clear|verify manage fingerprint reader & enrollments
  qr [mode]                         generate mobile QR unlock/control surface
  image <path>                      set custom lockscreen overlay image
  bt-keyring add|remove|list|status manage trusted Bluetooth keyring devices
  passkey list|revoke               manage registered mobile WebAuthn passkeys
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional

_CLI_SRC = str(Path(__file__).resolve().parent.parent)
if _CLI_SRC not in sys.path:
    sys.path.insert(0, _CLI_SRC)
from common.suggest import HintParser

from lock import mobile_auth, power_state, qr_surface
from lock.backends import (
    SUPPORTED_BACKENDS,
    detect_backends,
    detect_idle_daemons,
    exec_lock,
    get_active_backend,
    get_session_lock_state,
    lock_now,
    resolve_backend_command,
    set_active_backend,
)
from lock.fprint import get_fprint_status, handle_fprint_command, register_fprint_subparser
from lock.pam import apply_pam_mode, get_pam_status, handle_pam_command, register_pam_subparser


def collect_status() -> Dict[str, object]:
    """Collect unified lockscreen, PAM, and fingerprint status."""
    return {
        "backend": {
            "active": get_active_backend(),
            "installed": detect_backends(),
            "command": resolve_backend_command(get_active_backend()),
        },
        "idle_daemons": detect_idle_daemons(),
        "session": get_session_lock_state(),
        "pam": get_pam_status(),
        "fprint": get_fprint_status(),
    }


def run_doctor(status: Optional[Dict[str, object]] = None) -> Dict[str, object]:
    """Evaluate lockscreen, PAM, and fingerprint health into actionable checks."""
    data = status or collect_status()
    checks: List[Dict[str, str]] = []

    backend_info = data["backend"]
    active_backend = backend_info["active"]
    if backend_info["installed"].get(active_backend):
        checks.append({"name": "backend", "level": "ok", "message": f"{active_backend} installed"})
    else:
        checks.append({"name": "backend", "level": "error", "message": f"No lockscreen binary found for '{active_backend}'"})

    running_idle = [k for k, v in (data.get("idle_daemons") or {}).items() if v]
    if running_idle:
        checks.append({"name": "idle_daemon", "level": "ok", "message": f"Running: {', '.join(running_idle)}"})
    else:
        checks.append({"name": "idle_daemon", "level": "warn", "message": "No idle daemon running (hypridle/swayidle/xss-lock)"})

    pam_info = data["pam"]
    if not pam_info.get("primary_exists"):
        checks.append({"name": "pam_primary", "level": "error", "message": "No primary PAM file detected in /etc/pam.d"})
    else:
        msg = f"mode={pam_info.get('mode')} ({pam_info.get('primary_file')})"
        if pam_info.get("immutable"):
            msg += f" [managed by {pam_info.get('managed_by')}]"
        checks.append({"name": "pam_primary", "level": "ok", "message": msg})

    for name, linfo in (pam_info.get("lockscreens") or {}).items():
        if linfo.get("present") and not linfo.get("delegates_cleanly"):
            checks.append({
                "name": f"pam_{name}",
                "level": "warn",
                "message": f"/etc/pam.d/{name} has hardcoded pam_fprintd.so; run `pamctl mode {pam_info.get('mode')}` to normalize",
            })

    fp = data["fprint"]
    if pam_info.get("mode") in ("standard", "strict"):
        if not fp.get("has_device"):
            checks.append({"name": "fprint_hw", "level": "warn", "message": "PAM fingerprint mode enabled, but no reader detected"})
        elif not fp.get("fingers"):
            checks.append({"name": "fprint_enrolled", "level": "warn", "message": "Fingerprint reader present, but 0 fingers enrolled (run `lock fprint enroll`)"})
        else:
            checks.append({"name": "fprint_enrolled", "level": "ok", "message": f"Enrolled: {', '.join(fp['fingers'])}"})

    has_error = any(c["level"] == "error" for c in checks)
    has_warn = any(c["level"] == "warn" for c in checks)
    overall = "error" if has_error else "warn" if has_warn else "ok"
    return {"overall": overall, "checks": checks}


def _use_color() -> bool:
    return sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def _c(text: str, code: str) -> str:
    if not _use_color():
        return text
    return f"\033[{code}m{text}\033[0m"


def _print_status(data: Dict[str, object]) -> None:
    backend = data["backend"]
    session = data["session"]
    pam_info = data["pam"]
    fp = data["fprint"]

    installed = [k for k, v in backend["installed"].items() if v]
    idle_running = [k for k, v in (data.get("idle_daemons") or {}).items() if v]
    print(f"{_c('Backend:', '1;36')}     {_c(str(backend['active']), '1;32')} (installed: {', '.join(installed) or 'none'})")
    print(f"{_c('Idle daemon:', '1;36')} {', '.join(idle_running) or _c('none', '33')}")
    print(f"{_c('Session:', '1;36')}     id={session.get('session_id') or 'n/a'} display={session.get('display_server')} locked={session.get('locked')}")
    print(f"{_c('PAM mode:', '1;36')}    {_c(str(pam_info.get('mode')), '1;32')} ({pam_info.get('primary_file') or 'none'})")
    if not fp.get("installed"):
        print(f"{_c('Fingerprint:', '1;36')} {_c('fprintd not installed', '33')}")
    elif not fp.get("has_device"):
        print(f"{_c('Fingerprint:', '1;36')} no device detected (service={fp.get('service')})")
    else:
        fingers = ", ".join(fp.get("fingers") or []) or "none enrolled"
        print(f"{_c('Fingerprint:', '1;36')} {fp.get('device_count')} device(s), enrolled=[{fingers}]")


def _run_interactive_setup() -> int:
    """Guided setup wizard for backend, fingerprint enrollment, and PAM mode."""
    data = collect_status()
    installed = [k for k, v in data["backend"]["installed"].items() if v]
    if not installed:
        print("No supported lockscreen backend found on PATH.", file=sys.stderr)
        return 1

    current_bk = data["backend"]["active"]
    print(f"Installed backends: {', '.join(installed)} (active: {current_bk})")
    choice = input(f"Select lockscreen backend [{current_bk}]: ").strip() or current_bk
    if choice != current_bk:
        set_active_backend(choice)
        print(f"Backend set to {choice}.")

    fp = data["fprint"]
    if fp.get("has_device"):
        fingers = fp.get("fingers") or []
        print(f"Fingerprint reader detected. Enrolled fingers: {', '.join(fingers) or 'none'}")
        if not fingers and input("Enroll a fingerprint now? [y/N]: ").strip().lower() == "y":
            subprocess.run(["fprintd-enroll", str(fp.get("user") or "")], check=False)

        cur_pam = data["pam"].get("mode") or "standard"
        mode = input(f"Select PAM mode (standard/strict/password) [{cur_pam}]: ").strip() or cur_pam
        try:
            res = apply_pam_mode(str(mode))
            print(f"PAM mode set to '{res['mode']}'.")
        except Exception as exc:
            print(f"PAM update skipped: {exc}", file=sys.stderr)
            return 1
    else:
        print("No fingerprint reader detected; keeping password authentication.")
    return 0


def _handle_backend(args: argparse.Namespace) -> int:
    sub = getattr(args, "backend_cmd", None) or "get"
    if sub == "list":
        installed = detect_backends()
        active = get_active_backend()
        if getattr(args, "json", False):
            print(json.dumps({"active": active, "backends": installed}, indent=2))
        else:
            for name in SUPPORTED_BACKENDS:
                mark = "*" if name == active else " "
                path = installed.get(name) or "not installed"
                print(f"{mark} {name:10s} {path}")
        return 0

    if sub == "get":
        active = get_active_backend()
        if getattr(args, "json", False):
            print(json.dumps({"backend": active}, indent=2))
        else:
            print(active)
        return 0

    if sub == "set":
        try:
            res = set_active_backend(args.name)
        except (ValueError, FileNotFoundError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        if getattr(args, "json", False):
            print(json.dumps(res, indent=2))
        else:
            print(f"Active lockscreen backend set to '{res['backend']}' ({res['binary']})")
        return 0

    return 2


def resolve_qr_base_url(base_url: Optional[str] = None) -> str:
    """Resolve the portal base URL via override, Tailscale HTTPS serve, Tailscale IP, or localhost."""
    return qr_surface.resolve_qr_base_url(base_url)


def _handle_qr(args: argparse.Namespace) -> int:
    profile = qr_surface.load_device_qr_profile()
    mode = getattr(args, "mode", None) or profile.get("mode") or "unlock"
    portal = getattr(args, "portal", None) or "lock-qr"
    target_device = getattr(args, "device", None)
    base_url_arg = getattr(args, "base_url", None) or profile.get("base_url")

    try:
        if getattr(args, "set_default", False):
            qr_surface.save_device_qr_profile(
                {"mode": mode, "portal": portal, "base_url": getattr(args, "base_url", None)},
                hostname=target_device,
            )

        challenge = mobile_auth.issue_qr_challenge(mode)
        base_url = resolve_qr_base_url(base_url_arg)
        device_info = None
        if target_device or portal != "lock-qr":
            nodes = power_state.list_fleet_power_nodes()
            device_info = qr_surface.resolve_device_qr_urls(
                target_device or profile.get("hostname") or "local",
                nodes=nodes,
                portal=portal,
                mode=mode,
                token=challenge["nonce"],
                local_base_url=base_url,
            )
            url = device_info["preferred_url"]
        else:
            url = qr_surface.build_qr_url(base_url, challenge["nonce"], mode=mode)

        if getattr(args, "svg", False):
            svg = qr_surface.generate_qr_svg(url)
            if getattr(args, "json", False):
                print(json.dumps({
                    "mode": mode,
                    "portal": portal,
                    "device": target_device or profile.get("hostname"),
                    "url": url,
                    "expires_at": challenge["expires_at"],
                    "svg": svg,
                    "urls": (device_info or {}).get("urls"),
                }, indent=2))
            else:
                print(svg)
            return 0

        png_path = qr_surface.generate_qr_png(url)
        reloaded = qr_surface.trigger_lockscreen_reload()
        snippet_path = (
            qr_surface.write_qr_hyprlock_snippet()
            if getattr(args, "write_snippet", False)
            else None
        )
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    payload = {
        "mode": mode,
        "portal": portal,
        "device": target_device or profile.get("hostname"),
        "url": url,
        "png_path": str(png_path),
        "expires_at": challenge["expires_at"],
        "reloaded": reloaded,
        "snippet_path": str(snippet_path) if snippet_path else None,
        "urls": (device_info or {}).get("urls"),
    }
    if getattr(args, "json", False):
        print(json.dumps(payload, indent=2))
    else:
        print(f"QR PNG:  {png_path}")
        print(f"URL:     {url}")
        print(f"Mode:    {mode} (portal={portal}, device={payload['device']})")
        if snippet_path:
            print(f"Snippet: {snippet_path}")
        print(f"Reload:  {'signaled pixelscreenlock' if reloaded else 'pixelscreenlock not running'}")
    return 0


def _handle_image(args: argparse.Namespace) -> int:
    try:
        out_path = qr_surface.set_lock_image(args.path)
        reloaded = qr_surface.trigger_lockscreen_reload()
    except (FileNotFoundError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if getattr(args, "json", False):
        print(json.dumps({"image_path": str(out_path), "reloaded": reloaded}, indent=2))
    else:
        print(f"Lock image updated: {out_path}")
    return 0


def _handle_bt_keyring(args: argparse.Namespace) -> int:
    sub = getattr(args, "bt_cmd", None) or "status"
    as_json = getattr(args, "json", False)

    if sub == "add":
        try:
            entry = mobile_auth.add_trusted_bt(args.mac, name=getattr(args, "name", "Phone"))
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        if as_json:
            print(json.dumps(entry, indent=2))
        else:
            print(f"Added trusted BT device: {entry['mac']} ({entry['name']})")
        return 0

    if sub == "remove":
        try:
            removed = mobile_auth.remove_trusted_bt(args.mac)
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        if as_json:
            print(json.dumps({"mac": args.mac, "removed": removed}, indent=2))
        else:
            print(f"{'Removed' if removed else 'Not found'}: {args.mac}")
        return 0 if removed else 1

    if sub == "list":
        devices = mobile_auth.list_trusted_bt()
        if as_json:
            print(json.dumps(devices, indent=2))
        elif not devices:
            print("No trusted Bluetooth devices configured.")
        else:
            for dev in devices:
                print(f"{dev.get('mac', '?')}  {dev.get('name', 'Phone')}")
        return 0

    if sub == "status":
        status = mobile_auth.check_bt_keyring_present()
        if as_json:
            print(json.dumps(status, indent=2))
        else:
            if status.get("present"):
                rssi = f" rssi={status['rssi']}" if status.get("rssi") is not None else ""
                print(f"BT Keyring: PRESENT ({status.get('device')} {status.get('mac')}{rssi})")
            else:
                print(f"BT Keyring: absent (trusted={status.get('trusted_count', 0)})")
        return 0

    return 2


def _handle_passkey(args: argparse.Namespace) -> int:
    sub = getattr(args, "passkey_cmd", None) or "list"
    as_json = getattr(args, "json", False)

    if sub == "list":
        creds = mobile_auth.load_passkeys()
        if as_json:
            print(json.dumps(creds, indent=2))
        elif not creds:
            print("No passkeys registered.")
        else:
            for cred in creds:
                print(
                    f"{cred.get('cred_id', '?')}  "
                    f"label={cred.get('label', 'Passkey')}  "
                    f"sign_count={cred.get('sign_count', 0)}"
                )
        return 0

    if sub == "revoke":
        removed = mobile_auth.revoke_passkey(args.cred_id)
        if as_json:
            print(json.dumps({"cred_id": args.cred_id, "removed": removed}, indent=2))
        else:
            print(f"{'Revoked' if removed else 'Not found'}: {args.cred_id}")
        return 0 if removed else 1

    return 2


def build_parser() -> HintParser:
    parser = HintParser(
        prog="lock",
        description="PiX OS centralized lockscreen, PAM, and fingerprint manager",
    )
    sub = parser.add_subparsers(dest="cmd")

    st = sub.add_parser("status", help="Show unified lockscreen, PAM, and fingerprint status")
    st.add_argument("--json", action="store_true", help="Output JSON")

    nw = sub.add_parser("now", help="Lock the current session")
    nw.add_argument("--force", action="store_true", help="Ignore cross-device/VNC idle guards")
    nw.add_argument("--backend", choices=SUPPORTED_BACKENDS, help="Lock with a specific backend")
    nw.add_argument("--dry-run", action="store_true", help="Print command without locking")
    nw.add_argument("--json", action="store_true", help="Output JSON")

    ex = sub.add_parser("exec", help="Idempotently launch the active lockscreen backend (for hypridle lock_cmd)")
    ex.add_argument("--backend", choices=SUPPORTED_BACKENDS, help="Override backend")
    ex.add_argument("--dry-run", action="store_true", help="Print command without launching")
    ex.add_argument("--json", action="store_true", help="Output JSON")

    dr = sub.add_parser("doctor", help="Check lockscreen, idle daemon, PAM, and fingerprint health")
    dr.add_argument("--json", action="store_true", help="Output JSON")

    sub.add_parser("setup", help="Interactive guided setup for lockscreen, fingerprint, and PAM")
    sub.add_parser("tui", help="Interactive curses TUI for lockscreen, PAM, and fingerprint management")

    bk = sub.add_parser("backend", help="Manage lockscreen backends")
    bk_sub = bk.add_subparsers(dest="backend_cmd")
    bk_list = bk_sub.add_parser("list", help="List supported/installed lockscreen backends")
    bk_list.add_argument("--json", action="store_true", help="Output JSON")
    bk_get = bk_sub.add_parser("get", help="Show active lockscreen backend")
    bk_get.add_argument("--json", action="store_true", help="Output JSON")
    bk_set = bk_sub.add_parser("set", help="Set active lockscreen backend")
    bk_set.add_argument("name", choices=SUPPORTED_BACKENDS, help="Backend name")
    bk_set.add_argument("--json", action="store_true", help="Output JSON")

    register_pam_subparser(sub, name="pam")
    register_fprint_subparser(sub)

    qr_p = sub.add_parser("qr", help="Generate mobile QR unlock/control surface")
    qr_p.add_argument(
        "mode",
        nargs="?",
        default=None,
        choices=qr_surface.VALID_QR_MODES,
        help="Portal mode (default: per-device profile or unlock)",
    )
    qr_p.add_argument("--device", help="Target Tailnet fleet device for per-device QR")
    qr_p.add_argument(
        "--portal",
        default="lock-qr",
        choices=qr_surface.VALID_QR_PORTALS,
        help="Target web portal (lock-qr, hub, pwa, node)",
    )
    qr_p.add_argument("--base-url", help="Override portal base URL")
    qr_p.add_argument("--svg", action="store_true", help="Output inline SVG QR instead of writing PNG")
    qr_p.add_argument("--set-default", action="store_true", help="Save mode/portal/base-url as device default profile")
    qr_p.add_argument(
        "--write-snippet",
        action="store_true",
        help="Write ~/.config/hypr/pixelscreenlock-qr.conf",
    )
    qr_p.add_argument("--json", action="store_true", help="Output JSON")

    img_p = sub.add_parser("image", help="Set custom lockscreen overlay image")
    img_p.add_argument("path", help="Path to source image file")
    img_p.add_argument("--json", action="store_true", help="Output JSON")

    bt_p = sub.add_parser("bt-keyring", help="Manage trusted Bluetooth keyring devices")
    bt_sub = bt_p.add_subparsers(dest="bt_cmd")
    bt_add = bt_sub.add_parser("add", help="Add or update a trusted Bluetooth MAC")
    bt_add.add_argument("mac", help="Bluetooth MAC address (AA:BB:CC:DD:EE:FF)")
    bt_add.add_argument("--name", default="Phone", help="Device label (default: Phone)")
    bt_add.add_argument("--json", action="store_true", help="Output JSON")
    bt_rm = bt_sub.add_parser("remove", help="Remove a trusted Bluetooth MAC")
    bt_rm.add_argument("mac", help="Bluetooth MAC address")
    bt_rm.add_argument("--json", action="store_true", help="Output JSON")
    bt_ls = bt_sub.add_parser("list", help="List trusted Bluetooth devices")
    bt_ls.add_argument("--json", action="store_true", help="Output JSON")
    bt_st = bt_sub.add_parser("status", help="Check if any trusted Bluetooth device is connected")
    bt_st.add_argument("--json", action="store_true", help="Output JSON")

    pk_p = sub.add_parser("passkey", help="Manage registered mobile WebAuthn passkeys")
    pk_sub = pk_p.add_subparsers(dest="passkey_cmd")
    pk_ls = pk_sub.add_parser("list", help="List registered passkeys")
    pk_ls.add_argument("--json", action="store_true", help="Output JSON")
    pk_rv = pk_sub.add_parser("revoke", help="Revoke a registered passkey by ID")
    pk_rv.add_argument("cred_id", help="Passkey credential ID")
    pk_rv.add_argument("--json", action="store_true", help="Output JSON")

    ss_p = sub.add_parser(
        "soft-suspend",
        help="Enter Software Suspend (freeze heavy GUI/bg cgroups while keeping Tailnet/PWA/tmux alive)",
    )
    ss_p.add_argument("--no-lock", action="store_true", help="Skip launching lockscreen")
    ss_p.add_argument("--no-dpms", action="store_true", help="Skip DPMS monitor power-off")
    ss_p.add_argument("--json", action="store_true", help="Output JSON")

    th_p = sub.add_parser(
        "thaw",
        help="Un-thaw frozen cgroups, restore DPMS, and wake runtimes",
    )
    th_p.add_argument("--unlock", action="store_true", help="Also unlock pixelscreenlock via control token")
    th_p.add_argument("--no-dpms", action="store_true", help="Skip DPMS monitor power-on")
    th_p.add_argument("--json", action="store_true", help="Output JSON")

    fd_p = sub.add_parser(
        "fleet-discover",
        help="Discover Tailnet fleet MACs, LAN subnets, and WoL hardware status",
    )
    fd_p.add_argument("--no-ssh", action="store_true", help="Skip SSH probing of online peers")
    fd_p.add_argument("--json", action="store_true", help="Output JSON")

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cmd = args.cmd or "status"

    if cmd == "status":
        data = collect_status()
        if getattr(args, "json", False):
            print(json.dumps(data, indent=2))
        else:
            _print_status(data)
        return 0

    if cmd == "now":
        res = lock_now(
            force=getattr(args, "force", False),
            backend=getattr(args, "backend", None),
            dry_run=getattr(args, "dry_run", False),
        )
        if getattr(args, "json", False):
            print(json.dumps(res, indent=2))
        else:
            if res["status"] == "skipped":
                print(res["reason"])
            else:
                print(f"{res['status']}: {' '.join(res['command'])}")
        return 0

    if cmd == "exec":
        res = exec_lock(
            backend=getattr(args, "backend", None),
            dry_run=getattr(args, "dry_run", False),
        )
        if getattr(args, "json", False):
            print(json.dumps(res, indent=2))
        else:
            if res["status"] == "already-running":
                print(f"{res['backend']} is already running")
            else:
                print(f"{res['status']}: {' '.join(res['command'])}")
        return 0

    if cmd == "doctor":
        report = run_doctor()
        if getattr(args, "json", False):
            print(json.dumps(report, indent=2))
        else:
            level_colors = {"ok": "1;32", "warn": "1;33", "error": "1;31"}
            for c in report["checks"]:
                badge = _c(f"[{c['level'].upper():5s}]", level_colors.get(c["level"], "0"))
                print(f"{badge} {c['name']}: {c['message']}")
        return 1 if report["overall"] == "error" else 0

    if cmd == "setup":
        return _run_interactive_setup()

    if cmd == "tui":
        from lock.lock_tui import run_tui
        return run_tui()

    if cmd == "backend":
        return _handle_backend(args)

    if cmd == "pam":
        return handle_pam_command(args)

    if cmd == "fprint":
        return handle_fprint_command(args)

    if cmd == "qr":
        return _handle_qr(args)

    if cmd == "image":
        return _handle_image(args)

    if cmd == "bt-keyring":
        return _handle_bt_keyring(args)

    if cmd == "passkey":
        return _handle_passkey(args)

    if cmd == "soft-suspend":
        res = power_state.soft_suspend(
            lock_screen=not getattr(args, "no_lock", False),
            dpms_off=not getattr(args, "no_dpms", False),
            freeze_cgroups=True,
        )
        if getattr(args, "json", False):
            print(json.dumps(res, indent=2))
        else:
            print(f"soft-suspend active (frozen={res.get('frozen_count', 0)}, dpms_off={res.get('dpms_off')})")
        return 0

    if cmd == "thaw":
        res = power_state.thaw_system(
            unlock=getattr(args, "unlock", False),
            dpms_on=not getattr(args, "no_dpms", False),
        )
        if getattr(args, "json", False):
            print(json.dumps(res, indent=2))
        else:
            print(f"thawed {res.get('thawed_count', 0)} cgroup(s) (dpms_on={res.get('dpms_on')})")
        return 0

    if cmd == "fleet-discover":
        res = power_state.discover_fleet_macs(
            probe_ssh=not getattr(args, "no_ssh", False),
        )
        if getattr(args, "json", False):
            print(json.dumps(res, indent=2))
        else:
            print(
                f"Discovered {res.get('discovered', 0)} MAC(s), "
                f"updated {res.get('updated', 0)} record(s) in {res.get('devices_path')}"
            )
            for n in res.get("nodes", []):
                state = "online" if n.get("online") else "offline"
                print(
                    f"  {n.get('hostname', '?'):16s} {state:7s} "
                    f"lan={n.get('lan_ip') or '-':15s} "
                    f"subnet={n.get('lan_subnet') or '-':18s} "
                    f"mac={n.get('mac') or '-':17s} "
                    f"wol={n.get('wol_hw_status', 'unknown')}"
                )
        return 0 if res.get("ok") else 1

    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
