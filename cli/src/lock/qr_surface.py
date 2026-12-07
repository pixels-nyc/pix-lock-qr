#!/usr/bin/env python3
"""qr_surface.py — QR code and custom image surface helpers for pixelscreenlock/hyprlock."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path
from typing import Callable, Optional, Sequence
from urllib.parse import quote

VALID_QR_MODES = ("unlock", "tmux", "media", "fleet", "portals", "hub")
VALID_QR_PORTALS = ("lock-qr", "hub", "pwa", "node", "waypipe")


def qr_config_path() -> Path:
    """Return path to per-device lockscreen QR profile configuration."""
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "pixos" / "lock-qr.json"


def _short_hostname(hostname: Optional[str] = None) -> str:
    raw = (hostname or socket.gethostname() or "local").strip()
    return raw.split(".")[0].lower() or "local"


def load_device_qr_profile(
    hostname: Optional[str] = None,
    cfg_path: str | Path | None = None,
) -> dict:
    """Load per-device QR profile merged with global defaults from `~/.config/pixos/lock-qr.json`."""
    target = Path(cfg_path) if cfg_path is not None else qr_config_path()
    host = _short_hostname(hostname)
    defaults = {
        "hostname": host,
        "mode": "unlock",
        "portal": "lock-qr",
        "port": 7681,
        "base_url": None,
        "size": 220,
        "rounding": 12,
        "position": "0, -260",
        "banner": None,
    }
    if not target.is_file():
        return defaults
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return defaults
    if not isinstance(raw, dict):
        return defaults
    merged = dict(defaults)
    global_cfg = raw.get("defaults")
    if isinstance(global_cfg, dict):
        merged.update({k: v for k, v in global_cfg.items() if v is not None})
    devices = raw.get("devices")
    if isinstance(devices, dict):
        dev_cfg = devices.get(host) or devices.get(hostname or "")
        if isinstance(dev_cfg, dict):
            merged.update({k: v for k, v in dev_cfg.items() if v is not None})
    if merged.get("mode") not in VALID_QR_MODES:
        merged["mode"] = "unlock"
    merged["hostname"] = host
    return merged


def save_device_qr_profile(
    profile: dict,
    hostname: Optional[str] = None,
    cfg_path: str | Path | None = None,
) -> Path:
    """Persist per-device QR profile settings atomically."""
    target = Path(cfg_path) if cfg_path is not None else qr_config_path()
    host = _short_hostname(hostname)
    raw: dict = {}
    if target.is_file():
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded
        except (OSError, json.JSONDecodeError):
            raw = {}
    devices = raw.setdefault("devices", {})
    if not isinstance(devices, dict):
        devices = {}
        raw["devices"] = devices
    cur = dict(devices.get(host) or {})
    for k, v in profile.items():
        if v is not None:
            cur[k] = v
    devices[host] = cur
    tmp_path = _make_sibling_temp(target)
    try:
        tmp_path.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp_path, target)
    except OSError:
        tmp_path.unlink(missing_ok=True)
        raise
    return target


def runtime_dir() -> Path:
    """Return the active user runtime directory (XDG_RUNTIME_DIR or /run/user/<uid>)."""
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg:
        return Path(xdg)
    return Path(f"/run/user/{os.getuid()}")


def qr_image_path(rdir: str | Path | None = None) -> Path:
    """Return the runtime path for the generated lockscreen QR PNG."""
    base = Path(rdir) if rdir is not None else runtime_dir()
    return base / "pixelscreenlock-qr.png"


def custom_image_path(rdir: str | Path | None = None) -> Path:
    """Return the runtime path for the custom lockscreen image PNG."""
    base = Path(rdir) if rdir is not None else runtime_dir()
    return base / "pixelscreenlock-img.png"


def build_qr_url(
    base_url: str,
    token: str,
    mode: str = "unlock",
    device: Optional[str] = None,
) -> str:
    """Build and validate a lock-qr URL for the given base URL, token, mode, and optional device."""
    if mode not in VALID_QR_MODES:
        raise ValueError(
            f"Invalid QR mode {mode!r}; expected one of {', '.join(VALID_QR_MODES)}"
        )
    base = base_url.rstrip("/")
    url = f"{base}/lock-qr?t={quote(token, safe='')}&mode={mode}"
    if device:
        url += f"&device={quote(str(device).strip(), safe='')}"
    return url


def generate_qr_svg(
    url: str,
    run_fn: Optional[Callable[[Sequence[str]], object]] = None,
) -> str:
    """Render `url` to an inline SVG string via `qrencode -t SVG`."""
    cmd = ["qrencode", "-t", "SVG", "-m", "2", "--inline", url]
    try:
        if run_fn is None:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=3.0, check=False)
        else:
            res = run_fn(cmd)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"qrencode SVG failed: {exc}") from exc

    returncode = getattr(res, "returncode", 0) if res is not None else 0
    stdout = getattr(res, "stdout", "") or ""
    if returncode != 0 or "<svg" not in stdout:
        # Fallback without --inline for older libqrencode versions
        fallback_cmd = ["qrencode", "-t", "SVG", "-m", "2", url]
        try:
            res2 = subprocess.run(fallback_cmd, capture_output=True, text=True, timeout=3.0, check=False) if run_fn is None else run_fn(fallback_cmd)
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f"qrencode SVG failed: {exc}") from exc
        rc2 = getattr(res2, "returncode", 0) if res2 is not None else 0
        out2 = getattr(res2, "stdout", "") or ""
        if rc2 != 0 or "<svg" not in out2:
            stderr = getattr(res2, "stderr", "") or getattr(res, "stderr", "") or ""
            raise RuntimeError(f"qrencode SVG exited with code {rc2}: {stderr.strip()}")
        stdout = out2
    idx = stdout.find("<svg")
    return stdout[idx:] if idx >= 0 else stdout


def resolve_device_qr_urls(
    device_name: str,
    *,
    nodes: Optional[Sequence[dict]] = None,
    portal: str = "lock-qr",
    mode: str = "fleet",
    token: Optional[str] = None,
    local_base_url: Optional[str] = None,
    port: int = 7681,
) -> dict:
    """Resolve rich mobile-accessible URLs (direct Tailnet, LAN, and bridged via local PWA) for any fleet device."""
    if portal not in VALID_QR_PORTALS:
        raise ValueError(f"Invalid QR portal {portal!r}; expected one of {', '.join(VALID_QR_PORTALS)}")

    target_key = device_name.strip().lower()
    node: Optional[dict] = None
    if nodes:
        for cand in nodes:
            if not isinstance(cand, dict):
                continue
            cname = str(cand.get("hostname") or cand.get("name") or "").strip().lower()
            if cname == target_key:
                node = cand
                break

    hostname = str((node or {}).get("hostname") or device_name).strip()
    tailnet_ip = str((node or {}).get("ip") or "").strip()
    lan_ip = str((node or {}).get("lan_ip") or "").strip()
    is_self = bool((node or {}).get("is_self"))
    online = bool((node or {}).get("online", True if is_self else False))

    hub_base = (local_base_url or resolve_qr_base_url(port=port)).rstrip("/")
    direct_base = (
        hub_base
        if is_self
        else (f"http://{tailnet_ip}:{port}" if tailnet_ip else (f"http://{lan_ip}:{port}" if lan_ip else hub_base))
    )
    lan_base = f"http://{lan_ip}:{port}" if lan_ip else None

    bridged_node_url = f"{hub_base}/" if is_self else f"{hub_base}/node/{quote(hostname, safe='')}"
    bridged_hub_url = f"{hub_base}/hub/"
    waypipe_mobile_url = f"{hub_base}/tailnet/{quote(hostname, safe='')}/decentralized/"
    direct_pwa_url = f"{direct_base}/"
    direct_hub_url = f"{direct_base}/hub/"
    if token:
        direct_lock_qr_url = build_qr_url(hub_base, token, mode=mode, device=hostname)
        handoff_node_url = f"{hub_base}/lock-qr/open?t={quote(token, safe='')}&next={quote('/' if is_self else f'/node/{hostname}', safe='')}"
        handoff_hub_url = f"{hub_base}/lock-qr/open?t={quote(token, safe='')}&next={quote('/hub/', safe='')}"
        handoff_waypipe_url = f"{hub_base}/lock-qr/open?t={quote(token, safe='')}&next={quote(f'/tailnet/{hostname}/decentralized/', safe='')}"
    else:
        direct_lock_qr_url = f"{direct_base}/lock-qr?mode={mode}&device={quote(hostname, safe='')}"
        handoff_node_url = bridged_node_url
        handoff_hub_url = bridged_hub_url
        handoff_waypipe_url = waypipe_mobile_url

    if portal == "hub":
        preferred = handoff_hub_url if token else direct_hub_url
    elif portal == "pwa":
        preferred = direct_pwa_url
    elif portal == "node":
        preferred = handoff_node_url if token else bridged_node_url
    elif portal == "waypipe":
        preferred = handoff_waypipe_url if token else waypipe_mobile_url
    else:
        preferred = direct_lock_qr_url

    return {
        "device": hostname,
        "is_self": is_self,
        "online": online,
        "portal": portal,
        "tailnet_ip": tailnet_ip or None,
        "lan_ip": lan_ip or None,
        "preferred_url": preferred,
        "urls": {
            "lock_qr": direct_lock_qr_url,
            "direct_pwa": direct_pwa_url,
            "direct_hub": direct_hub_url,
            "bridged_node": bridged_node_url,
            "bridged_hub": bridged_hub_url,
            "handoff_node": handoff_node_url,
            "handoff_hub": handoff_hub_url,
            "waypipe_mobile": waypipe_mobile_url,
            "handoff_waypipe": handoff_waypipe_url,
            "lan_pwa": f"{lan_base}/" if lan_base else None,
        },
    }


def _make_sibling_temp(target: Path) -> Path:
    """Create a closed temporary file in target's parent directory for atomic os.replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent),
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    os.close(fd)
    return Path(tmp_name)


