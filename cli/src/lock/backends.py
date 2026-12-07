#!/usr/bin/env python3
"""backends.py — Distro-agnostic lockscreen backend selection, idle guards, and execution."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

WAYLAND_BACKENDS = ("pixelscreenlock", "hyprlock", "swaylock", "gtklock", "waylock")
X11_BACKENDS = ("i3lock", "xlock", "dm-tool")
SUPPORTED_BACKENDS = WAYLAND_BACKENDS + X11_BACKENDS
IDLE_DAEMONS = ("hypridle", "swayidle", "xss-lock", "xautolock")

GUARD_STATE_FILES = (
    "virtual-display-state.json",
    "net-idle-active.json",
    "net-kvm-active.json",
)
VIEWER_PROCESSES = "wlvncc|vncviewer|tigervncviewer|xtigervncviewer|weylus"


def config_path() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "pixos" / "lock.json"


def cache_dir() -> Path:
    xdg = os.environ.get("XDG_CACHE_HOME")
    return Path(xdg) if xdg else Path.home() / ".cache"


def detect_display_server() -> str:
    """Detect active display server (wayland, x11, or tty/headless)."""
    if os.environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    if os.environ.get("DISPLAY"):
        return "x11"
    return "tty"


def _find_backend_bin(name: str) -> Optional[str]:
    """Locate a backend binary on PATH or in ~/.local/bin."""
    found = shutil.which(name)
    if found:
        return found
    local_bin = Path.home() / ".local" / "bin" / name
    if local_bin.is_file() and os.access(local_bin, os.X_OK):
        return str(local_bin)
    return None


def detect_backends() -> Dict[str, Optional[str]]:
    """Return mapping of supported lockscreen backends to installed binary paths."""
    return {name: _find_backend_bin(name) for name in SUPPORTED_BACKENDS}


def detect_idle_daemons() -> Dict[str, bool]:
    """Return which supported idle daemons are currently running."""
    running: Dict[str, bool] = {}
    pgrep = shutil.which("pgrep")
    for name in IDLE_DAEMONS:
        if not pgrep:
            running[name] = False
            continue
        res = subprocess.run([pgrep, "-x", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        running[name] = res.returncode == 0
    return running


def load_backend_config(cfg_file: Optional[Path] = None) -> Dict[str, object]:
    p = cfg_file or config_path()
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def save_backend_config(data: Dict[str, object], cfg_file: Optional[Path] = None) -> Path:
    p = cfg_file or config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return p


def get_active_backend(cfg_file: Optional[Path] = None) -> str:
    """Resolve configured backend, falling back to first installed backend for this display server."""
    cfg = load_backend_config(cfg_file)
    configured = cfg.get("backend")
    installed = detect_backends()
    if isinstance(configured, str) and installed.get(configured):
        return configured

    ds = detect_display_server()
    order = X11_BACKENDS + WAYLAND_BACKENDS if ds == "x11" else WAYLAND_BACKENDS + X11_BACKENDS
    for name in order:
        if installed.get(name):
            return name
    return configured if isinstance(configured, str) else "pixelscreenlock"


def set_active_backend(name: str, cfg_file: Optional[Path] = None) -> Dict[str, object]:
    if name not in SUPPORTED_BACKENDS:
        raise ValueError(f"Unsupported backend {name!r}; choose from {', '.join(SUPPORTED_BACKENDS)}")
    installed = detect_backends()
    if not installed.get(name):
        raise FileNotFoundError(f"Backend '{name}' is not installed on PATH.")
    cfg = load_backend_config(cfg_file)
    cfg["backend"] = name
    path = save_backend_config(cfg, cfg_file)
    return {"backend": name, "binary": installed[name], "config_file": str(path)}


def resolve_backend_command(backend: str, hostname: Optional[str] = None) -> List[str]:
    """Build the argv to launch a specific lockscreen backend."""
    host = (hostname or socket.gethostname()).split(".")[0]
    exe = backend if shutil.which(backend) else (_find_backend_bin(backend) or backend)
    if backend in ("pixelscreenlock", "hyprlock"):
        hypr_dir = Path.home() / ".config" / "hypr"
        host_cfg = hypr_dir / f"hyprlock-{host}.conf"
        default_cfg = hypr_dir / "hyprlock.conf"
        fallback_cfg = hypr_dir / "hyprlock-tp.conf"
        if host_cfg.is_file():
            return [exe, "--config", str(host_cfg)]
        if default_cfg.is_file():
            return [exe, "--config", str(default_cfg)]
        if fallback_cfg.is_file():
            return [exe, "--config", str(fallback_cfg)]
        return [exe]
    if backend == "swaylock":
        return [exe, "-f"]
    if backend == "dm-tool":
        return [exe, "lock"]
    return [exe]


def check_idle_guards(cdir: Optional[Path] = None, now: Optional[float] = None) -> Tuple[bool, Optional[str]]:
    """Check cross-device state files and VNC viewers. Returns (should_skip, reason)."""
    base = cdir or cache_dir()
    ts = time.time() if now is None else now
    for fname in GUARD_STATE_FILES:
        sf = base / fname
        if not sf.is_file():
            continue
        try:
            age = ts - sf.stat().st_mtime
        except OSError:
            age = 0
        if age > 120:
            try:
                sf.unlink()
            except OSError:
                pass
        else:
            return True, f"Active cross-device link/session detected ({sf})."

    if shutil.which("pgrep"):
        res = subprocess.run(
            ["pgrep", "-ax", VIEWER_PROCESSES],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0 and res.stdout.strip():
            return True, "Active VNC viewer or Weylus session running."

    return False, None


def get_session_lock_state() -> Dict[str, object]:
    """Query logind for current session LockedHint if available."""
    sid = os.environ.get("XDG_SESSION_ID")
    if not sid or not shutil.which("loginctl"):
        return {"session_id": sid, "locked": None, "display_server": detect_display_server()}
    res = subprocess.run(
        ["loginctl", "show-session", sid, "-p", "LockedHint", "--value"],
        capture_output=True,
        text=True,
    )
    val = res.stdout.strip().lower()
    locked = True if val == "yes" else False if val == "no" else None
    return {"session_id": sid, "locked": locked, "display_server": detect_display_server()}


def lock_now(
    *,
    force: bool = False,
    backend: Optional[str] = None,
    dry_run: bool = False,
) -> Dict[str, object]:
    """Lock the current session via loginctl or an explicit backend."""
    if not force:
        skip, reason = check_idle_guards()
        if skip:
            return {"status": "skipped", "reason": reason}

    chosen = backend or get_active_backend()
    if not dry_run and chosen == "pixelscreenlock":
        try:
            from lock import qr_surface

            qr_surface.refresh_lockscreen_qr(mode="unlock", write_snippet=True, reload=False)
        except Exception:
            pass
    if not dry_run and shutil.which("keyd"):
        subprocess.run(["keyd", "bind", "reset"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    if backend is None and shutil.which("loginctl") and os.environ.get("XDG_SESSION_ID"):
        cmd = ["loginctl", "lock-session"]
    else:
        cmd = resolve_backend_command(chosen)

    if not dry_run:
        subprocess.run(cmd, check=True)

    return {
        "status": "dry-run" if dry_run else "locked",
        "backend": chosen,
        "command": cmd,
    }


def exec_lock(
    *,
    backend: Optional[str] = None,
    dry_run: bool = False,
) -> Dict[str, object]:
    """Idempotently launch the configured lockscreen backend (for hypridle lock_cmd)."""
    chosen = backend or get_active_backend()
    if shutil.which("pgrep"):
        running = subprocess.run(
            ["pgrep", "-x", chosen],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if running.returncode == 0:
            return {"status": "already-running", "backend": chosen, "command": []}

    if not dry_run and chosen == "pixelscreenlock":
        try:
            from lock import qr_surface

            qr_surface.refresh_lockscreen_qr(write_snippet=True, reload=False)
        except Exception:
            pass
    if not dry_run and shutil.which("keyd"):
        subprocess.run(["keyd", "bind", "reset"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    cmd = resolve_backend_command(chosen)
    if not dry_run:
        subprocess.run(cmd, check=True)

    return {
        "status": "dry-run" if dry_run else "locked",
        "backend": chosen,
        "command": cmd,
    }