def generate_qr_png(
    url: str,
    out_path: str | Path | None = None,
    size: int = 8,
    run_fn: Optional[Callable[[Sequence[str]], object]] = None,
) -> Path:
    """Render `url` to a PNG QR code via `qrencode` and atomically place it at `out_path`."""
    target = Path(out_path) if out_path is not None else qr_image_path()
    tmp_path = _make_sibling_temp(target)
    cmd = ["qrencode", "-t", "PNG", "-s", str(size), "-m", "2", "-o", str(tmp_path), url]

    try:
        if run_fn is None:
            res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        else:
            res = run_fn(cmd)
    except (OSError, subprocess.SubprocessError) as exc:
        tmp_path.unlink(missing_ok=True)
        raise RuntimeError(f"qrencode failed: {exc}") from exc

    returncode = getattr(res, "returncode", 0) if res is not None else 0
    if returncode != 0:
        stderr = getattr(res, "stderr", "") or ""
        tmp_path.unlink(missing_ok=True)
        detail = f": {stderr.strip()}" if isinstance(stderr, str) and stderr.strip() else ""
        raise RuntimeError(f"qrencode exited with code {returncode}{detail}")

    try:
        os.replace(tmp_path, target)
    except OSError:
        tmp_path.unlink(missing_ok=True)
        raise

    return target


def set_lock_image(
    src_path: str | Path,
    out_path: str | Path | None = None,
) -> Path:
    """Atomically copy `src_path` to `out_path` (defaulting to `custom_image_path()`)."""
    src = Path(src_path)
    if not src.is_file():
        raise FileNotFoundError(f"Lock image source not found: {src}")

    target = Path(out_path) if out_path is not None else custom_image_path()
    tmp_path = _make_sibling_temp(target)
    try:
        shutil.copyfile(src, tmp_path)
        os.replace(tmp_path, target)
    except OSError:
        tmp_path.unlink(missing_ok=True)
        raise

    return target


def _send_banner_best_effort(banner: str) -> None:
    """Best-effort send of a banner update to pixelscreenlock.sock."""
    sock_path = runtime_dir() / "pixelscreenlock.sock"
    payload = (json.dumps({"op": "banner", "text": banner}) + "\n").encode("utf-8")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(1.0)
            sock.connect(str(sock_path))
            sock.sendall(payload)
    except OSError:
        pass


def trigger_lockscreen_reload(
    banner: str | None = None,
    run_fn: Optional[Callable[[Sequence[str]], object]] = None,
) -> bool:
    """Signal pixelscreenlock with SIGUSR2 to reload images and optionally update its banner."""
    cmd = ["pkill", "-USR2", "-x", "pixelscreenlock"]
    reloaded = False
    try:
        if run_fn is None:
            res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        else:
            res = run_fn(cmd)
        returncode = getattr(res, "returncode", 0) if res is not None else 0
        reloaded = returncode == 0
    except (OSError, subprocess.SubprocessError):
        reloaded = False

    if banner is not None:
        _send_banner_best_effort(banner)

    return reloaded


def write_qr_hyprlock_snippet(
    path: str | Path | None = None,
    rdir: str | Path | None = None,
) -> Path:
    """Write a hyprlock/pixelscreenlock image snippet for the QR and custom image paths."""
    target = (
        Path(path)
        if path is not None
        else Path.home() / ".config" / "hypr" / "pixelscreenlock-qr.conf"
    )
    qr_path = qr_image_path(rdir)
    img_path = custom_image_path(rdir)

    content = (
        "# Managed by pixos lock qr_surface — QR & custom image widgets for pixelscreenlock/hyprlock\n"
        "image {\n"
        "    monitor =\n"
        f"    path = {qr_path}\n"
        "    reload_time = 2\n"
        "    size = 220\n"
        "    rounding = 12\n"
        "    position = 0, -260\n"
        "    halign = center\n"
        "    valign = center\n"
        "}\n"
        "\n"
        "# Optional custom image overlay (uncomment to enable):\n"
        "# image {\n"
        "#     monitor =\n"
        f"#     path = {img_path}\n"
        "#     reload_time = 2\n"
        "#     size = 220\n"
        "#     rounding = 12\n"
        "#     position = 0, 260\n"
        "#     halign = center\n"
        "#     valign = center\n"
        "# }\n"
    )

    tmp_path = _make_sibling_temp(target)
    try:
        tmp_path.write_text(content, encoding="utf-8")
        os.replace(tmp_path, target)
    except OSError:
        tmp_path.unlink(missing_ok=True)
        raise

    return target


def resolve_qr_base_url(base_url: Optional[str] = None, port: int = 7681) -> str:
    """Resolve the portal base URL via override, Tailscale HTTPS serve proxying `port`, Tailscale IP, or localhost."""
    if base_url:
        return base_url.strip().rstrip("/")
    try:
        srv = subprocess.run(
            ["tailscale", "serve", "status", "--json"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if srv.returncode == 0 and srv.stdout.strip():
            sdata = json.loads(srv.stdout)
            web = sdata.get("Web") or {}
            target_suffix = f":{port}"
            for hostport, cfg in web.items():
                handlers = (cfg or {}).get("Handlers") or {}
                for hcfg in handlers.values():
                    proxy = str((hcfg or {}).get("Proxy") or "")
                    if proxy.rstrip("/").endswith(target_suffix):
                        return f"https://{hostport}"
                if str(hostport).endswith(target_suffix):
                    return f"https://{hostport}"
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        pass
    try:
        res = subprocess.run(
            ["tailscale", "status", "--json"],
            capture_output=True,
            text=True,
            timeout=2.5,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            data = json.loads(res.stdout)
            self_node = data.get("Self") or {}
            ips = [str(ip).strip() for ip in (self_node.get("TailscaleIPs") or []) if str(ip).strip()]
            if ips:
                ip = next((cand for cand in ips if ":" not in cand), ips[0])
                host = f"[{ip}]" if ":" in ip else ip
                return f"http://{host}:{port}"
            dns_name = str(self_node.get("DNSName") or "").strip().rstrip(".")
            if dns_name:
                return f"http://{dns_name}:{port}"
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("1.1.1.1", 80))
            lan_ip = s.getsockname()[0]
            if lan_ip and not lan_ip.startswith("127."):
                return f"http://{lan_ip}:{port}"
    except OSError:
        pass
    return f"http://127.0.0.1:{port}"


def refresh_lockscreen_qr(
    mode: Optional[str] = None,
    base_url: Optional[str] = None,
    write_snippet: bool = True,
    reload: bool = False,
) -> Optional[dict]:
    """Best-effort refresh of the single-use QR challenge PNG and optional hyprlock snippet."""
    try:
        from lock import mobile_auth

        profile = load_device_qr_profile()
        eff_mode = mode if mode is not None else str(profile.get("mode") or "unlock")
        if eff_mode not in VALID_QR_MODES:
            eff_mode = "unlock"
        eff_base = base_url if base_url is not None else profile.get("base_url")
        challenge = mobile_auth.issue_qr_challenge(eff_mode)
        resolved_base = resolve_qr_base_url(eff_base)
        url = build_qr_url(resolved_base, challenge["nonce"], mode=eff_mode)
        png_path = generate_qr_png(url)
        snippet_path = write_qr_hyprlock_snippet() if write_snippet else None
        banner = profile.get("banner")
        reloaded = trigger_lockscreen_reload(banner=banner) if reload else False
        return {
            "mode": eff_mode,
            "device": profile.get("hostname"),
            "url": url,
            "png_path": str(png_path),
            "expires_at": challenge["expires_at"],
            "snippet_path": str(snippet_path) if snippet_path else None,
            "reloaded": reloaded,
        }
    except Exception:
        return None
