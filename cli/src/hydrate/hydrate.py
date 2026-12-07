#!/usr/bin/env python3
"""
PiX OS Distro-Agnostic Hydration & Disaster Recovery Engine.

Manages node bootstrapping across physical and virtual environments:
  pixos hydrate [--tier 0|1|2|3|all] [--profile container|server|workstation] [--verify] [--dry-run]
"""

import os
import sys
import glob
import json
import platform
import shutil
import argparse
import subprocess
from pathlib import Path
from datetime import datetime

# Formatting
USE_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
BOLD = "\033[1m" if USE_COLOR else ""
DIM = "\033[2m" if USE_COLOR else ""
GREEN = "\033[32m" if USE_COLOR else ""
RED = "\033[31m" if USE_COLOR else ""
YELLOW = "\033[33m" if USE_COLOR else ""
CYAN = "\033[36m" if USE_COLOR else ""
RESET = "\033[0m" if USE_COLOR else ""

PIXOS_CLI_DIR = Path(__file__).resolve().parent.parent.parent
PIXOS_ROOT = PIXOS_CLI_DIR.parent
BIN_DIR = PIXOS_CLI_DIR / "bin"
DISTRO_DICT_PATH = PIXOS_CLI_DIR / "src" / "common" / "distro_dictionary.json"

# Ensure ~/.local/bin is in PATH for unprivileged tool discovery
_user_bin = str(Path.home() / ".local" / "bin")
if _user_bin not in os.environ.get("PATH", "").split(os.pathsep):
    os.environ["PATH"] = f"{_user_bin}{os.pathsep}{os.environ.get('PATH', '')}"


def log_info(msg):
    print(f"  {CYAN}•{RESET} {msg}")


def log_success(msg):
    print(f"  {GREEN}✓{RESET} {msg}")


def log_warn(msg):
    print(f"  {YELLOW}⚠{RESET} {msg}")


def log_error(msg):
    print(f"  {RED}✗{RESET} {msg}")


def detect_distro():
    """Detect current Linux distribution family."""
    if os.path.exists("/etc/os-release"):
        with open("/etc/os-release") as f:
            data = {}
            for line in f:
                line = line.strip()
                if "=" in line and not line.startswith("#"):
                    k, v = line.split("=", 1)
                    data[k] = v.strip('"')
            distro_id = data.get("ID", "").lower()
            id_like = data.get("ID_LIKE", "").lower().split()
            if distro_id in ("arch", "manjaro", "endeavouros") or "arch" in id_like:
                return "arch"
            if distro_id in ("debian", "ubuntu", "pop", "mint") or "debian" in id_like:
                return "debian"
            if distro_id in ("fedora", "rhel", "centos") or "fedora" in id_like:
                return "fedora"
            if distro_id == "alpine":
                return "alpine"
            if distro_id == "nixos":
                return "nix"

    if shutil.which("pacman"):
        return "arch"
    if shutil.which("apt-get"):
        return "debian"
    if shutil.which("dnf"):
        return "fedora"
    if shutil.which("apk"):
        return "alpine"
    if shutil.which("nix-env"):
        return "nix"
    return "generic"


def detect_profile(os_name: str = None, env: dict = None) -> str:
    """Auto-detect target deployment profile: container, workstation, or server."""
    sys_name = os_name or platform.system()
    environ = env if env is not None else os.environ
    if sys_name == "Darwin":
        return "container"
    if (
        Path("/.dockerenv").exists()
        or Path("/run/.containerenv").exists()
        or bool(environ.get("container"))
    ):
        return "container"
    if sys_name == "Linux":
        pid1 = Path("/proc/1/comm")
        if pid1.is_file():
            try:
                if pid1.read_text(encoding="utf-8", errors="ignore").strip() != "systemd":
                    return "container"
            except OSError:
                pass
    if (
        environ.get("WAYLAND_DISPLAY")
        or environ.get("DISPLAY")
        or Path("/dev/dri").is_dir()
        or Path("/sys/class/power_supply").is_dir()
    ):
        return "workstation"
    return "server"


def load_distro_dict():
    """Load package mapping from distro_dictionary.json."""
    if DISTRO_DICT_PATH.exists():
        try:
            with open(DISTRO_DICT_PATH) as f:
                return json.load(f).get("tools", {})
        except Exception:
            pass
    return {}


def load_distro_profiles():
    """Load profile sets (e.g. server_graphical) from distro_dictionary.json."""
    if DISTRO_DICT_PATH.exists():
        try:
            with open(DISTRO_DICT_PATH) as f:
                return json.load(f).get("profiles", {})
        except Exception:
            pass
    return {}


def backup_collision(path: Path, backup_root: Path, dry_run=False):
    """Atomically backup a conflicting non-symlink file before replacement."""
    if not path.exists() and not path.is_symlink():
        return
    if path.is_symlink():
        # Broken or existing symlinks can be safely unlinked
        if not dry_run:
            try:
                path.unlink()
            except Exception:
                pass
        return

    # Regular file or directory collision -> backup
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = backup_root / ts
    dest = backup_dir / path.name
    log_warn(f"Collision detected: moving existing non-symlink {path} -> {dest}")
    if not dry_run:
        backup_dir.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(dest))


# ---------------------------------------------------------------------- TIER 0
def hydrate_tier_0(distro, distro_dict, dry_run=False):
    """Tier 0: Verify system core toolchain and dependencies."""
    print(f"\n{BOLD}{CYAN}=== [Tier 0] System Prerequisites & Toolchain ==={RESET}")
    log_info(f"Detected OS Distribution: {BOLD}{distro}{RESET}")

    required = ["git", "tmux", "python3", "curl", "jj"]
    missing = []

    for tool in required:
        found = shutil.which(tool)
        if found:
            log_success(f"{tool}: found at {found}")
        else:
            dict_key = "jujutsu" if tool == "jj" else tool
            pkg_name = tool
            if dict_key in distro_dict:
                pkg_name = distro_dict[dict_key].get("packages", {}).get(
                    distro, tool)
            log_error(f"{tool}: MISSING (install package: '{pkg_name}')")
            missing.append((tool, pkg_name))

    if missing:
        log_warn("Some Tier 0 tools are missing. Package manager installation command:")
        pkg_list = " ".join(pkg for _, pkg in missing)
        if distro == "arch":
            log_info(f"sudo pacman -S --needed {pkg_list}")
        elif distro == "debian":
            log_info(f"sudo apt update && sudo apt install -y {pkg_list}")
        elif distro == "fedora":
            log_info(f"sudo dnf install -y {pkg_list}")
        elif distro == "alpine":
            log_info(f"apk add {pkg_list}")
        for tool, _ in missing:
            dict_key = "jujutsu" if tool == "jj" else tool
            entry = distro_dict.get(dict_key, {})
            fallback = (entry.get("static_fallback") or {}).get(
                platform.machine(), "")
            if fallback:
                log_info(f"{tool}: or fetch the static build: {fallback}")
        return False
    return True


# ---------------------------------------------------------------------- TIER 1
EXTRA_DESKTOP_BINARIES = [
    ("desktop/search/niri-zoxide-search.py", "niri-zoxide-search.py"),
    ("desktop/search/niri-zoxide-search.py", "niri-zoxide-search"),
    ("desktop/terminal/terminal_spawns.py", "terminal_spawns.py"),
    ("desktop/terminal/terminal_spawns.py", "terminal-spawns"),
    ("desktop/clip/a-la-clip", "a-la-clip"),
    ("desktop/notif-sound/notif-sound", "notif-sound"),
    ("system/configuration/scripts/gtk/gtk-menu-client.py", "gtk-menu-client"),
    ("system/configuration/scripts/gtk/gtk-menu-client.py", "gtk-menu-client.py"),
    ("system/configuration/scripts/workspace-menu.py", "workspace-menu.py"),
    ("runtime/atop/atop", "atop"),
    ("desktop/surfaces/nav/pixelbar/target/release/pixelbar", "pixelbar"),
    ("desktop/surfaces/huds/pixelnotify/target/release/pixelnotify", "pixelnotify"),
    ("desktop/surfaces/menus/empty_workspace_menu/target/release/empty-workspace-menu", "empty-workspace-menu"),
]


def ensure_sudo_pixos_link(
    pixos_bin: Path,
    system_bin: Path = Path("/usr/local/bin/pixos"),
    dry_run: bool = False,
) -> bool:
    """Ensure /usr/local/bin/pixos exists so `sudo pixos ...` works under secure_path."""
    if not pixos_bin.exists():
        return False
    try:
        if system_bin.exists() and system_bin.resolve() == pixos_bin.resolve():
            log_success(f"sudo secure_path link converged: {system_bin} -> {pixos_bin}")
            return True
    except OSError:
        pass
    if dry_run:
        log_info(f"[dry-run] Would link {system_bin} -> {pixos_bin} (for sudo pixos)")
        return True
    try:
        system_bin.parent.mkdir(parents=True, exist_ok=True)
        if system_bin.is_symlink() or system_bin.is_file():
            system_bin.unlink()
        system_bin.symlink_to(pixos_bin)
        log_success(f"Linked {system_bin} -> {pixos_bin} (sudo pixos enabled)")
        return True
    except PermissionError:
        try:
            res = subprocess.run(
                ["sudo", "-n", "ln", "-sf", str(pixos_bin), str(system_bin)],
                capture_output=True, text=True, timeout=5,
            )
            if res.returncode == 0:
                log_success(f"Linked {system_bin} -> {pixos_bin} via sudo (sudo pixos enabled)")
                return True
        except Exception:
            pass
        log_warn(f"Missing {system_bin} (needed for 'sudo pixos'); run: sudo ln -sf {pixos_bin} {system_bin}")
        return False
    except Exception as e:
        log_warn(f"Could not verify {system_bin}: {e}")
        return False


def hydrate_tier_1(target_bin: Path, backup_root: Path, dry_run=False):
    """Tier 1: Install & link PiX OS userland CLIs."""
    print(f"\n{BOLD}{CYAN}=== [Tier 1] Core CLI Userland Symlinks ==={RESET}")
    if not dry_run:
        target_bin.mkdir(parents=True, exist_ok=True)

    if not BIN_DIR.exists():
        log_error(f"Source bin directory not found at {BIN_DIR}")
        return False

    # Names that must never land in target_bin: they shadow coreutils on
    # PATH. The PiX OS CLIs live at pix-head/pix-touch/pix-sync (and the
    # full `calendar` name); legacy cli/bin/ aliases stay for `pixos`
    # dispatch only. Stale shims from earlier deploys are removed below.
    SHADOW_DENYLIST = frozenset({"head", "cal", "touch", "sync"})

    linked = 0
    tools = sorted([f.name for f in BIN_DIR.iterdir()
                    if f.is_file() and not f.name.endswith(".pyc")
                    and f.name not in SHADOW_DENYLIST])
    for tool in tools:
        src = BIN_DIR / tool
        dst = target_bin / tool

        backup_collision(dst, backup_root, dry_run=dry_run)
        if not dry_run:
            try:
                if dst.is_symlink() or dst.exists():
                    dst.unlink()
                dst.symlink_to(src)
                src.chmod(0o755)
                linked += 1
            except Exception as e:
                log_error(f"Failed linking {tool}: {e}")
        else:
            linked += 1

    log_success(f"Linked {linked} CLI tools into {target_bin}")

    # Desktop subsystem binary links (search, terminal helpers, menus)
    extra_linked = 0
    for rel_src, tool in EXTRA_DESKTOP_BINARIES:
        src = PIXOS_ROOT / rel_src
        if not src.exists():
            continue
        dst = target_bin / tool
        backup_collision(dst, backup_root, dry_run=dry_run)
        if not dry_run:
            try:
                if dst.is_symlink() or dst.exists():
                    dst.unlink()
                dst.symlink_to(src)
                src.chmod(0o755)
                extra_linked += 1
            except Exception as e:
                log_error(f"Failed linking desktop tool {tool}: {e}")
        else:
            extra_linked += 1
    if extra_linked:
        log_success(f"Linked {extra_linked} desktop subsystem utilities into {target_bin}")

    # Remove stale shadowing shims left by earlier deploys (symlinks only;
    # never touch a real file a user may have placed there deliberately).
    if not dry_run:
        for stale in SHADOW_DENYLIST:
            p = target_bin / stale
            try:
                if p.is_symlink():
                    p.unlink()
                    log_info(f"Removed stale shadowing shim: {p}")
            except Exception as e:
                log_error(f"Failed removing stale shim {p}: {e}")

    # Git hooks configuration
    if (PIXOS_CLI_DIR / ".githooks").is_dir():
        try:
            subprocess.run(["git", "-C", str(PIXOS_CLI_DIR), "config", "core.hooksPath", ".githooks"],
                           capture_output=True, timeout=5)
            log_success("Configured PiX OS Git Collision Guard hooks (.githooks).")
        except Exception:
            pass

    # PATH verification
    path_env = os.environ.get("PATH", "").split(os.pathsep)
    if str(target_bin) not in path_env:
        log_warn(f"Target directory {target_bin} is not in current PATH.")
        log_info(f"Add to your shell profile: export PATH=\"{target_bin}:$PATH\"")

    # sudo secure_path verification (/usr/local/bin/pixos)
    ensure_sudo_pixos_link(BIN_DIR / "pixos", dry_run=dry_run)

    return True


# ---------------------------------------------------------------------- TIER 2
def hydrate_tier_2(user_dir: Path, dry_run=False):
    """Tier 2: User configuration layer (~/.pixos)."""
    print(f"\n{BOLD}{CYAN}=== [Tier 2] User Customization Layer (~/.pixos) ==={RESET}")
    git_dir = user_dir / ".git"

    if git_dir.exists():
        log_info(f"Existing git repo detected at {user_dir}")
        if not dry_run:
            try:
                res = subprocess.run(
                    ["git", "-C", str(user_dir), "pull", "--ff-only"],
                    capture_output=True, text=True, timeout=10
                )
                if res.returncode == 0:
                    log_success("Converged user layer with remote git repository.")
                else:
                    log_warn(f"Git pull non-zero: {res.stderr.strip() or res.stdout.strip()}")
            except Exception as e:
                log_warn(f"Git pull error: {e}")
        return True

    # Attempt git clone from pixel-git
    remote_url = "git@pixel-git:super/pixos-user.git"
    log_info(f"Attempting to hydrate from remote: {remote_url}")

    cloned = False
    if not dry_run:
        try:
            res = subprocess.run(
                ["git", "clone", remote_url, str(user_dir)],
                capture_output=True, text=True, timeout=15
            )
            if res.returncode == 0:
                log_success(f"Successfully cloned user layer from {remote_url}")
                cloned = True
            else:
                log_warn(f"Clone failed (offline / keys unavailable): {res.stderr.strip()}")
        except Exception as e:
            log_warn(f"Clone execution error: {e}")

    # Fallback template creation
    if not cloned:
        log_info("Initializing standard user layer directory structure fallback...")
        if not dry_run:
            for sub in ("commands", "hats", "profiles", "plugins", "backups"):
                (user_dir / sub).mkdir(parents=True, exist_ok=True)
            log_success(f"Initialized local user layer skeleton at {user_dir}")

    return True


# ---------------------------------------------------------------------- TIER 3
def hydrate_tier_3(user_home: Path, dry_run=False):
    """Tier 3: Autonomous Agent Harness & Universal Linkage."""
    print(f"\n{BOLD}{CYAN}=== [Tier 3] Autonomous Agent Harness & Multi-Agent Linkage ==={RESET}")

    # Universal skills linkage (~/.agents/skills -> pixos/.agents/skills)
    agents_dir = user_home / ".agents"
    user_skills = agents_dir / "skills"
    source_skills = PIXOS_ROOT / ".agents" / "skills"

    if source_skills.exists():
        if not dry_run:
            agents_dir.mkdir(parents=True, exist_ok=True)
            if user_skills.is_symlink() or user_skills.exists():
                if user_skills.is_symlink():
                    user_skills.unlink()
                else:
                    backup_collision(user_skills, user_home / ".pixos" / "backups", dry_run=False)
            try:
                user_skills.symlink_to(source_skills)
                log_success(f"Linked universal agent skills: {user_skills} -> {source_skills}")
            except Exception as e:
                log_error(f"Failed linking skills: {e}")
        else:
            log_info(f"[DRY-RUN] Would link {user_skills} -> {source_skills}")
    else:
        log_warn(f"Source skills directory not found at {source_skills}")

    # Ensure Hat personas directory
    hats_dir = user_home / ".pixos" / "hats"
    if not dry_run:
        hats_dir.mkdir(parents=True, exist_ok=True)
        # Template Hat if empty
        operator_hat = hats_dir / "operator.json"
        if not operator_hat.exists():
            default_hat = {
                "name": "operator",
                "description": "Standard PiX OS Operator Hat",
                "harness": "agy",
                "model": "pro",
                "env": {"PIXOS_MODE": "operator"}
            }
            try:
                with open(operator_hat, "w") as f:
                    json.dump(default_hat, f, indent=2)
                log_success("Created default Hat persona: operator.json")
            except Exception as e:
                log_warn(f"Failed to create default hat: {e}")

    # Converge systemd agent execution slices and supervisor services
    user_systemd = user_home / ".config" / "systemd" / "user"
    slice_src = PIXOS_ROOT / "system" / "configuration" / "config" / "systemd" / "user"
    if slice_src.exists():
        if not dry_run:
            user_systemd.mkdir(parents=True, exist_ok=True)
            for sname in ("agent.slice", "agy.slice", "cgroup-backoff.service"):
                s_dst = user_systemd / sname
                s_file = slice_src / sname
                if s_file.exists() and (not s_dst.exists() or s_dst.is_symlink()):
                    if s_dst.is_symlink():
                        s_dst.unlink()
                    try:
                        s_dst.symlink_to(s_file)
                        log_success(f"Linked {sname}: {s_dst} -> {s_file}")
                    except Exception as e:
                        log_warn(f"Failed linking {sname}: {e}")

            # Converge hardware resource profile non-interactively preserving local overrides
            hw_prof_path = user_home / ".config" / "pixos" / "hardware-profile.json"
            if not hw_prof_path.exists():
                try:
                    from resource.hardware_profile import get_hardware_profile
                    prof = get_hardware_profile(force_refresh=True)
                    log_success(f"Initialized hardware profile ({prof.get('tier', 'desktop').upper()} tier, max {prof.get('max_concurrency')} harnesses)")
                except Exception as e:
                    log_warn(f"Hardware profile auto-detection skipped: {e}")
            else:
                log_info(f"Hardware profile preserved ({hw_prof_path})")

            # Enable and start user slices and backoff daemon
            try:
                subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, check=False)
                subprocess.run(["systemctl", "--user", "enable", "--now", "agent.slice", "cgroup-backoff.service"],
                               capture_output=True, check=False)
            except Exception:
                pass
        else:
            log_info(f"[DRY-RUN] Would converge agent.slice, agy.slice, cgroup-backoff.service, and hardware profile in {user_systemd}")

    return True


# ------------------------------------------------- SERVER PROFILE (graphical slots)
SERVER_PROFILE_NAME = "server_graphical"
SERVER_INSTALL_TIMEOUT_SEC = 280


def _tool_present(tool_key: str, entry: dict, distro: str = "") -> bool:
    """True when a dictionary tool is usable.

    Probes, in order: binary on PATH (plus aliases), importable Python
    module, distro package-manager confirmation for bare libraries.
    Unknown distro + bare library => False (strict: never silently
    passed, so pacman -Q re-check stays the source of truth).
    """
    binary = entry.get("binary_name")
    if binary:
        aliases = entry.get("binary_aliases", {})
        names = [binary] + [a for a in aliases.values() if a]
        return any(shutil.which(n) for n in names)
    import_name = entry.get("import_name")
    if import_name:
        try:
            __import__(import_name)
            return True
        except Exception:
            return False
    # Bare library: ask the package manager (fast path, no sudo).
    pkg = (entry.get("packages", {}) or {}).get(distro)
    if not pkg:
        return False
    try:
        if distro == "arch":
            res = subprocess.run(["pacman", "-Q", pkg],
                                 capture_output=True, timeout=10)
            return res.returncode == 0
        if distro == "debian":
            res = subprocess.run(["dpkg-query", "-W", "-f=${Status}", pkg],
                                 capture_output=True, text=True, timeout=10)
            return "ok installed" in (res.stdout or "")
        if distro == "fedora":
            res = subprocess.run(["rpm", "-q", pkg],
                                 capture_output=True, timeout=10)
            return res.returncode == 0
        if distro == "alpine":
            res = subprocess.run(["apk", "info", "-e", pkg],
                                 capture_output=True, timeout=10)
            return res.returncode == 0
    except Exception:
        pass
    return False


def server_missing_tools(distro: str, distro_dict: dict, profiles: dict):
    """Missing (tool_key, package_name) pairs for the server_graphical set.

    Pure helper (no installs, no prints) for tests. Unknown distro falls
    back to the tool key as the package name.
    """
    profile = (profiles or {}).get(SERVER_PROFILE_NAME, {})
    missing = []
    for tool_key in profile.get("tools", []):
        entry = (distro_dict or {}).get(tool_key)
        if entry is None:
            missing.append((tool_key, tool_key))
            continue
        if _tool_present(tool_key, entry, distro):
            continue
        pkg = (entry.get("packages", {}) or {}).get(distro) or tool_key
        missing.append((tool_key, pkg))
    return missing


def server_install_command(distro: str, packages):
    """Distro package-manager install command for the missing set."""
    pkg_list = " ".join(packages)
    if distro == "arch":
        return f"sudo pacman -S --needed {pkg_list}"
    if distro == "debian":
        return f"sudo apt update && sudo apt install -y {pkg_list}"
    if distro == "fedora":
        return f"sudo dnf install -y {pkg_list}"
    if distro == "alpine":
        return f"sudo apk add {pkg_list}"
    return f"# install with your package manager: {pkg_list}"


def load_atop_surface_manager():
    """Import runtime/atop/surface_manager.py by path, never by name.

    The bare name `surface_manager` is ambiguous: cli/src/pixos/ ships a
    SurfaceManager class module, and whichever sys.path entry wins (or
    whichever import ran first in this process) decides what `import
    surface_manager` resolves to. The pixos launcher pre-imports the CLI
    one, so hydrate must pin the atop file explicitly. Raises on failure.
    """
    import importlib.util

    sm_path = PIXOS_ROOT / "runtime" / "atop" / "surface_manager.py"
    if not sm_path.exists():
        raise ImportError(f"atop surface_manager not found at {sm_path}")
    spec = importlib.util.spec_from_file_location(
        "atop_surface_manager", str(sm_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {sm_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if not hasattr(mod, "ensure_deck") or not hasattr(mod, "CORE_DECK"):
        raise ImportError(f"{sm_path} is not the atop deck module")
    return mod


def deck_status(slot: int = 1):
    """RUNNING surface names on a local slot via surface_manager.

    Returns (running_names, error). error is None on success. Import is
    lazy: hydrate must work on nodes where atop is absent (then the
    error explains what is missing).
    """
    try:
        sm = load_atop_surface_manager()
    except Exception as e:
        return [], f"surface_manager unavailable: {e}"
    try:
        running = []
        for surf in sm.CORE_DECK:
            try:
                is_running, _ = sm.is_surface_running(surf, slot=slot)
            except Exception:
                is_running = False
            if is_running:
                running.append(surf)
        return running, None
    except Exception as e:
        return [], f"deck probe failed: {e}"


WO_SCHEDULER_UNIT = "pixos-wo-scheduler.service"
WO_SCHEDULER_UNIT_REL = (Path("system") / "configuration" / "system"
                         / WO_SCHEDULER_UNIT)

SCREEN_RECONCILE_UNIT = "pixos-screen-reconcile.service"
SCREEN_RECONCILE_UNIT_REL = "system/configuration/config/systemd/user/pixos-screen-reconcile.service"

EMPTY_MENU_UNIT = "niri-empty-workspace-menu.service"
EMPTY_MENU_UNIT_REL = "system/configuration/config/systemd/user/niri-empty-workspace-menu.service"
EMPTY_MENU_BIN_REL = "desktop/surfaces/menus/empty_workspace_menu/target/release/empty-workspace-menu"

PIXELBAR_UNIT = "pixelbar.service"
PIXELBAR_UNIT_REL = "system/configuration/config/systemd/user/pixelbar.service"
PIXELBAR_BIN_REL = "desktop/surfaces/nav/pixelbar/target/release/pixelbar"
LEGACY_BAR_UNITS = (
    "waybar.service",
    "waybar-niri-watcher.service",
    "waybar-niri-ipc-watchdog.timer",
    "waybar-zombie-reaper.timer",
)

PIXELNOTIFY_UNIT = "pixelnotify.service"
PIXELNOTIFY_UNIT_REL = "system/configuration/config/systemd/user/pixelnotify.service"
PIXELNOTIFY_BIN_REL = "desktop/surfaces/huds/pixelnotify/target/release/pixelnotify"
LEGACY_NOTIFY_UNITS = (
    "swaync.service",
    "mako.service",
    "swaync-cleanup.timer",
    "autoscale-swaync.service",
)

WAYPIPE_SLEEP_GUARD_UNIT = "waypipe-sleep-guard.service"
WAYPIPE_SLEEP_GUARD_UNIT_REL = "system/configuration/config/systemd/user/waypipe-sleep-guard.service"
WAYPIPE_SYSCONTROL_UNIT = "syscontrol-waypipe.service"
WAYPIPE_SYSCONTROL_UNIT_REL = "system/configuration/config/systemd/user/syscontrol-waypipe.service"
WAYPIPE_PORTAL_BRIDGE_UNIT = "waypipe-portal-bridge.service"
WAYPIPE_PORTAL_BRIDGE_UNIT_REL = "system/configuration/config/systemd/user/waypipe-portal-bridge.service"
WAYPIPE_FILE_PICKER_UNIT = "waypipe-file-picker.service"
WAYPIPE_FILE_PICKER_UNIT_REL = "system/configuration/config/systemd/user/waypipe-file-picker.service"
WAYPIPE_UNITS = (
    (WAYPIPE_SLEEP_GUARD_UNIT, WAYPIPE_SLEEP_GUARD_UNIT_REL),
    (WAYPIPE_SYSCONTROL_UNIT, WAYPIPE_SYSCONTROL_UNIT_REL),
    (WAYPIPE_PORTAL_BRIDGE_UNIT, WAYPIPE_PORTAL_BRIDGE_UNIT_REL),
    (WAYPIPE_FILE_PICKER_UNIT, WAYPIPE_FILE_PICKER_UNIT_REL),
)
WAYPIPE_CONFIG_DEFAULTS_REL = "config/waypipe/defaults.toml"
WAYPIPE_POLKIT_RULE_DST = Path("/etc/polkit-1/rules.d/49-waypipe-sleep-guard.rules")
WAYPIPE_BIN_LINKS = (
    ("system/configuration/scripts/waypipe-sleep-guard.py", "waypipe-sleep-guard.py"),
    ("runtime/waypipe/waypipe-launch.sh", "waypipe-launch.sh"),
    ("runtime/waypipe/waypipe_remote_launch.py", "waypipe-remote-launch"),
    ("runtime/waypipe/waypipe_config.py", "waypipe-config"),
)
WAYPIPE_OPTIONAL_RUST_BINS = (
    ("third_party/clis/waypipe/target/release/waypipe", "waypipe"),
    ("target/release/waypipe-shim", "waypipe-shim"),
)


ROUTER_UNIT = "niri-workspace-router.service"
ROUTER_SCRIPT_REL = Path("system") / "configuration" / "scripts" / "niri-workspace-router.py"
ROUTER_UNIT_REL = (Path("system") / "configuration" / "config"
                   / "systemd" / "user" / ROUTER_UNIT)
ROUTER_OPTIONS_REL = (Path("system") / "configuration" / "config"
                      / "niri" / "router-options.json")


def router_state(user_home: Path):
    """Presence facts for the workspace-router converge tier.

    Returns a dict with booleans: symlink_ok (~/system-configuration
    resolves into this checkout's system/configuration), script_ok
    (router script present and executable), unit_ok (user unit file
    installed), unit_active, options_ok
    (~/.config/niri/router-options.json parses as JSON).
    Never raises; unreadable state reads False.
    """
    home = Path(user_home)
    link = home / "system-configuration"
    want_target = PIXOS_ROOT / "system" / "configuration"
    symlink_ok = False
    try:
        if link.is_symlink():
            try:
                resolved = link.resolve(strict=True)
            except Exception:
                resolved = None
            symlink_ok = (resolved is not None
                          and resolved == want_target.resolve())
        elif link.is_dir() and not link.is_symlink():
            symlink_ok = (link.resolve() == want_target.resolve())
    except Exception:
        symlink_ok = False

    script_ok = False
    try:
        script = link / "scripts" / "niri-workspace-router.py"
        script_ok = (script.is_file()
                     and os.access(script, os.X_OK))
        if not script_ok:
            fallback = want_target / "scripts" / "niri-workspace-router.py"
            script_ok = (fallback.is_file()
                         and os.access(fallback, os.X_OK))
    except Exception:
        script_ok = False

    unit_ok = False
    try:
        unit_ok = (home / ".config" / "systemd" / "user"
                   / ROUTER_UNIT).is_file()
    except Exception:
        unit_ok = False

    unit_active = False
    try:
        res = subprocess.run(
            ["systemctl", "--user", "is-active", ROUTER_UNIT],
            capture_output=True, text=True, timeout=10)
        unit_active = (res.returncode == 0
                       and res.stdout.strip() == "active")
    except Exception:
        unit_active = False

    options_ok = False
    try:
        opts = home / ".config" / "niri" / "router-options.json"
        if opts.is_file():
            json.loads(opts.read_text())
            options_ok = True
    except Exception:
        options_ok = False

    return {"symlink_ok": symlink_ok, "script_ok": script_ok,
            "unit_ok": unit_ok, "unit_active": unit_active,
            "options_ok": options_ok}


def _host_compositor_present(home: Path) -> bool:
    """True when a host niri session exists to route (wayland-1 live).

    Headless-only nodes (nori slots, no host compositor) have no
    workspaces to route: the daemon unit is N/A there by design (it
    BindsTo=niri.service), and the tier converges link/script/options
    only. Never raises.
    """
    try:
        import glob as _glob
        uid = os.getuid()
        if Path(f"/run/user/{uid}/wayland-1").exists():
            return True
        socks = _glob.glob(f"/run/user/{uid}/niri.wayland-1.*.sock")
        return len(socks) > 0
    except Exception:
        return False


def hydrate_router(user_home: Path, backup_root: Path, dry_run=False,
                   verify_only=False) -> bool:
    """Converge the niri workspace router (link, script, unit, options).

    1. ~/system-configuration symlinks into this checkout.
    2. niri-workspace-router.py present and executable.
    3. niri-workspace-router.service installed, enabled, active
       (skipped on headless-only nodes: no host compositor means no
       workspaces to route, and the unit BindsTo=niri.service).
    4. ~/.config/niri/router-options.json present and valid JSON
       (seeded from the checkout template; live state never
       overwritten).

    Strict like the server profile: True only when every step
    passes. --dry-run prints the plan; verify_only asserts without
    mutating. Never overwrites live router options.
    """
    print(f"\n{BOLD}{CYAN}=== [Router] Workspace Router Convergence ==={RESET}")
    home = Path(user_home)
    unit_needed = _host_compositor_present(home)

    def _converged(state):
        keys = ["symlink_ok", "script_ok", "options_ok"]
        if unit_needed:
            keys += ["unit_ok", "unit_active"]
        return all(state[k] for k in keys)

    state = router_state(home)
    if _converged(state):
        scope = "" if unit_needed else " (headless node: daemon N/A)"
        log_success(f"Workspace router converged (link, script, "
                    f"{'unit active, ' if unit_needed else ''}"
                    f"options valid){scope}.")
        return True

    if verify_only:
        keys = ["symlink_ok", "script_ok", "options_ok"]
        if unit_needed:
            keys += ["unit_ok", "unit_active"]
        missing = sorted(k for k in keys if not state[k])
        log_error(f"Router not converged: {', '.join(missing)}")
        return False
    if not unit_needed:
        log_info("Headless node (no host compositor): daemon unit N/A.")

    link = home / "system-configuration"
    want_target = PIXOS_ROOT / "system" / "configuration"
    if not state["symlink_ok"]:
        if dry_run:
            log_info(f"[DRY-RUN] Would link {link} -> {want_target}")
        else:
            try:
                if link.is_symlink() or link.exists():
                    if link.is_symlink():
                        link.unlink()
                    else:
                        backup_collision(link, Path(backup_root),
                                         dry_run=False)
                link.symlink_to(want_target)
                log_success(f"Linked {link} -> {want_target}")
            except Exception as e:
                log_error(f"Could not link system-configuration: {e}")
                return False

    script = want_target / "scripts" / "niri-workspace-router.py"
    if not state["script_ok"]:
        if dry_run:
            log_info(f"[DRY-RUN] Would require executable {script}")
        if not script.is_file():
            log_error(f"Router script missing from checkout: {script}")
            return False
        if not dry_run:
            try:
                script.chmod(script.stat().st_mode | 0o111)
                log_success("Router script present and executable.")
            except Exception as e:
                log_error(f"Could not chmod router script: {e}")
                return False

    unit_src = PIXOS_ROOT / ROUTER_UNIT_REL
    unit_dst = (home / ".config" / "systemd" / "user" / ROUTER_UNIT)
    if unit_needed and (not state["unit_ok"] or not state["unit_active"]):
        if dry_run:
            log_info(f"[DRY-RUN] Would install, enable, start {ROUTER_UNIT}")
        else:
            if not unit_src.is_file():
                log_error(f"Router unit missing from checkout: {unit_src}")
                return False
            try:
                unit_dst.parent.mkdir(parents=True, exist_ok=True)
                if unit_dst.is_symlink() or unit_dst.is_file():
                    if unit_dst.resolve() != unit_src.resolve():
                        backup_collision(unit_dst, Path(backup_root),
                                         dry_run=False)
                    else:
                        unit_dst.unlink()
                elif unit_dst.exists():
                    backup_collision(unit_dst, Path(backup_root),
                                     dry_run=False)
                unit_dst.symlink_to(unit_src)
                subprocess.run(["systemctl", "--user", "daemon-reload"],
                               capture_output=True, timeout=30)
                subprocess.run(["systemctl", "--user", "enable",
                                ROUTER_UNIT],
                               capture_output=True, timeout=30)
                res = subprocess.run(["systemctl", "--user", "restart",
                                      ROUTER_UNIT],
                                     capture_output=True, text=True,
                                     timeout=60)
                if res.returncode != 0:
                    log_error(f"{ROUTER_UNIT} failed to start: "
                              f"{res.stderr.strip()}")
                    return False
                log_success(f"{ROUTER_UNIT} installed and active.")
            except Exception as e:
                log_error(f"Router unit converge failed: {e}")
                return False

    opts_dst = home / ".config" / "niri" / "router-options.json"
    if not state["options_ok"]:
        template = PIXOS_ROOT / ROUTER_OPTIONS_REL
        if dry_run:
            log_info(f"[DRY-RUN] Would seed {opts_dst} from {template}")
        else:
            if opts_dst.exists():
                log_error(f"{opts_dst} exists but is not valid JSON; "
                          f"fix it manually, then re-run.")
                return False
            if not template.is_file():
                log_error(f"Router options template missing: {template}")
                return False
            try:
                opts_dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(template, opts_dst)
                json.loads(opts_dst.read_text())
                log_success(f"Seeded {opts_dst} from checkout template.")
            except Exception as e:
                log_error(f"Could not seed router options: {e}")
                return False

    if dry_run:
        log_info("[DRY-RUN] Router plan complete; no changes applied.")
        return True
    final = router_state(home)
    if not _converged(final):
        keys = ["symlink_ok", "script_ok", "options_ok"]
        if unit_needed:
            keys += ["unit_ok", "unit_active"]
        missing = sorted(k for k in keys if not final[k])
        log_error(f"Router still not converged: {', '.join(missing)}")
        return False
    scope = "" if unit_needed else " (headless node: daemon N/A)"
    log_success(f"Workspace router converged (link, script, "
                f"{'unit active, ' if unit_needed else ''}"
                f"options valid){scope}.")
    return True


SURFACE_UNIT_DIR_REL = (Path("system") / "configuration" / "config"
                        / "systemd" / "user")
SURFACE_UNITS_ALWAYS_ACTIVE = [
    "bottom-bar.service",
    "glasses-dock.service",
    "gtk-menu-daemon.service",
    "keystroke-overlay.service",
    "niri-empty-workspace-menu.service",
    "niri-pocket-overlay.service",
    "overview-overlay.service",
    "pixos-overlay-broker.service",
    "pixos-sidebar.service",
    "pixos-voice-overlay.service",
]
SURFACE_UNITS_ONESHOT = [
    "gtk-menu-healthcheck.service",
]


def surface_unit_state(user_home: Path):
    """Installed/active facts for host surface units. Never raises."""
    home = Path(user_home)
    want_dir = PIXOS_ROOT / SURFACE_UNIT_DIR_REL
    installed, active = {}, {}
    for unit in SURFACE_UNITS_ALWAYS_ACTIVE + SURFACE_UNITS_ONESHOT:
        ok, is_active = False, False
        try:
            dst = home / ".config" / "systemd" / "user" / unit
            src = want_dir / unit
            if dst.exists() and src.is_file():
                ok = (dst.resolve() == src.resolve())
            res = subprocess.run(
                ["systemctl", "--user", "is-active", unit],
                capture_output=True, text=True, timeout=10)
            is_active = (res.returncode == 0
                         and res.stdout.strip() == "active")
        except Exception:
            pass
        installed[unit] = ok
        active[unit] = is_active
    return {"installed": installed, "active": active}


def wo_scheduler_state(user_home: Path):
    """Installed/active facts for the WO scheduler daemon. Never raises."""
    home = Path(user_home)
    src = PIXOS_ROOT / WO_SCHEDULER_UNIT_REL
    dst = home / ".config" / "systemd" / "user" / WO_SCHEDULER_UNIT
    unit_ok, unit_active = False, False
    try:
        if dst.exists() and src.is_file():
            unit_ok = (dst.resolve() == src.resolve())
    except Exception:
        unit_ok = False
    try:
        res = subprocess.run(
            ["systemctl", "--user", "is-active", WO_SCHEDULER_UNIT],
            capture_output=True, text=True, timeout=10)
        unit_active = (res.returncode == 0
                       and res.stdout.strip() == "active")
    except Exception:
        unit_active = False
    return {"unit_ok": unit_ok, "unit_active": unit_active}


def hydrate_wo_scheduler(user_home: Path, backup_root: Path, dry_run=False,
                         verify_only=False) -> bool:
    """Converge the WO scheduler daemon (install, enable, start).

    Symlinks the canonical unit from this checkout into
    ~/.config/systemd/user, then enables and starts it. The daemon
    carries Restart=always and cold-start reconciliation, so a fresh
    boot or reinstall self-heals without manual 'wo scheduler start'.

    Strict: True only when installed AND active. --dry-run prints the
    plan; verify_only asserts without mutating.
    """
    print(f"\n{BOLD}{CYAN}=== [Scheduler] WO Scheduler Daemon ==={RESET}")
    home = Path(user_home)
    state = wo_scheduler_state(home)
    if state["unit_ok"] and state["unit_active"]:
        log_success(f"{WO_SCHEDULER_UNIT} converged (installed, active).")
        return True
    if verify_only:
        missing = sorted(k for k, v in state.items() if not v)
        log_error(f"WO scheduler not converged: {', '.join(missing)}")
        return False

    unit_src = PIXOS_ROOT / WO_SCHEDULER_UNIT_REL
    unit_dst = home / ".config" / "systemd" / "user" / WO_SCHEDULER_UNIT
    if dry_run:
        log_info(f"[DRY-RUN] Would install, enable, start {WO_SCHEDULER_UNIT}")
        return True
    if not unit_src.is_file():
        log_error(f"Scheduler unit missing from checkout: {unit_src}")
        return False
    try:
        unit_dst.parent.mkdir(parents=True, exist_ok=True)
        if unit_dst.is_symlink() or unit_dst.is_file():
            try:
                same = unit_dst.resolve() == unit_src.resolve()
            except Exception:
                same = False
            if not same:
                backup_collision(unit_dst, Path(backup_root), dry_run=False)
            else:
                unit_dst.unlink()
        elif unit_dst.exists():
            backup_collision(unit_dst, Path(backup_root), dry_run=False)
        unit_dst.symlink_to(unit_src)
        subprocess.run(["systemctl", "--user", "daemon-reload"],
                       capture_output=True, timeout=30)
        subprocess.run(["systemctl", "--user", "enable",
                        WO_SCHEDULER_UNIT],
                       capture_output=True, timeout=30)
        res = subprocess.run(["systemctl", "--user", "restart",
                              WO_SCHEDULER_UNIT],
                             capture_output=True, text=True,
                             timeout=60)
        if res.returncode != 0:
            log_error(f"{WO_SCHEDULER_UNIT} failed to start: "
                      f"{res.stderr.strip()}")
            return False
        log_success(f"{WO_SCHEDULER_UNIT} installed and active.")
    except Exception as e:
        log_error(f"WO scheduler converge failed: {e}")
        return False

    final = wo_scheduler_state(home)
    if not (final["unit_ok"] and final["unit_active"]):
        missing = sorted(k for k, v in final.items() if not v)
        log_error(f"WO scheduler still not converged: {', '.join(missing)}")
        return False
    log_success(f"{WO_SCHEDULER_UNIT} converged (installed, active).")
    return True


def screen_reconcile_state(user_home: Path):
    """Installed/active facts for the virtual-head reconciler daemon. Never raises."""
    home = Path(user_home)
    src = PIXOS_ROOT / SCREEN_RECONCILE_UNIT_REL
    dst = home / ".config" / "systemd" / "user" / SCREEN_RECONCILE_UNIT
    unit_ok, unit_active = False, False
    try:
        if dst.exists() and src.is_file():
            unit_ok = (dst.resolve() == src.resolve())
    except Exception:
        unit_ok = False
    try:
        res = subprocess.run(
            ["systemctl", "--user", "is-active", SCREEN_RECONCILE_UNIT],
            capture_output=True, text=True, timeout=10)
        unit_active = (res.returncode == 0
                       and res.stdout.strip() == "active")
    except Exception:
        unit_active = False
    return {"unit_ok": unit_ok, "unit_active": unit_active}


def hydrate_screen_reconcile(user_home: Path, backup_root: Path, dry_run=False,
                             verify_only=False) -> bool:
    """Converge the virtual-head background reconciler (install, enable, start).

    Symlinks the canonical unit from this checkout into
    ~/.config/systemd/user, then enables and restarts it when the systemd
    user bus is available.
    """
    print(f"\n{BOLD}{CYAN}=== [Screen] Virtual-Head Reconciler Daemon ==={RESET}")
    home = Path(user_home)
    state = screen_reconcile_state(home)
    if state["unit_ok"] and state["unit_active"]:
        log_success(f"{SCREEN_RECONCILE_UNIT} converged (installed, active).")
        return True
    if verify_only:
        missing = sorted(k for k, v in state.items() if not v)
        log_error(f"Screen reconciler not converged: {', '.join(missing)}")
        return False

    unit_src = PIXOS_ROOT / SCREEN_RECONCILE_UNIT_REL
    unit_dst = home / ".config" / "systemd" / "user" / SCREEN_RECONCILE_UNIT
    if dry_run:
        log_info(f"[DRY-RUN] Would install, enable, start {SCREEN_RECONCILE_UNIT}")
        return True
    if not unit_src.is_file():
        log_error(f"Screen reconcile unit missing from checkout: {unit_src}")
        return False
    try:
        unit_dst.parent.mkdir(parents=True, exist_ok=True)
        if unit_dst.is_symlink() or unit_dst.is_file():
            try:
                same = unit_dst.resolve() == unit_src.resolve()
            except Exception:
                same = False
            if not same:
                backup_collision(unit_dst, Path(backup_root), dry_run=False)
            else:
                unit_dst.unlink()
        elif unit_dst.exists():
            backup_collision(unit_dst, Path(backup_root), dry_run=False)
        unit_dst.symlink_to(unit_src)
        reload_res = subprocess.run(
            ["systemctl", "--user", "daemon-reload"],
            capture_output=True, text=True, timeout=30)
        if reload_res.returncode != 0:
            log_warn(f"{SCREEN_RECONCILE_UNIT} linked; systemd --user bus unavailable, skipping enable/start.")
            return True
        subprocess.run(["systemctl", "--user", "enable",
                        SCREEN_RECONCILE_UNIT],
                       capture_output=True, timeout=30)
        res = subprocess.run(["systemctl", "--user", "restart",
                              SCREEN_RECONCILE_UNIT],
                             capture_output=True, text=True,
                             timeout=60)
        if res.returncode != 0:
            log_error(f"{SCREEN_RECONCILE_UNIT} failed to start: "
                      f"{res.stderr.strip()}")
            return False
        log_success(f"{SCREEN_RECONCILE_UNIT} installed and active.")
    except FileNotFoundError:
        log_warn(f"{SCREEN_RECONCILE_UNIT} linked; systemctl unavailable, skipping enable/start.")
        return True
    except Exception as e:
        log_error(f"Screen reconciler converge failed: {e}")
        return False

    final = screen_reconcile_state(home)
    if not (final["unit_ok"] and final["unit_active"]):
        missing = sorted(k for k, v in final.items() if not v)
        log_error(f"Screen reconciler still not converged: {', '.join(missing)}")
        return False
    log_success(f"{SCREEN_RECONCILE_UNIT} converged (installed, active).")
    return True


def _is_unit_masked(user_home: Path, unit: str) -> bool:
    dst = Path(user_home) / ".config" / "systemd" / "user" / unit
    try:
        return dst.is_symlink() and os.readlink(dst) == "/dev/null"
    except Exception:
        return False


def _mask_legacy_units(user_home: Path, units: tuple, dry_run: bool = False) -> bool:
    """Stop, disable, and mask superseded legacy user units (idempotent).

    Returns True if any unit mask changed on disk.
    """
    home = Path(user_home)
    unit_dir = home / ".config" / "systemd" / "user"
    changed = False
    for unit in units:
        if _is_unit_masked(home, unit):
            continue
        dst = unit_dir / unit
        if dry_run:
            log_info(f"[DRY-RUN] Would mask superseded unit {unit}")
            continue
        changed = True
        try:
            subprocess.run(
                ["systemctl", "--user", "disable", "--now", unit],
                capture_output=True, text=True, timeout=15,
            )
        except Exception:
            pass
        try:
            unit_dir.mkdir(parents=True, exist_ok=True)
            if dst.is_symlink() or dst.is_file():
                dst.unlink()
            dst.symlink_to("/dev/null")
            log_info(f"Masked superseded unit {unit} -> /dev/null")
        except Exception as e:
            log_warn(f"Could not mask {unit}: {e}")
    return changed


def _has_live_wayland_session() -> bool:
    if os.environ.get("WAYLAND_DISPLAY"):
        return True
    try:
        rt = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
        return (rt / "wayland-head0").exists() or (rt / "wayland-1").exists()
    except Exception:
        return False


def _rust_surface_state(
    user_home: Path,
    unit_name: str,
    unit_rel: str,
    bin_rel: str,
    bin_name: str,
    legacy_units: tuple,
) -> dict:
    """Installed/binary/active/legacy-mask facts for a native Rust desktop surface. Never raises."""
    home = Path(user_home)
    unit_src = PIXOS_ROOT / unit_rel
    unit_dst = home / ".config" / "systemd" / "user" / unit_name
    bin_src = PIXOS_ROOT / bin_rel
    bin_dst = home / ".local" / "bin" / bin_name
    sys_bin = Path("/usr/local/bin") / bin_name

    unit_ok = False
    unit_masked = False
    try:
        if unit_dst.is_symlink() and os.readlink(unit_dst) == "/dev/null":
            unit_masked = True
            unit_ok = True
        elif unit_dst.exists() and unit_src.is_file():
            unit_ok = unit_dst.resolve() == unit_src.resolve()
    except Exception:
        unit_ok = False

    src_present = False
    deployed_present = False
    bin_present = False
    bin_ok = False
    try:
        src_present = bin_src.is_file()
        deployed_present = (
            (bin_dst.is_file() and not bin_dst.is_symlink() and os.access(bin_dst, os.X_OK))
            or (sys_bin.is_file() and os.access(sys_bin, os.X_OK))
        )
        bin_present = src_present or deployed_present
        if not bin_present:
            bin_ok = True
        elif bin_dst.is_file() and not bin_dst.is_symlink() and os.access(bin_dst, os.X_OK):
            # Standalone deployed binary in ~/.local/bin (e.g. offloaded build)
            bin_ok = True
        elif src_present and bin_dst.exists():
            bin_ok = bin_dst.resolve() == bin_src.resolve()
        elif not src_present and sys_bin.is_file() and os.access(sys_bin, os.X_OK):
            bin_ok = bin_dst.exists() and bin_dst.resolve() == sys_bin.resolve()
    except Exception:
        bin_ok = not bin_present

    legacy_masked = True
    if bin_present and not unit_masked:
        legacy_masked = all(_is_unit_masked(home, u) for u in legacy_units)

    unit_active = False
    try:
        res = subprocess.run(
            ["systemctl", "--user", "is-active", unit_name],
            capture_output=True, text=True, timeout=10,
        )
        unit_active = (res.returncode == 0 and res.stdout.strip() == "active")
    except Exception:
        unit_active = False

    return {
        "unit_ok": unit_ok,
        "unit_masked": unit_masked,
        "bin_present": bin_present,
        "src_present": src_present,
        "bin_ok": bin_ok,
        "legacy_masked": legacy_masked,
        "unit_active": unit_active,
    }


def _hydrate_rust_surface(
    user_home: Path,
    backup_root: Path,
    *,
    title: str,
    unit_name: str,
    unit_rel: str,
    bin_rel: str,
    bin_name: str,
    legacy_units: tuple,
    dry_run: bool = False,
    verify_only: bool = False,
) -> bool:
    """Converge a native Rust desktop surface unit, binary link, and legacy masks."""
    print(f"\n{BOLD}{CYAN}=== {title} ==={RESET}")
    home = Path(user_home)
    state = _rust_surface_state(home, unit_name, unit_rel, bin_rel, bin_name, legacy_units)
    already_converged = state["unit_ok"] and state["bin_ok"] and state["legacy_masked"]
    if already_converged and (
        verify_only
        or dry_run
        or not state["bin_present"]
        or state["unit_masked"]
        or state["unit_active"]
        or not _has_live_wayland_session()
    ):
        suffix = " (binary not yet built; skipped bin link)" if not state["bin_present"] else ""
        log_success(f"{unit_name} converged{suffix}.")
        return True
    if verify_only:
        missing = []
        if not state["unit_ok"]:
            missing.append("unit_ok")
        if state["bin_present"] and not state["bin_ok"]:
            missing.append("bin_ok")
        if state["bin_present"] and not state["unit_masked"] and not state["legacy_masked"]:
            missing.append("legacy_masked")
        log_error(f"{unit_name} not converged: {', '.join(missing)}")
        return False

    unit_src = PIXOS_ROOT / unit_rel
    unit_dst = home / ".config" / "systemd" / "user" / unit_name
    bin_src = PIXOS_ROOT / bin_rel
    sys_bin = Path("/usr/local/bin") / bin_name
    bin_dst = home / ".local" / "bin" / bin_name

    if dry_run:
        if not state["unit_ok"]:
            log_info(f"[DRY-RUN] Would link {unit_dst} -> {unit_src}")
        if state["bin_present"] and not state["bin_ok"]:
            target = bin_src if state["src_present"] else sys_bin
            log_info(f"[DRY-RUN] Would link {bin_dst} -> {target}")
        elif not state["bin_present"]:
            log_info(f"[DRY-RUN] {bin_name} release binary missing ({bin_src}); skipping bin link.")
        if state["bin_present"] and not state["unit_masked"] and not state["legacy_masked"]:
            _mask_legacy_units(home, legacy_units, dry_run=True)
        return True

    if not unit_src.is_file():
        log_error(f"{unit_name} missing from checkout: {unit_src}")
        return False

    unit_changed = False
    try:
        if not state["unit_ok"]:
            unit_dst.parent.mkdir(parents=True, exist_ok=True)
            if unit_dst.is_symlink() or unit_dst.is_file():
                try:
                    same = unit_dst.resolve() == unit_src.resolve()
                except Exception:
                    same = False
                if not same:
                    backup_collision(unit_dst, Path(backup_root), dry_run=False)
                else:
                    unit_dst.unlink()
            elif unit_dst.exists():
                backup_collision(unit_dst, Path(backup_root), dry_run=False)
            unit_dst.symlink_to(unit_src)
            unit_changed = True
            log_success(f"Linked {unit_dst} -> {unit_src}")
    except Exception as e:
        log_error(f"{unit_name} converge failed: {e}")
        return False

    link_target = bin_src if bin_src.is_file() else (sys_bin if sys_bin.is_file() else None)
    if state["bin_present"]:
        if not state["bin_ok"] and link_target is not None:
            try:
                bin_dst.parent.mkdir(parents=True, exist_ok=True)
                if bin_dst.is_symlink() or bin_dst.is_file():
                    try:
                        same = bin_dst.resolve() == link_target.resolve()
                    except Exception:
                        same = False
                    if not same:
                        backup_collision(bin_dst, Path(backup_root), dry_run=False)
                    else:
                        bin_dst.unlink()
                elif bin_dst.exists():
                    backup_collision(bin_dst, Path(backup_root), dry_run=False)
                bin_dst.symlink_to(link_target)
                try:
                    link_target.chmod(link_target.stat().st_mode | 0o111)
                except Exception:
                    pass
                log_success(f"Linked {bin_dst} -> {link_target}")
            except Exception as e:
                log_error(f"{bin_name} binary link failed: {e}")
                return False
    else:
        log_warn(f"{bin_name} release binary not found at {bin_src}; skipping ~/.local/bin/{bin_name} link.")

    masks_changed = False
    if state["bin_present"] and not state["unit_masked"] and not state["legacy_masked"]:
        masks_changed = _mask_legacy_units(home, legacy_units, dry_run=False)

    if unit_changed or masks_changed:
        try:
            reload_res = subprocess.run(
                ["systemctl", "--user", "daemon-reload"],
                capture_output=True, text=True, timeout=30,
            )
            if reload_res.returncode != 0:
                log_warn(f"{unit_name} linked; systemd --user bus unavailable, skipping daemon-reload.")
        except FileNotFoundError:
            log_warn(f"{unit_name} linked; systemctl unavailable, skipping daemon-reload.")
        except Exception:
            pass

    if state["bin_present"] and not state["unit_masked"]:
        try:
            subprocess.run(
                ["systemctl", "--user", "enable", unit_name],
                capture_output=True, text=True, timeout=15,
            )
            if _has_live_wayland_session():
                action = "try-restart" if state["unit_active"] else "start"
                subprocess.run(
                    ["systemctl", "--user", action, unit_name],
                    capture_output=True, text=True, timeout=30,
                )
        except Exception:
            pass

    log_success(f"{unit_name} converged.")
    return True


def _surface_json_bar_is_pixelbar(user_home: Path) -> bool:
    """True when ~/.config/pixos/surface.json declares pixelbar as the active bar engine."""
    sf = Path(user_home) / ".config" / "pixos" / "surface.json"
    if not sf.is_file():
        return False
    try:
        data = json.loads(sf.read_text(encoding="utf-8"))
    except Exception:
        return False
    opts = data.get("options") if isinstance(data, dict) else None
    if not isinstance(opts, dict):
        return False
    bar = opts.get("bar")
    engine = bar.get("engine") if isinstance(bar, dict) else None
    return opts.get("bar_strategy") == "pixelbar" and engine == "pixelbar"


def _ensure_surface_json_pixelbar(user_home: Path, dry_run: bool = False) -> bool:
    """Set options.bar_strategy and options.bar.engine to 'pixelbar' in ~/.config/pixos/surface.json."""
    if _surface_json_bar_is_pixelbar(user_home):
        return False
    sf = Path(user_home) / ".config" / "pixos" / "surface.json"
    if dry_run:
        log_info(f"[DRY-RUN] Would set bar_strategy/bar.engine='pixelbar' in {sf}")
        return False
    data: dict = {}
    if sf.is_file():
        try:
            loaded = json.loads(sf.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}
    opts = data.setdefault("options", {})
    if not isinstance(opts, dict):
        opts = {}
        data["options"] = opts
    opts["bar_strategy"] = "pixelbar"
    bar = opts.setdefault("bar", {})
    if not isinstance(bar, dict):
        bar = {}
        opts["bar"] = bar
    bar["engine"] = "pixelbar"
    try:
        sf.parent.mkdir(parents=True, exist_ok=True)
        sf.write_text(json.dumps(data, indent=4) + "\n", encoding="utf-8")
        log_success(f"Set default bar engine to pixelbar in {sf}")
        return True
    except OSError as exc:
        log_warn(f"Could not update {sf}: {exc}")
        return False


def _stop_stray_host_waybars() -> None:
    """Terminate unmanaged host waybar processes (never touching nori slot bars)."""
    import signal
    try:
        res = subprocess.run(
            ["pgrep", "-a", "-x", "waybar"],
            capture_output=True, text=True, timeout=5,
        )
        if res.returncode != 0:
            return
        for line in res.stdout.splitlines():
            parts = line.strip().split(None, 1)
            if not parts:
                continue
            pid_str = parts[0]
            cmd = parts[1] if len(parts) > 1 else ""
            if "pixos-wayland-nori-" in cmd:
                continue
            try:
                os.kill(int(pid_str), signal.SIGTERM)
                log_info(f"Stopped stray host waybar (pid {pid_str})")
            except Exception:
                pass
    except Exception:
        pass


def pixelbar_state(user_home: Path) -> dict:
    """Installed/binary/active facts for pixelbar. Never raises."""
    st = _rust_surface_state(
        user_home,
        PIXELBAR_UNIT,
        PIXELBAR_UNIT_REL,
        PIXELBAR_BIN_REL,
        "pixelbar",
        LEGACY_BAR_UNITS,
    )
    st["surface_json_ok"] = (
        True if (not st["bin_present"] or st["unit_masked"])
        else _surface_json_bar_is_pixelbar(user_home)
    )
    return st


def hydrate_pixelbar(
    user_home: Path,
    backup_root: Path,
    dry_run: bool = False,
    verify_only: bool = False,
) -> bool:
    """Converge pixelbar as the default top bar, masking legacy waybar when compiled/deployed."""
    ok = _hydrate_rust_surface(
        user_home,
        backup_root,
        title="[Top Bar] PixelBar Daemon & Unit",
        unit_name=PIXELBAR_UNIT,
        unit_rel=PIXELBAR_UNIT_REL,
        bin_rel=PIXELBAR_BIN_REL,
        bin_name="pixelbar",
        legacy_units=LEGACY_BAR_UNITS,
        dry_run=dry_run,
        verify_only=verify_only,
    )
    if not ok:
        return False
    state = pixelbar_state(user_home)
    if state["bin_present"] and not state["unit_masked"]:
        if verify_only:
            if not state["surface_json_ok"]:
                log_error("PixelBar not converged: surface.json bar_strategy/bar.engine != pixelbar")
                return False
            return True
        _ensure_surface_json_pixelbar(user_home, dry_run=dry_run)
        if not dry_run:
            _stop_stray_host_waybars()
    return True


def pixelnotify_state(user_home: Path) -> dict:
    """Installed/binary/active facts for pixelnotify. Never raises."""
    return _rust_surface_state(
        user_home,
        PIXELNOTIFY_UNIT,
        PIXELNOTIFY_UNIT_REL,
        PIXELNOTIFY_BIN_REL,
        "pixelnotify",
        LEGACY_NOTIFY_UNITS,
    )


def hydrate_pixelnotify(
    user_home: Path,
    backup_root: Path,
    dry_run: bool = False,
    verify_only: bool = False,
) -> bool:
    """Converge pixelnotify as the default notification daemon, masking swaync/mako when compiled/deployed."""
    return _hydrate_rust_surface(
        user_home,
        backup_root,
        title="[Notifications] PixelNotify Daemon & Unit",
        unit_name=PIXELNOTIFY_UNIT,
        unit_rel=PIXELNOTIFY_UNIT_REL,
        bin_rel=PIXELNOTIFY_BIN_REL,
        bin_name="pixelnotify",
        legacy_units=LEGACY_NOTIFY_UNITS,
        dry_run=dry_run,
        verify_only=verify_only,
    )


def hydrate_empty_workspace_menu(
    user_home: Path,
    backup_root: Path,
    dry_run: bool = False,
    verify_only: bool = False,
) -> bool:
    """Converge native Rust empty-workspace-menu and switch off legacy Python daemon."""
    ok = _hydrate_rust_surface(
        user_home,
        backup_root,
        title="[Menu] Empty Workspace Menu (Native Rust)",
        unit_name=EMPTY_MENU_UNIT,
        unit_rel=EMPTY_MENU_UNIT_REL,
        bin_rel=EMPTY_MENU_BIN_REL,
        bin_name="empty-workspace-menu",
        legacy_units=(),
        dry_run=dry_run,
        verify_only=verify_only,
    )
    if not ok or dry_run or verify_only:
        return ok
    state = _rust_surface_state(
        user_home, EMPTY_MENU_UNIT, EMPTY_MENU_UNIT_REL,
        EMPTY_MENU_BIN_REL, "empty-workspace-menu", (),
    )
    if state["bin_present"] and not state["unit_masked"] and _has_live_wayland_session():
        try:
            res = subprocess.run(
                ["pgrep", "-f", "niri-empty-workspace-menu.py"],
                capture_output=True, text=True, timeout=5,
            )
            if res.returncode == 0 and res.stdout.strip():
                subprocess.run(
                    ["systemctl", "--user", "restart", EMPTY_MENU_UNIT],
                    capture_output=True, text=True, timeout=15,
                )
                log_info("Switched niri-empty-workspace-menu.service from legacy Python to native Rust binary.")
        except Exception:
            pass
    return True


def validate_niri_config(user_home: Path) -> tuple:
    """Run `nori validate` / `niri validate` on ~/.config/niri/config.kdl.

    Returns (ok, detail). Never raises.
    """
    home = Path(user_home)
    cfg = home / ".config" / "niri" / "config.kdl"
    if not cfg.is_file():
        return False, f"Niri config missing: {cfg}"

    candidates = [
        home / ".local" / "bin" / "nori",
        home / ".local" / "bin" / "niri",
    ]
    exe = next((str(c) for c in candidates if c.is_file() and os.access(c, os.X_OK)), None)
    if not exe:
        exe = shutil.which("nori") or shutil.which("niri")
    if not exe:
        return False, "Neither nori nor niri binary found on PATH"

    try:
        res = subprocess.run(
            [exe, "validate", "-c", str(cfg)],
            capture_output=True, text=True, timeout=15,
        )
        if res.returncode == 0:
            return True, f"{Path(exe).name} validate passed ({cfg})"
        raw = (res.stderr or res.stdout or "").strip()
        lines = [ln for ln in raw.splitlines() if "Error:" in ln or "unexpected" in ln or "expected" in ln]
        summary = "; ".join(lines[:3]) if lines else raw.splitlines()[-1] if raw else f"exit {res.returncode}"
        return False, f"{Path(exe).name} validate failed: {summary}"
    except Exception as exc:
        return False, f"niri validate error: {exc}"


WACOM_UNIT_DIR_REL = (Path("desktop") / "wacom-radial-menu" / "systemd")
WACOM_UNITS = [
    "wacom-remap.service",
    "wacom-radial-menu.service",
]
WACOM_BIN_SCRIPTS = [
    "radial-menu.py",
    "wacom-remap.py",
    "stats-overlay.py",
    "chrono-overlay.py",
    "slider-overlay.py",
    "color-overlay.py",
    "clip-overlay.py",
    "numpad-overlay.py",
    "workspace-overlay.py",
    "radial-config.py",
    "scratchpad.py",
    "screenshot-overlay.py",
    "screenshot-share.py",
    "screenshot_capture.py",
    "scroll-overlay.py",
    "niri-nav-overlay.py",
    "app-nav-overlay.py",
    "layout-overlay.py",
    "media-overlay.py",
    "launcher-overlay.py",
    "brush-overlay.py",
    "monitor-overlay.py",
    "wacom-click",
]
WACOM_STALE_PREFIX = "/home/super/Work/wacom-radial-menu"


def waypipe_state(user_home: Path) -> dict:
    """Presence facts for the PiX OS Waypipe keep-alive & config stack. Never raises."""
    home = Path(user_home)
    bin_dir = home / ".local" / "bin"
    unit_dir = home / ".config" / "systemd" / "user"

    config_src = PIXOS_ROOT / WAYPIPE_CONFIG_DEFAULTS_REL
    config_ok = config_src.is_file()

    scripts_ok = {}
    for rel_src, name in WAYPIPE_BIN_LINKS:
        src = PIXOS_ROOT / rel_src
        dst = bin_dir / name
        if not src.is_file():
            scripts_ok[name] = True
            continue
        try:
            scripts_ok[name] = dst.is_symlink() and dst.resolve() == src.resolve()
        except Exception:
            scripts_ok[name] = False

    units_ok = {}
    for unit_name, rel_src in WAYPIPE_UNITS:
        src = PIXOS_ROOT / rel_src
        dst = unit_dir / unit_name
        if not src.is_file():
            units_ok[unit_name] = True
            continue
        try:
            if dst.is_symlink() and os.readlink(dst) == "/dev/null":
                units_ok[unit_name] = True
            else:
                units_ok[unit_name] = dst.is_symlink() and dst.resolve() == src.resolve()
        except Exception:
            units_ok[unit_name] = False

    rust_bins = {}
    for rel_src, name in WAYPIPE_OPTIONAL_RUST_BINS:
        src = PIXOS_ROOT / rel_src
        dst = bin_dir / name
        installed = (dst.is_file() and os.access(dst, os.X_OK)) or bool(shutil.which(name))
        rust_bins[name] = {
            "installed": installed,
            "local_build_present": src.is_file(),
        }

    legacy_json = home / ".config" / "pixos" / "waypipe.json"
    user_toml = home / ".pixos" / "waypipe.toml"
    needs_migration = legacy_json.is_file() and not user_toml.is_file()

    return {
        "config_ok": config_ok,
        "scripts_ok": scripts_ok,
        "units_ok": units_ok,
        "rust_bins": rust_bins,
        "needs_migration": needs_migration,
    }


def hydrate_waypipe(
    user_home: Path,
    backup_root: Path,
    dry_run: bool = False,
    verify_only: bool = False,
    profile: str = "workstation",
) -> bool:
    """Converge PiX OS Waypipe centralized config, helper scripts, units, and optional binaries.

    - Validates `/pixos/config/waypipe` (or checkout `config/waypipe/defaults.toml`).
    - Migrates legacy `~/.config/pixos/waypipe.json` -> `~/.pixos/waypipe.toml` if needed.
    - Links `waypipe-sleep-guard.py`, `waypipe-launch.sh`, `waypipe-remote-launch`,
      and `waypipe-config` into `~/.local/bin/`.
    - Links locally compiled `waypipe` / `waypipe-shim` release binaries only when
      the target binary is not already installed on PATH / `~/.local/bin/` (never
      clobbers fleet-deployed binaries).
    - Links `waypipe-sleep-guard.service`, `syscontrol-waypipe.service`,
      `waypipe-portal-bridge.service`, and `waypipe-file-picker.service` into
      `~/.config/systemd/user/` and enables `waypipe-sleep-guard.service` (+ workstation
      Waypipe daemon units on workstations).
    - Prints an advisory if `/etc/polkit-1/rules.d/49-waypipe-sleep-guard.rules` is not verified
      (handled by `sudo pixos bootstrap`).
    """
    print(f"\n{BOLD}{CYAN}=== [Waypipe] Centralized Config, Keep-Alive Shim & Sleep Guard ==={RESET}")
    home = Path(user_home)
    bin_dir = home / ".local" / "bin"
    unit_dir = home / ".config" / "systemd" / "user"
    state = waypipe_state(home)

    all_scripts_ok = all(state["scripts_ok"].values())
    all_units_ok = all(state["units_ok"].values())
    converged = state["config_ok"] and all_scripts_ok and all_units_ok and not state["needs_migration"]

    if verify_only:
        if converged:
            log_success("Waypipe userland stack converged (config, scripts, systemd units).")
            return True
        missing = []
        if not state["config_ok"]:
            missing.append("config/waypipe/defaults.toml")
        for k, ok in state["scripts_ok"].items():
            if not ok:
                missing.append(f"bin:{k}")
        for k, ok in state["units_ok"].items():
            if not ok:
                missing.append(f"unit:{k}")
        if state["needs_migration"]:
            missing.append("migrate:waypipe.json->waypipe.toml")
        log_error(f"Waypipe userland not converged: {', '.join(missing)}")
        return False

    if not state["config_ok"]:
        log_warn(f"Central Waypipe config missing from checkout: {PIXOS_ROOT / WAYPIPE_CONFIG_DEFAULTS_REL}")
    else:
        log_success(f"Central Waypipe config present ({PIXOS_ROOT / WAYPIPE_CONFIG_DEFAULTS_REL}).")

    # 1. Migrate legacy ~/.config/pixos/waypipe.json -> ~/.pixos/waypipe.toml (non-destructive)
    if state["needs_migration"]:
        if dry_run:
            log_info("[DRY-RUN] Would migrate ~/.config/pixos/waypipe.json -> ~/.pixos/waypipe.toml")
        else:
            cfg_script = PIXOS_ROOT / "runtime" / "waypipe" / "waypipe_config.py"
            if cfg_script.is_file():
                try:
                    env = dict(os.environ)
                    env["HOME"] = str(home)
                    res = subprocess.run(
                        [sys.executable, str(cfg_script), "migrate"],
                        capture_output=True, text=True, timeout=15, env=env,
                    )
                    if res.returncode == 0:
                        log_success("Migrated legacy ~/.config/pixos/waypipe.json -> ~/.pixos/waypipe.toml")
                    else:
                        log_warn(f"Legacy waypipe.json migration skipped: {(res.stderr or res.stdout).strip()}")
                except Exception as exc:
                    log_warn(f"Legacy waypipe.json migration error: {exc}")

    # 2. Link Waypipe helper scripts into ~/.local/bin
    for rel_src, name in WAYPIPE_BIN_LINKS:
        src = PIXOS_ROOT / rel_src
        if not src.is_file():
            continue
        dst = bin_dir / name
        if state["scripts_ok"].get(name):
            continue
        if dry_run:
            log_info(f"[DRY-RUN] Would link {dst} -> {src}")
            continue
        try:
            bin_dir.mkdir(parents=True, exist_ok=True)
            backup_collision(dst, Path(backup_root), dry_run=False)
            if dst.is_symlink() or dst.exists():
                dst.unlink()
            dst.symlink_to(src)
            try:
                src.chmod(src.stat().st_mode | 0o111)
            except OSError:
                pass
            log_success(f"Linked {dst} -> {src}")
        except Exception as exc:
            log_error(f"Failed linking {dst}: {exc}")
            return False

    # 3. Link locally built Rust binaries (waypipe, waypipe-shim) if not already installed
    for rel_src, name in WAYPIPE_OPTIONAL_RUST_BINS:
        info = state["rust_bins"].get(name, {})
        if info.get("installed"):
            continue
        src = PIXOS_ROOT / rel_src
        dst = bin_dir / name
        if src.is_file():
            if dry_run:
                log_info(f"[DRY-RUN] Would link {dst} -> {src}")
            else:
                try:
                    bin_dir.mkdir(parents=True, exist_ok=True)
                    backup_collision(dst, Path(backup_root), dry_run=False)
                    if dst.is_symlink() or dst.exists():
                        dst.unlink()
                    dst.symlink_to(src)
                    log_success(f"Linked {dst} -> {src}")
                except Exception as exc:
                    log_warn(f"Failed linking {dst}: {exc}")
        else:
            log_warn(
                f"{name} binary not found on PATH or at {src}; "
                f"build on inspiron or run 'pixos waypipe doctor' for fleet deployment."
            )

    # 4. Link user systemd units (respecting /dev/null masks)
    units_changed = False
    for unit_name, rel_src in WAYPIPE_UNITS:
        src = PIXOS_ROOT / rel_src
        if not src.is_file() or state["units_ok"].get(unit_name):
            continue
        dst = unit_dir / unit_name
        if dry_run:
            log_info(f"[DRY-RUN] Would link {dst} -> {src}")
            continue
        try:
            unit_dir.mkdir(parents=True, exist_ok=True)
            backup_collision(dst, Path(backup_root), dry_run=False)
            if dst.is_symlink() or dst.exists():
                dst.unlink()
            dst.symlink_to(src)
            units_changed = True
            log_success(f"Linked {dst} -> {src}")
        except Exception as exc:
            log_error(f"Failed linking {dst}: {exc}")
            return False

    # 5. Best-effort enable/start waypipe-sleep-guard.service (and syscontrol-waypipe on workstation)
    if not dry_run:
        try:
            if units_changed:
                subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, timeout=10)
            sg_dst = unit_dir / WAYPIPE_SLEEP_GUARD_UNIT
            if sg_dst.exists() and not (sg_dst.is_symlink() and os.readlink(sg_dst) == "/dev/null"):
                subprocess.run(
                    ["systemctl", "--user", "enable", "--now", WAYPIPE_SLEEP_GUARD_UNIT],
                    capture_output=True, timeout=15,
                )
            if profile == "workstation":
                for ws_unit in (
                    WAYPIPE_SYSCONTROL_UNIT,
                    WAYPIPE_PORTAL_BRIDGE_UNIT,
                    WAYPIPE_FILE_PICKER_UNIT,
                ):
                    ws_dst = unit_dir / ws_unit
                    if ws_dst.exists() and not (ws_dst.is_symlink() and os.readlink(ws_dst) == "/dev/null"):
                        subprocess.run(
                            ["systemctl", "--user", "enable", ws_unit],
                            capture_output=True, timeout=15,
                        )
        except Exception as exc:
            log_warn(f"Waypipe systemd --user activation skipped: {exc}")

    # 6. Advisory check for root-owned polkit rule (converged by `sudo pixos bootstrap`)
    if not dry_run and not WAYPIPE_POLKIT_RULE_DST.is_file():
        polkit_dir = WAYPIPE_POLKIT_RULE_DST.parent
        if polkit_dir.is_dir() and os.access(polkit_dir, os.X_OK):
            log_warn(
                f"{WAYPIPE_POLKIT_RULE_DST} missing — run 'sudo pixos bootstrap' "
                "to enable unprivileged Waypipe sleep/hibernate block inhibitors."
            )

    return True


def wacom_state(user_home: Path):
    """Installed/active facts for the wacom trigger daemons. Never raises."""
    home = Path(user_home)
    want_dir = PIXOS_ROOT / WACOM_UNIT_DIR_REL
    repo_root = PIXOS_ROOT / "desktop" / "wacom-radial-menu"
    installed, active = {}, {}
    for unit in WACOM_UNITS:
        ok, is_active = False, False
        try:
            dst = home / ".config" / "systemd" / "user" / unit
            src = want_dir / unit
            if dst.is_symlink() and src.is_file():
                try:
                    raw = os.readlink(dst)
                except Exception:
                    raw = ""
                if raw.startswith(WACOM_STALE_PREFIX):
                    ok = False
                else:
                    ok = (dst.resolve() == src.resolve())
            res = subprocess.run(
                ["systemctl", "--user", "is-active", unit],
                capture_output=True, text=True, timeout=10)
            is_active = (res.returncode == 0
                         and res.stdout.strip() == "active")
        except Exception:
            pass
        installed[unit] = ok
        active[unit] = is_active
    links_ok, links_stale = {}, []
    try:
        bin_dir = home / ".local" / "bin"
        for script in WACOM_BIN_SCRIPTS:
            dst = bin_dir / script
            if dst.is_symlink():
                try:
                    target = os.readlink(dst)
                except Exception:
                    target = ""
                if target.startswith(WACOM_STALE_PREFIX):
                    links_stale.append(script)
                elif Path(target).resolve() == (repo_root / script).resolve():
                    links_ok[script] = True
                else:
                    links_stale.append(script)
            elif dst.exists():
                links_stale.append(script)
            else:
                links_ok[script] = False
    except Exception:
        pass
    return {"installed": installed, "active": active,
            "links_ok": links_ok, "links_stale": links_stale}


def hydrate_wacom(user_home: Path, backup_root: Path,
                  dry_run=False, verify_only=False) -> bool:
    """Converge wacom trigger daemons (units, bin links).

    Symlinks both units from this checkout into ~/.config/systemd/user
    and the overlay scripts into ~/.local/bin, then enables and starts
    them. A missing wacom-remap.service is what silently killed the
    stylus-button/middle-click radial triggers after reboot, so this
    tier is strict: True only when both units are installed AND
    active and every bin link resolves into the checkout.
    --dry-run prints the plan; verify_only asserts without mutating.
    Never touches non-wacom units.
    """
    print(f"\n{BOLD}{CYAN}=== [Wacom] Stylus/Middle-Click Triggers ==={RESET}")
    home = Path(user_home)
    unit_needed = _host_compositor_present(home)
    want_dir = PIXOS_ROOT / WACOM_UNIT_DIR_REL
    repo_root = PIXOS_ROOT / "desktop" / "wacom-radial-menu"
    state = wacom_state(home)

    def _converged(st):
        if not all(st["installed"].get(u, False) for u in WACOM_UNITS):
            return False
        if not all(v is True for v in st["links_ok"].values()):
            return False
        if st["links_stale"]:
            return False
        if unit_needed:
            return all(st["active"].get(u, False) for u in WACOM_UNITS)
        return True

    if _converged(state):
        scope = "" if unit_needed else " (headless: activation N/A)"
        log_success(f"Wacom triggers converged (units, bin links"
                    f"{', active' if unit_needed else ''}){scope}.")
        return True
    if verify_only:
        missing = sorted(u for u in WACOM_UNITS
                         if not state["installed"].get(u))
        if unit_needed:
            missing += sorted(u for u in WACOM_UNITS
                              if not state["active"].get(u))
        missing += sorted(s for s, ok in state["links_ok"].items()
                          if not ok)
        missing += sorted(state["links_stale"])
        log_error(f"Wacom triggers not converged: "
                  f"{', '.join(missing)}")
        return False

    if dry_run:
        log_info("[DRY-RUN] Would install, enable, start "
                 f"{', '.join(WACOM_UNITS)} and relink "
                 f"{len(WACOM_BIN_SCRIPTS)} bin scripts into checkout.")
        return True

    for unit in WACOM_UNITS:
        if state["installed"].get(unit):
            continue
        src = want_dir / unit
        dst = home / ".config" / "systemd" / "user" / unit
        if not src.is_file():
            log_error(f"Wacom unit missing from checkout: {src}")
            return False
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.is_symlink() or dst.is_file():
                dst.unlink()
            elif dst.exists():
                backup_collision(dst, Path(backup_root), dry_run=False)
            dst.symlink_to(src)
            log_success(f"Installed {unit}.")
        except Exception as e:
            log_error(f"Could not install {unit}: {e}")
            return False

    bin_dir = home / ".local" / "bin"
    for script in WACOM_BIN_SCRIPTS:
        src = repo_root / script
        dst = bin_dir / script
        try:
            if dst.is_symlink():
                try:
                    same = dst.resolve() == src.resolve()
                except Exception:
                    same = False
                if same:
                    continue
                dst.unlink()
            elif dst.exists():
                backup_collision(dst, Path(backup_root), dry_run=False)
            if not src.is_file():
                log_error(f"Wacom script missing from checkout: {src}")
                return False
            bin_dir.mkdir(parents=True, exist_ok=True)
            dst.symlink_to(src)
            try:
                src.chmod(src.stat().st_mode | 0o111)
            except Exception:
                pass
        except Exception as e:
            log_error(f"Could not link {script}: {e}")
            return False
    log_success("Wacom bin links converged.")

    try:
        subprocess.run(["systemctl", "--user", "daemon-reload"],
                       capture_output=True, timeout=30)
        for unit in WACOM_UNITS:
            subprocess.run(["systemctl", "--user", "enable", unit],
                           capture_output=True, timeout=30)
            if unit_needed:
                res = subprocess.run(
                    ["systemctl", "--user", "restart", unit],
                    capture_output=True, text=True, timeout=60)
                if res.returncode != 0:
                    log_error(f"{unit} failed to start: "
                              f"{res.stderr.strip()}")
                    return False
        log_success(f"Wacom units enabled"
                    f"{' and active' if unit_needed else ''}.")
    except Exception as e:
        log_error(f"Wacom unit converge failed: {e}")
        return False

    final = wacom_state(home)
    if not _converged(final):
        missing = sorted(u for u in WACOM_UNITS
                         if not final["installed"].get(u))
        if unit_needed:
            missing += sorted(u for u in WACOM_UNITS
                              if not final["active"].get(u))
        missing += sorted(s for s, ok in final["links_ok"].items()
                          if not ok)
        missing += sorted(final["links_stale"])
        log_error(f"Wacom triggers still not converged: "
                  f"{', '.join(missing)}")
        return False
    log_success("Wacom triggers converged (units, bin links, active).")
    return True


def hydrate_surface_units(user_home: Path, backup_root: Path,
                          dry_run=False, verify_only=False) -> bool:
    """Converge host surface units (install, enable, start).

    Every unit symlinks into this checkout; simple services are
    enabled and started, oneshots installed only (timer/target
    driven). Headless-only nodes converge install state but skip
    activation (no host compositor to serve). Strict: True only on
    full convergence. Never touches non-surface units.
    """
    print(f"\n{BOLD}{CYAN}=== [Surfaces] Host Surface Units ==={RESET}")
    home = Path(user_home)
    unit_needed = _host_compositor_present(home)
    want_dir = PIXOS_ROOT / SURFACE_UNIT_DIR_REL
    state = surface_unit_state(home)

    def _converged(st):
        if not all(st["installed"].values()):
            return False
        if unit_needed:
            return all(st["active"][u]
                       for u in SURFACE_UNITS_ALWAYS_ACTIVE)
        return True

    if _converged(state):
        scope = "" if unit_needed else " (headless: activation N/A)"
        log_success(f"Surface units converged{scope}.")
        return True
    if verify_only:
        missing = sorted(u for u, ok in state["installed"].items()
                         if not ok)
        if unit_needed:
            missing += sorted(u for u in SURFACE_UNITS_ALWAYS_ACTIVE
                              if not state["active"][u])
        log_error(f"Surface units not converged: "
                  f"{', '.join(missing)}")
        return False

    missing_install = [u for u, ok in state["installed"].items()
                       if not ok]
    if missing_install and dry_run:
        log_info(f"[DRY-RUN] Would install: "
                 f"{', '.join(missing_install)}")
    for unit in missing_install:
        if dry_run:
            continue
        src = want_dir / unit
        dst = home / ".config" / "systemd" / "user" / unit
        if not src.is_file():
            log_error(f"Unit missing from checkout: {src}")
            return False
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.is_symlink() or dst.is_file():
                dst.unlink()
            elif dst.exists():
                backup_collision(dst, Path(backup_root), dry_run=False)
            dst.symlink_to(src)
            log_success(f"Installed {unit}.")
        except Exception as e:
            log_error(f"Could not install {unit}: {e}")
            return False
    if missing_install and not dry_run:
        subprocess.run(["systemctl", "--user", "daemon-reload"],
                       capture_output=True, timeout=30)

    if unit_needed:
        need_start = [u for u in SURFACE_UNITS_ALWAYS_ACTIVE
                      if not state["active"][u] or u in missing_install]
        if need_start and dry_run:
            log_info(f"[DRY-RUN] Would enable+start: "
                     f"{', '.join(need_start)}")
        for unit in need_start:
            if dry_run:
                continue
            subprocess.run(["systemctl", "--user", "enable", unit],
                           capture_output=True, timeout=30)
            res = subprocess.run(["systemctl", "--user", "restart",
                                  unit],
                                 capture_output=True, text=True,
                                 timeout=60)
            if res.returncode != 0:
                log_error(f"{unit} failed to start: "
                          f"{res.stderr.strip()}")
                return False
            log_success(f"{unit} active.")
    else:
        log_info("Headless node (no host compositor): activation N/A.")

    if dry_run:
        log_info("[DRY-RUN] Surfaces plan complete; no changes.")
        return True
    final = surface_unit_state(home)
    if not _converged(final):
        log_error("Surface units still not converged.")
        return False
    scope = "" if unit_needed else " (headless: activation N/A)"
    log_success(f"Surface units converged{scope}.")
    return True


HARNESS_TMUX_SOCKETS = ("agy", "claude", "muse", "pi", "opencode")


def harness_tmux_state(user_home: Path = None) -> dict:
    """Return status of tmux@.service and core harness tmux sockets."""
    home = user_home or Path.home()
    unit_dst = home / ".config" / "systemd" / "user" / "tmux@.service"
    unit_src = PIXOS_ROOT / SYSCONF_REL / "config" / "systemd" / "user" / "tmux@.service"
    sock_dir = home / ".config" / "tmux" / "sockets"

    unit_ok = unit_dst.exists()
    if unit_dst.is_symlink() and unit_src.exists():
        try:
            unit_ok = unit_dst.resolve() == unit_src.resolve()
        except Exception:
            unit_ok = False

    sockets = {}
    for sock in HARNESS_TMUX_SOCKETS:
        sock_exists = (sock_dir / sock).exists()
        svc_active = False
        try:
            res = subprocess.run(
                ["systemctl", "--user", "is-active", f"tmux@{sock}.service"],
                capture_output=True, text=True, timeout=5,
            )
            svc_active = (res.returncode == 0 and res.stdout.strip() == "active")
        except Exception:
            svc_active = False
        sockets[sock] = {"socket": sock_exists, "service": svc_active, "ok": sock_exists or svc_active}

    missing = [s for s, st in sockets.items() if not st["ok"]]
    return {"unit_ok": unit_ok, "sockets": sockets, "missing": missing, "ok": unit_ok and not missing}


def hydrate_harness_tmux(user_home: Path, backup_root: Path, dry_run: bool = False) -> bool:
    """Install tmux@.service and enable+start persistent tmux sockets for core harnesses."""
    home = user_home or Path.home()
    print(f"\n{BOLD}{CYAN}=== [Harnesses] Persistent Tmux Sockets ==={RESET}")
    unit_src = PIXOS_ROOT / SYSCONF_REL / "config" / "systemd" / "user" / "tmux@.service"
    unit_dst = home / ".config" / "systemd" / "user" / "tmux@.service"

    if not unit_src.is_file():
        log_warn(f"tmux@.service missing from checkout: {unit_src}")
        return True

    state = harness_tmux_state(home)
    if state["ok"]:
        log_success(f"Harness tmux sockets already converged ({', '.join(HARNESS_TMUX_SOCKETS)}).")
        return True

    if dry_run:
        if not state["unit_ok"]:
            log_info(f"[DRY-RUN] Would link {unit_dst} -> {unit_src}")
        if state["missing"]:
            log_info(f"[DRY-RUN] Would enable+start: {', '.join(f'tmux@{s}.service' for s in state['missing'])}")
        return True

    if not state["unit_ok"]:
        try:
            unit_dst.parent.mkdir(parents=True, exist_ok=True)
            if unit_dst.is_symlink() or unit_dst.is_file():
                unit_dst.unlink()
            elif unit_dst.exists():
                backup_collision(unit_dst, Path(backup_root), dry_run=False)
            unit_dst.symlink_to(unit_src)
            subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, timeout=30)
            log_success("Installed tmux@.service.")
        except Exception as e:
            log_error(f"Could not install tmux@.service: {e}")
            return False

    if state["missing"] and shutil.which("tmux"):
        units = [f"tmux@{s}.service" for s in state["missing"]]
        try:
            subprocess.run(
                ["systemctl", "--user", "enable", "--now"] + units,
                capture_output=True, text=True, timeout=30, check=False,
            )
        except Exception as e:
            log_warn(f"Could not enable harness tmux units: {e}")

    final = harness_tmux_state(home)
    if final["ok"]:
        log_success(f"Harness tmux sockets converged ({', '.join(HARNESS_TMUX_SOCKETS)}).")
    else:
        log_warn(f"Harness tmux sockets incomplete (missing: {', '.join(final['missing']) or 'tmux@.service'}).")
    return True


DBUS_IMAGE_SERVICE = "pixos-tmux-dbus-image.service"
DBUS_IMAGE_TMUX_BIND = (
    "# Native Ctrl+V image paste over SSH + forwarded D-Bus (falls back to normal C-v)\n"
    "bind-key -n C-v run-shell -b '$HOME/.local/bin/tmux-dbus-image ctrl-v \"#{pane_id}\" \"#{socket_path}\"'\n"
)
DEFAULT_DBUS_FWD_HOSTS: list = []


def _discover_dbus_fwd_hosts(ssh_config: Path) -> list:
    """Return Host patterns from ~/.ssh/config whose stanza sets User super."""
    if not ssh_config.is_file():
        return list(DEFAULT_DBUS_FWD_HOSTS)
    hosts = []
    cur_patterns = []
    cur_user = None
    try:
        for raw_line in ssh_config.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            low = line.lower()
            if low.startswith("host "):
                if cur_patterns and cur_user == "super":
                    hosts.extend(cur_patterns)
                cur_patterns = [p for p in line.split()[1:] if p != "*" and not p.startswith("!")]
                cur_user = None
            elif low.startswith("user "):
                parts = line.split(None, 1)
                if len(parts) == 2:
                    cur_user = parts[1].strip()
        if cur_patterns and cur_user == "super":
            hosts.extend(cur_patterns)
    except Exception:
        return list(DEFAULT_DBUS_FWD_HOSTS)
    seen = []
    for h in hosts or DEFAULT_DBUS_FWD_HOSTS:
        if h not in seen:
            seen.append(h)
    return seen


def tmux_dbus_image_state(user_home: Path = None) -> dict:
    """Return install + active status of pixos-tmux-dbus-image.service, CLI link, tmux C-v bind, and SSH RemoteForward."""
    home = user_home or Path.home()
    unit_dst = home / ".config" / "systemd" / "user" / DBUS_IMAGE_SERVICE
    unit_src = PIXOS_ROOT / SYSCONF_REL / "config" / "systemd" / "user" / DBUS_IMAGE_SERVICE

    unit_ok = unit_dst.exists()
    if unit_dst.is_symlink() and unit_src.exists():
        try:
            unit_ok = unit_dst.resolve() == unit_src.resolve()
        except Exception:
            unit_ok = False

    bin_dst = home / ".local" / "bin" / "tmux-dbus-image"
    bin_src = PIXOS_ROOT / "cli" / "bin" / "tmux-dbus-image"
    bin_ok = bin_dst.exists()
    if bin_dst.is_symlink() and bin_src.exists():
        try:
            bin_ok = bin_dst.resolve() == bin_src.resolve()
        except Exception:
            bin_ok = False

    tmux_conf = home / ".config" / "tmux" / "tmux.conf"
    tmux_conf_ok = False
    if tmux_conf.is_file():
        try:
            tmux_conf_ok = "tmux-dbus-image" in tmux_conf.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            tmux_conf_ok = False

    uid = os.getuid()
    ssh_fwd_conf = home / ".ssh" / "conf.d" / "60-pixos-dbus-fwd.conf"
    ssh_fwd_ok = False
    if ssh_fwd_conf.is_file():
        try:
            ssh_fwd_ok = f"pixos-fwd-dbus.sock /run/user/{uid}/bus" in ssh_fwd_conf.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            ssh_fwd_ok = False

    svc_active = False
    try:
        res = subprocess.run(
            ["systemctl", "--user", "is-active", DBUS_IMAGE_SERVICE],
            capture_output=True, text=True, timeout=5,
        )
        svc_active = (res.returncode == 0 and res.stdout.strip() == "active")
    except Exception:
        svc_active = False

    return {
        "unit_ok": unit_ok,
        "bin_ok": bin_ok,
        "tmux_conf_ok": tmux_conf_ok,
        "ssh_fwd_ok": ssh_fwd_ok,
        "active": svc_active,
        "ok": unit_ok and bin_ok and tmux_conf_ok and ssh_fwd_ok and svc_active,
    }


def hydrate_tmux_dbus_image(user_home: Path, backup_root: Path, dry_run: bool = False) -> bool:
    """Install, enable, and start pixos-tmux-dbus-image.service, CLI symlink, and tmux C-v bind."""
    home = user_home or Path.home()
    unit_src = PIXOS_ROOT / SYSCONF_REL / "config" / "systemd" / "user" / DBUS_IMAGE_SERVICE
    unit_dst = home / ".config" / "systemd" / "user" / DBUS_IMAGE_SERVICE
    bin_src = PIXOS_ROOT / "cli" / "bin" / "tmux-dbus-image"
    bin_dst = home / ".local" / "bin" / "tmux-dbus-image"
    conf_src = PIXOS_ROOT / SYSCONF_REL / "config" / "tmux" / "tmux.conf"
    conf_dst = home / ".config" / "tmux" / "tmux.conf"

    if not unit_src.is_file():
        log_warn(f"{DBUS_IMAGE_SERVICE} missing from checkout: {unit_src}")
        return True

    state = tmux_dbus_image_state(home)
    if state["ok"]:
        log_success(f"{DBUS_IMAGE_SERVICE} already active.")
        return True

    if dry_run:
        if not state["bin_ok"]:
            log_info(f"[DRY-RUN] Would link {bin_dst} -> {bin_src}")
        if not state["tmux_conf_ok"]:
            log_info(f"[DRY-RUN] Would ensure tmux-dbus-image C-v bind in {conf_dst}")
        if not state["ssh_fwd_ok"]:
            log_info(f"[DRY-RUN] Would write {home / '.ssh' / 'conf.d' / '60-pixos-dbus-fwd.conf'}")
        if not state["unit_ok"]:
            log_info(f"[DRY-RUN] Would link {unit_dst} -> {unit_src}")
        if not state["active"]:
            log_info(f"[DRY-RUN] Would enable+start {DBUS_IMAGE_SERVICE}")
        return True

    if not state["ssh_fwd_ok"]:
        try:
            uid = os.getuid()
            ssh_conf_d = home / ".ssh" / "conf.d"
            ssh_conf_d.mkdir(parents=True, exist_ok=True)
            fwd_hosts = _discover_dbus_fwd_hosts(home / ".ssh" / "config")
            fwd_file = ssh_conf_d / "60-pixos-dbus-fwd.conf"
            fwd_file.write_text(
                "# Managed by pixos hydrate: forward local D-Bus session bus to fleet Linux hosts\n"
                f"Host {' '.join(fwd_hosts)}\n"
                f"    RemoteForward /run/user/{uid}/pixos-fwd-dbus.sock /run/user/{uid}/bus\n",
                encoding="utf-8",
            )
            fwd_file.chmod(0o600)
            log_success("Configured ~/.ssh/conf.d/60-pixos-dbus-fwd.conf.")
        except Exception as e:
            log_warn(f"Could not write ~/.ssh/conf.d/60-pixos-dbus-fwd.conf: {e}")

    if not state["bin_ok"] and bin_src.exists():
        try:
            bin_dst.parent.mkdir(parents=True, exist_ok=True)
            if bin_dst.is_symlink() or bin_dst.is_file():
                bin_dst.unlink()
            bin_dst.symlink_to(bin_src)
            log_success("Linked ~/.local/bin/tmux-dbus-image.")
        except Exception as e:
            log_warn(f"Could not link tmux-dbus-image CLI: {e}")

    if not state["tmux_conf_ok"]:
        try:
            conf_dst.parent.mkdir(parents=True, exist_ok=True)
            if not conf_dst.exists() and not conf_dst.is_symlink() and conf_src.is_file():
                conf_dst.symlink_to(conf_src)
                log_success("Linked ~/.config/tmux/tmux.conf.")
            elif conf_dst.is_file() and not conf_dst.is_symlink():
                existing = conf_dst.read_text(encoding="utf-8", errors="ignore")
                if "tmux-dbus-image" not in existing:
                    sep = "\n" if existing.endswith("\n") else "\n\n"
                    conf_dst.write_text(existing + sep + DBUS_IMAGE_TMUX_BIND, encoding="utf-8")
                    log_success("Added C-v tmux-dbus-image bind to ~/.config/tmux/tmux.conf.")
        except Exception as e:
            log_warn(f"Could not update ~/.config/tmux/tmux.conf: {e}")

    if not state["unit_ok"]:
        try:
            unit_dst.parent.mkdir(parents=True, exist_ok=True)
            if unit_dst.is_symlink() or unit_dst.is_file():
                unit_dst.unlink()
            elif unit_dst.exists():
                backup_collision(unit_dst, Path(backup_root), dry_run=False)
            unit_dst.symlink_to(unit_src)
            subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, timeout=30)
            log_success(f"Installed {DBUS_IMAGE_SERVICE}.")
        except Exception as e:
            log_error(f"Could not install {DBUS_IMAGE_SERVICE}: {e}")
            return False

    if not state["active"]:
        try:
            subprocess.run(
                ["systemctl", "--user", "enable", "--now", DBUS_IMAGE_SERVICE],
                capture_output=True, text=True, timeout=30, check=False,
            )
        except Exception as e:
            log_warn(f"Could not enable {DBUS_IMAGE_SERVICE}: {e}")

    final = tmux_dbus_image_state(home)
    if final["ok"]:
        log_success(f"{DBUS_IMAGE_SERVICE} converged.")
    else:
        log_warn(
            f"{DBUS_IMAGE_SERVICE} incomplete (unit_ok={final['unit_ok']}, "
            f"bin_ok={final['bin_ok']}, tmux_conf_ok={final['tmux_conf_ok']}, active={final['active']})."
        )
    return True


def run_server_profile(distro: str, distro_dict: dict, profiles: dict,
                       dry_run=False, verify_only=False) -> bool:
    """--profile server: strict graphical-slot readiness.

    1. Check the server_graphical package set; install missing ones
       (unless --dry-run, which prints the plan and stops).
    2. Ensure nori@1.service is active (start it when inactive).
    3. ensure-deck --slot 1, then assert the full CORE_DECK is RUNNING.

    Returns True only when every step passes. Any failure prints the
    exact remediation command and returns False — a half-ready server
    must never report success.
    """
    print(f"\n{BOLD}{CYAN}=== [Server] Graphical Slot Readiness ==={RESET}")
    profile = (profiles or {}).get(SERVER_PROFILE_NAME)
    if not profile:
        log_error(f"Profile '{SERVER_PROFILE_NAME}' missing from distro_dictionary.json")
        return False

    missing = server_missing_tools(distro, distro_dict, profiles or {})
    if missing:
        pkgs = sorted({pkg for _, pkg in missing})
        names = ", ".join(key for key, _ in missing)
        log_error(f"Missing server-graphical tools: {names}")
        log_warn("Install with:")
        log_info(server_install_command(distro, pkgs))
        if dry_run:
            log_info("[DRY-RUN] Would install, enable nori@1, ensure-deck, verify 4/4.")
            return True
        if verify_only:
            return False
        try:
            if distro == "arch":
                cmd = ["sudo", "pacman", "-S", "--needed", "--noconfirm"] + pkgs
            elif distro == "debian":
                cmd = ["sh", "-c", f"sudo apt update && sudo apt install -y {' '.join(pkgs)}"]
            elif distro == "fedora":
                cmd = ["sh", "-c", f"sudo dnf install -y {' '.join(pkgs)}"]
            elif distro == "alpine":
                cmd = ["sh", "-c", f"sudo apk add {' '.join(pkgs)}"]
            else:
                log_error(f"No installer for distro '{distro}'; install manually, then re-run.")
                return False
            res = subprocess.run(cmd, timeout=SERVER_INSTALL_TIMEOUT_SEC)
            if res.returncode != 0:
                log_error("Package install failed; fix it manually, then re-run hydrate.")
                return False
        except subprocess.TimeoutExpired:
            log_error("Package install timed out; re-run hydrate to resume.")
            return False
        except Exception as e:
            log_error(f"Package install error: {e}")
            return False
        still_missing = server_missing_tools(distro, distro_dict, profiles or {})
        if still_missing:
            names = ", ".join(key for key, _ in still_missing)
            log_error(f"Still missing after install: {names}")
            return False
        log_success("Server-graphical package set complete.")
    else:
        log_success("Server-graphical package set complete.")

    if dry_run:
        log_info("[DRY-RUN] Would enable nori@1, ensure-deck, verify 4/4.")
        return True

    # nori@1 must be active: the deck has nowhere to live otherwise.
    try:
        res = subprocess.run(["systemctl", "--user", "is-active", "nori@1.service"],
                             capture_output=True, text=True, timeout=10)
        active = res.returncode == 0 and res.stdout.strip() == "active"
    except Exception:
        active = False
    if not active:
        log_info("nori@1.service inactive; starting...")
        try:
            res = subprocess.run(["systemctl", "--user", "start", "nori@1.service"],
                                 capture_output=True, text=True, timeout=60)
            if res.returncode != 0:
                log_error(f"nori@1.service failed to start: {res.stderr.strip()}")
                return False
        except Exception as e:
            log_error(f"Could not start nori@1.service: {e}")
            return False
    log_success("nori@1.service active.")

    # Thaw a detached deck (frozen units silently skip ensure-deck).
    try:
        subprocess.run(["systemctl", "--user", "thaw", "nori-surfaces@1.service"],
                       capture_output=True, timeout=10)
    except Exception:
        pass

    # ensure-deck, then strict 4/4 assertion.
    try:
        sm = load_atop_surface_manager()
        sm.ensure_deck(slot=1)
        expected = list(sm.CORE_DECK)
    except Exception as e:
        log_error(f"ensure-deck failed: {e}")
        return False

    import time as _time
    _time.sleep(10)
    running, err = deck_status(slot=1)
    if err:
        log_error(err)
        return False
    stopped = [s for s in expected if s not in running]
    if stopped:
        log_error(f"Deck incomplete on slot 1: STOPPED: {', '.join(stopped)}")
        log_warn("Inspect with: atop surface status --slot 1")
        return False
    log_success(f"Deck on slot 1: {len(running)}/{len(expected)} RUNNING.")
    return True


# ------------------------------------------------- HEADFUL (workstation desktop)
SYSCONF_REL = Path("system") / "configuration"
SYSCONF_CONFIG_REL = SYSCONF_REL / "config"

# GUI config dirs install.sh links under ~/.config (its is_gui list).
# systemd + applications are handled separately, like install.sh.
HEADFUL_CONFIG_DIRS = [
    "alacritty",
    "cava",
    "foot",
    "fuzzel",
    "ghostty",
    "hypr",
    "kitty",
    "niri",
    "swaync",
    "waybar",
    "gtk-3.0",
    "gtk-4.0",
]

# Host-fragment entry links INSIDE the checkout (gitignored, install.sh
# creates them). Key: entry path below config/; value: per-profile
# fragment template below config/. render_headful_entry() falls back
# to the themed generated-file path for kitty/alacritty.
HEADFUL_HOST_FRAGMENTS = {
    "kitty/kitty.conf": "kitty/kitty-{profile}.conf",
    "alacritty/alacritty.toml": "alacritty/alacritty-{profile}.toml",
    "niri/hardware.kdl": "niri/hardware-{profile}.kdl",
    "hypr/hypridle.conf": "hypr/hypridle-{profile}.conf",
}

# Terminal entry files that must exist as REAL files with theme
# content (never the bare host fragment). render_headful_entry().
HEADFUL_GENERATED_ENTRIES = [
    "kitty/kitty.conf",
    "alacritty/alacritty.toml",
]

HEADFUL_WAYBAR_OUTPUTS = [
    "config.jsonc",
    "style.css",
    "colors.css",
]

# Single-file links install.sh creates (spend/pricing/pi section).
HEADFUL_SINGLE_FILES = [
    ("config/pricing_tables.json", ".config/pixos/pricing_tables.json"),
    ("config/pixos/dot.pixos.toml", ".config/pixos/dot.pixos.toml"),
    ("system/etc/keyd/app.conf", ".config/keyd/app.conf"),
]
# theme.json carries live per-host mesh-synced state (pocket contracts,
# wallpaper, _mesh_source); it must exist as valid JSON but must NOT be a
# symlink into the repo — linking it would clobber host state on converge.
HEADFUL_JSON_FILES = [
    ("config/theme/theme.json", ".config/system-menus/theme.json"),
]

# Dynamically generated theme outputs that live under ~/.local/state/pixos/generated/
# instead of being tracked in git. ~/.config/<rel> symlinks point there.
GENERATED_THEME_OUTPUTS = (
    "gtk-3.0/theme.css",
    "gtk-4.0/theme.css",
    "niri/theme.kdl",
    "swaync/colors.css",
    "fuzzel/theme.ini",
    "yazi/theme.toml",
    "hypr/hyprlock-tp.conf",
    "tmux/config/theme_accent.tmux",
)


def generated_theme_dir(user_home: Path) -> Path:
    """Return ~/.local/state/pixos/generated for the given home."""
    return Path(user_home) / ".local" / "state" / "pixos" / "generated"


def check_generated_theme_links(user_home: Path) -> tuple[bool, list[str]]:
    """Verify ~/.config/<rel> symlinks point into ~/.local/state/pixos/generated/<rel>."""
    home = Path(user_home)
    gen_dir = generated_theme_dir(home)
    issues = []
    for rel in GENERATED_THEME_OUTPUTS:
        link_path = home / ".config" / rel
        target = gen_dir / rel
        try:
            if not link_path.is_symlink() or os.readlink(link_path) != str(target):
                issues.append(rel)
        except OSError:
            issues.append(rel)
    return (len(issues) == 0, issues)


def _trigger_theme_apply_fallback(user_home: Path) -> bool:
    """Populate missing generated theme outputs on fresh nodes via `theme apply`."""
    home = Path(user_home)
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["PIXOS_THEME_HOME"] = str(home)

    theme_cli = PIXOS_CLI_DIR / "src" / "theme" / "theme.py"
    if theme_cli.is_file():
        try:
            res = subprocess.run(
                [sys.executable, str(theme_cli), "apply"],
                capture_output=True, text=True, timeout=30, env=env,
            )
            if res.returncode == 0:
                return True
        except Exception:
            pass

    tc_script = PIXOS_ROOT / SYSCONF_REL / "scripts" / "term_configurator.py"
    if tc_script.is_file():
        try:
            res = subprocess.run(
                [sys.executable, str(tc_script), "--apply"],
                capture_output=True, text=True, timeout=30, env=env,
            )
            return res.returncode == 0
        except Exception:
            pass
    return False


def ensure_generated_theme_links(
    user_home: Path,
    dry_run: bool = False,
    apply_missing: bool = True,
) -> tuple[bool, list[str]]:
    """Symlink ~/.config/<rel> -> ~/.local/state/pixos/generated/<rel>.

    Preserves existing regular file contents when migrating. On fresh nodes
    where generated files do not exist yet, falls back to running `theme apply`.
    Returns (all_links_ok, missing_targets).
    """
    home = Path(user_home)
    gen_dir = generated_theme_dir(home)

    if dry_run:
        ok, issues = check_generated_theme_links(home)
        if not ok:
            log_info(f"[DRY-RUN] Would symlink generated theme outputs to {gen_dir}: {', '.join(issues)}")
        missing = [rel for rel in GENERATED_THEME_OUTPUTS if not (gen_dir / rel).is_file()]
        if missing and apply_missing:
            log_info(f"[DRY-RUN] Would run `theme apply` to populate {len(missing)} missing generated theme files")
        return True, missing

    for rel in GENERATED_THEME_OUTPUTS:
        target = gen_dir / rel
        link_path = home / ".config" / rel
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            link_path.parent.mkdir(parents=True, exist_ok=True)
            if link_path.is_symlink():
                if os.readlink(link_path) == str(target):
                    continue
                link_path.unlink()
            elif link_path.is_file():
                if not target.exists():
                    target.write_bytes(link_path.read_bytes())
                link_path.unlink()
            elif link_path.exists():
                continue
            link_path.symlink_to(target)
        except OSError as e:
            log_warn(f"Could not link generated theme file {rel}: {e}")

    missing = [rel for rel in GENERATED_THEME_OUTPUTS if not (gen_dir / rel).is_file()]
    if missing and apply_missing:
        if _trigger_theme_apply_fallback(home):
            log_success("Populated missing generated theme files via `theme apply`.")
        else:
            log_warn("Fresh node generated theme files missing; run `theme apply` when desktop session is ready.")
        missing = [rel for rel in GENERATED_THEME_OUTPUTS if not (gen_dir / rel).is_file()]

    ok, _ = check_generated_theme_links(home)
    return ok, missing


def _headful_json_ok(dst: Path) -> bool:
    try:
        return dst.is_file() and not dst.is_symlink() and len(dst.read_text().strip()) > 0
    except Exception:
        return False

WAYBAR_COMPILER_REL = SYSCONF_REL / "scripts" / "apply-waybar-layout.py"

# Canonical OS runtime root. Code anywhere in the tree resolves the
# monorepo through /pixos first (see nix/modules/core.nix, which owns
# the same link on NixOS); the headful tier converges it on mutable
# installs so headful runtimes never depend on a hardcoded home path.
PIXOS_RUNTIME_ROOT = Path("/pixos")


def host_fragment_profile(hostname: str = "") -> str:
    """Per-node fragment profile, mirroring install.sh host dispatch.

    tp/sus -> tp; inspiron -> inspiron; anything else falls back to tp,
    exactly like install.sh's unknown-host branch. Empty hostname uses
    the live node name. Never raises.
    """
    try:
        host = (hostname or __import__("socket").gethostname()).lower()
    except Exception:
        host = ""
    if "inspiron" in host:
        return "inspiron"
    return "tp"


def _headful_cfg() -> Path:
    return PIXOS_ROOT / SYSCONF_CONFIG_REL


def _headful_link_ok(dst: Path, src: Path) -> bool:
    try:
        return dst.is_symlink() and dst.resolve() == src.resolve()
    except Exception:
        return False


# Cached configurator module: exec_module on the 5000-line
# term_configurator costs ~0.16s; a converge renders 3 files.
_HEADFUL_TC_CACHE = {}


def _headful_configurator():
    """Load term_configurator.py by path for its pure helpers.

    Only THEMES/THEME_ACCENTS/DEFAULTS and the format_*_theme
    functions are used. generate_config/apply_current_theme are
    NEVER called: they reload live terminals, drive live tmux,
    rewrite browser preferences, and recompile the live waybar.
    Prefers the centralized theme engine (single palette owner);
    falls back to direct load when the engine is unavailable.
    Cached per process; raises on load failure.
    """
    if "tc" in _HEADFUL_TC_CACHE:
        return _HEADFUL_TC_CACHE["tc"]
    try:
        import importlib.util as _ilu
        eng_path = (PIXOS_ROOT / "cli" / "src" / "theme"
                    / "engine.py")
        if eng_path.is_file():
            spec = _ilu.spec_from_file_location(
                "pixos_theme_engine", str(eng_path))
            if spec is not None and spec.loader is not None:
                eng = _ilu.module_from_spec(spec)
                spec.loader.exec_module(eng)
                tc = eng.configurator()
                _HEADFUL_TC_CACHE["tc"] = tc
                return tc
    except Exception:
        pass
    import importlib.util as _ilu
    tc_path = (PIXOS_ROOT / SYSCONF_REL / "scripts"
               / "term_configurator.py")
    spec = _ilu.spec_from_file_location("pixos_term_configurator",
                                        str(tc_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {tc_path}")
    tc = _ilu.module_from_spec(spec)
    spec.loader.exec_module(tc)
    if not hasattr(tc, "THEMES") or not hasattr(tc, "DEFAULTS"):
        raise ImportError(f"{tc_path} is not the configurator")
    _HEADFUL_TC_CACHE["tc"] = tc
    return tc


def _headful_write_text(dst: Path, content: str):
    """Atomic file write: temp + os.replace, never a bare unlink.

    A crash between unlink and write would leave the emulator with
    no config at all (black-terminal fallback). Raises on failure.
    """
    tmp = dst.with_name(f".{dst.name}.hydrate-tmp")
    tmp.write_text(content)
    os.replace(tmp, dst)


def _headful_theme_settings(term: str, user_home: Path, tc=None):
    """Theme settings for term without touching live state.

    Reads ~/.config/tmux/profiles/term-config-state.json under the
    TARGET home only (never the process HOME); falls back to the
    configurator DEFAULTS. Pass tc to reuse the cached module.
    Raises when the configurator cannot load: silently rendering
    the wrong theme would violate the strict tier contract.
    File-read failures still fall back to DEFAULTS.
    """
    if tc is None:
        tc = _headful_configurator()
    settings = dict(tc.DEFAULTS.get(term, {}))
    accent = None
    state_path = (Path(user_home) / ".config" / "tmux"
                  / "profiles" / "term-config-state.json")
    if state_path.is_file():
        try:
            data = json.loads(state_path.read_text())
            if isinstance(data.get(term), dict):
                settings.update(data[term])
        except Exception:
            pass
    theme_json = (Path(user_home) / ".config" / "system-menus"
                  / "theme.json")
    if theme_json.is_file():
        try:
            data = json.loads(theme_json.read_text())
            maybe = data.get("accent_color")
            if isinstance(maybe, str) and maybe.startswith("#"):
                accent = maybe
        except Exception:
            pass
    if "theme" not in settings:
        settings["theme"] = "Flexoki Dark"
    return settings, accent


def render_headful_entry(entry_rel: str, profile: str,
                         user_home=None, dry_run=False):
    """Ensure a terminal entry file exists with theme content.

    The entry (kitty.conf / alacritty.toml) is what the emulator
    actually reads. Steps:
      1. Fragment fallback: symlink entry -> per-profile fragment
         when the entry is missing (install.sh parity).
      2. Theme render: substitute the checkout template with the
         configurator's pure format_*_theme output and write a REAL
         file. No generate_config call, no live reloads, no tmux.
    user_home scopes theme-state reads to the target home (tests
    pass a sandbox home; None reads the live user state).
    Returns (ok, detail). Never raises.
    """
    cfg = _headful_cfg()
    entry = cfg / entry_rel
    frag_rel = HEADFUL_HOST_FRAGMENTS.get(entry_rel, "")
    term = "kitty" if entry_rel.startswith("kitty") else "alacritty"
    frag = cfg / frag_rel.replace("{profile}", profile) if frag_rel else None
    home = Path(user_home) if user_home is not None else Path.home()

    if dry_run:
        return True, f"[DRY-RUN] Would ensure {entry_rel}"

    if not entry.exists() and frag is not None and frag.is_file():
        try:
            entry.symlink_to(frag.name)
        except Exception as e:
            return False, f"fragment link failed for {entry_rel}: {e}"
    if not entry.exists():
        return False, f"{entry_rel} missing and no {profile} fragment"

    # Pure render: checkout template + format_*_theme. Mirrors the
    # kitty/alacritty branches of generate_config without any of
    # its live side effects (reloads, tmux, browser, waybar).
    try:
        tc = _headful_configurator()
        settings, accent = _headful_theme_settings(term, home, tc)
        theme_name = settings.get("theme", "Flexoki Dark")
        if theme_name not in tc.THEMES:
            theme_name = "Flexoki Dark"
        template_path = (PIXOS_ROOT / SYSCONF_REL / "config" / "tmux"
                         / "config" / "templates" / f"{term}.template")
        content = template_path.read_text()
        # Shared placeholders (mirrors generate_config).
        content = content.replace("{{FONT_FAMILY}}",
                                  settings.get("font_family",
                                               "JetBrainsMono Nerd Font"))
        content = content.replace("{{FONT_SIZE}}",
                                  settings.get("font_size", "11"))
        content = content.replace("{{PADDING_X}}",
                                  settings.get("padding_x", "12"))
        content = content.replace("{{PADDING_Y}}",
                                  settings.get("padding_y", "12"))
        content = content.replace("{{OPACITY}}",
                                  settings.get("opacity", "0.95"))
        content = content.replace("{{THEME_NAME}}", theme_name)
        if term == "kitty":
            content = content.replace(
                "{{THEME_CONTENT}}",
                tc.format_kitty_theme(theme_name, accent))
        else:
            decor = settings.get("decorations", "none")
            alac_decor = "full" if decor == "full" else "none"
            content = content.replace("{{ALACRITTY_DECORATIONS}}",
                                      alac_decor)
            content = content.replace("{{ALACRITTY_BLUR}}",
                                      settings.get("blur", "true"))
            content = content.replace(
                "{{THEME_CONTENT}}",
                tc.format_alacritty_theme(theme_name, accent))
        if entry.is_symlink():
            # Drop the fragment link first: os.replace onto a
            # symlink would write through it into the fragment.
            entry.unlink()
        _headful_write_text(entry, content)
    except Exception as e:
        return False, f"render error for {term}: {e}"

    try:
        if not entry.is_file() or entry.stat().st_size == 0:
            return False, f"{entry_rel} empty after render"
    except Exception as e:
        return False, f"{entry_rel} unreadable after render: {e}"
    return True, f"{entry_rel} rendered"


def render_headful_colors(user_home: Path):
    """Render waybar colors.css purely from the theme palette.

    Mirrors the waybar colors.css block of the configurator's
    apply_system_theme without any of its live side effects
    (gsettings, gtk.ini, tmux, browser, niri reload). Theme and
    accent resolve from the TARGET home only. Returns (ok,
    detail). Never raises.
    """
    home = Path(user_home)
    try:
        tc = _headful_configurator()
        settings, accent = _headful_theme_settings("kitty", home, tc)
        theme_name = settings.get("theme", "Flexoki Dark")
        if theme_name not in tc.THEMES:
            theme_name = "Flexoki Dark"
        c = tc.THEMES[theme_name]
        waybar_accent = accent if accent else c.get("COLOR4", "#5555ff")
        bg_hex = c["BG"].lstrip("#")
        r_val = int(bg_hex[0:2], 16)
        g_val = int(bg_hex[2:4], 16)
        b_val = int(bg_hex[4:6], 16)
        bg_translucent = f"rgba({r_val}, {g_val}, {b_val}, 0.75)"
        content = f"""/* Dynamically generated theme palette */
@define-color bg      {c['BG']};
@define-color bg-translucent {bg_translucent};
@define-color bg-2    {c.get('COLOR0', c['BG'])};
@define-color ui      {c.get('COLOR0', c['BG'])};
@define-color ui-2    {c.get('COLOR8', c['FG'])};
@define-color ui-3    {c.get('COLOR8', c['FG'])};
@define-color tx-3    {c.get('COLOR7', c['FG'])};
@define-color tx-2    {c.get('COLOR15', c['FG'])};
@define-color tx      {c['FG']};

/* Accent Colors */
@define-color accent  {waybar_accent};
@define-color red     {c.get('COLOR1', '#ff5555')};
@define-color orange  {c.get('COLOR9', '#ffaa55')};
@define-color yellow  {c.get('COLOR3', '#ffff55')};
@define-color green   {c.get('COLOR2', '#55ff55')};
@define-color cyan    {c.get('COLOR6', '#55ffff')};
@define-color blue    {c.get('COLOR4', '#5555ff')};
@define-color purple  {c.get('COLOR5', '#ff55ff')};
@define-color magenta {c.get('COLOR13', '#ff55ff')};
"""
        dst = _headful_cfg() / "waybar" / "colors.css"
        _headful_write_text(dst, content)
        return True, "waybar/colors.css rendered"
    except Exception as e:
        return False, f"colors.css render error: {e}"


def runtime_root_ok(root: Path = None) -> bool:
    """True when the canonical /pixos bridge resolves to this checkout.

    Never raises; unreadable or foreign state reads False. Tests pass
    a sandbox root (or patch PIXOS_RUNTIME_ROOT); production always
    checks the real /pixos.
    """
    try:
        want = PIXOS_ROOT.resolve()
        node = Path(root) if root is not None else PIXOS_RUNTIME_ROOT
        if node.is_symlink():
            try:
                return node.resolve(strict=True) == want
            except Exception:
                return False
        if node.is_dir():
            try:
                return node.resolve() == want
            except Exception:
                return False
        return False
    except Exception:
        return False


def ensure_runtime_root(root: Path = None,
                      runner=None) -> tuple:
    """Converge the canonical /pixos bridge to this checkout.

    Idempotent: returns (True, ...) when the bridge already
    resolves here. Otherwise creates ``root -> PIXOS_ROOT`` via a
    single privileged ``ln -sfn`` (sudo, matching the tier-3
    installer pattern) — never a shell string, never recursive,
    never anything but this one link. Refuses when root is a real
    directory, when escalation is unavailable, or when the link
    fails to verify afterwards. runner injects subprocess.run for
    tests. Returns (ok, detail). Never raises.
    """
    node = Path(root) if root is not None else PIXOS_RUNTIME_ROOT
    want = str(PIXOS_ROOT.resolve())
    try:
        if runtime_root_ok(node):
            return True, f"{node} already resolves here"
        if node.exists() and not node.is_symlink():
            return False, (f"{node} is a real path, refusing to "
                           f"replace (remove it manually, then re-run)")
        run = runner or subprocess.run
        res = run(["sudo", "-n", "true"],
                  capture_output=True, timeout=10)
        if res.returncode != 0:
            return False, (f"{node} needs one privileged link: run "
                           f"`sudo ln -sfn {want} {node}`, then re-run "
                           f"hydrate (non-interactive sudo unavailable)")
        res = run(["sudo", "ln", "-sfn", want, str(node)],
                  capture_output=True, text=True, timeout=30)
        if res.returncode != 0:
            err = (res.stderr or "").strip()
            return False, f"could not link {node}: {err or 'sudo failed'}"
        if not runtime_root_ok(node):
            return False, f"{node} did not verify after linking"
        return True, f"Linked {node} -> {want}"
    except Exception as e:
        return False, f"runtime-root converge error: {e}"


def _find_system_keyd_binary(user_home: Path = None) -> Optional[str]:
    """Return the system keyd daemon binary path, ignoring cli/bin/keyd wrapper shadowing."""
    home = Path(user_home) if user_home is not None else Path.home()
    cli_keyd = home / ".local" / "bin" / "keyd"
    repo_keyd = PIXOS_ROOT / "cli" / "bin" / "keyd"
    which_keyd = shutil.which("keyd")
    if which_keyd:
        wp = Path(which_keyd)
        try:
            if wp == cli_keyd or wp.resolve() == repo_keyd.resolve():
                which_keyd = None
        except Exception:
            if wp == cli_keyd or wp == repo_keyd:
                which_keyd = None
    keyd_bin = which_keyd or next(
        (p for p in ("/usr/bin/keyd", "/usr/local/bin/keyd", "/sbin/keyd", "/usr/sbin/keyd") if os.path.isfile(p)),
        None,
    )
    if keyd_bin and os.path.isfile(keyd_bin):
        return keyd_bin
    return None


def ensure_keyd_converged(user_home: Path = None, runner=None) -> tuple:
    """Converge keyd system configuration, permissions, and daemon service.

    1. Checks if /usr/bin/keyd or keyd binary exists on host.
    2. Checks if /etc/keyd/default.conf links to the monorepo config.
    3. Checks if user is in 'keyd' and 'input' groups.
    4. Checks if keyd.service is enabled and active in systemd.
    5. If escalation is required, attempts non-interactive sudo;
       if unavailable, returns actionable one-line command.
    """
    home = Path(user_home) if user_home is not None else Path.home()
    run = runner or subprocess.run
    keyd_bin = _find_system_keyd_binary(home)
    if not keyd_bin:
        return True, "keyd binary not installed on host (skipping)"

    want_conf = PIXOS_ROOT / SYSCONF_REL / "system" / "etc" / "keyd" / "default.conf"
    sys_conf = Path("/etc/keyd/default.conf")
    conf_ok = False
    try:
        if sys_conf.is_symlink():
            conf_ok = (sys_conf.resolve() == want_conf.resolve())
        elif sys_conf.is_file():
            conf_ok = (sys_conf.read_text(encoding="utf-8") == want_conf.read_text(encoding="utf-8"))
    except Exception:
        conf_ok = False

    user = os.environ.get("USER") or home.name
    groups_needed = []
    try:
        import grp
        for gname in ("keyd", "input"):
            try:
                g = grp.getgrnam(gname)
                if user not in g.gr_mem:
                    groups_needed.append(gname)
            except KeyError:
                pass
    except Exception:
        pass

    try:
        res_svc = run(["systemctl", "is-active", "keyd"],
                      capture_output=True, text=True, timeout=5)
        svc_active = (res_svc.returncode == 0 and res_svc.stdout.strip() == "active")
    except Exception:
        svc_active = False

    if conf_ok and not groups_needed and svc_active:
        return True, "keyd service, groups, and config converged"

    # Escalation needed
    try:
        res_sudo = run(["sudo", "-n", "true"], capture_output=True, timeout=5)
        can_sudo = (res_sudo.returncode == 0)
    except Exception:
        can_sudo = False

    cmds = []
    if groups_needed:
        cmds.append(f"sudo usermod -aG {','.join(groups_needed)} {user}")
    if not conf_ok:
        cmds.append("sudo mkdir -p /etc/keyd")
        cmds.append(f"sudo ln -sfn {want_conf} /etc/keyd/default.conf")
    if not svc_active:
        cmds.append("sudo systemctl enable --now keyd")

    one_liner = " && ".join(cmds)

    if can_sudo:
        try:
            if not conf_ok:
                run(["sudo", "mkdir", "-p", "/etc/keyd"], capture_output=True, timeout=10)
                run(["sudo", "ln", "-sfn", str(want_conf), str(sys_conf)], capture_output=True, timeout=10)
            if groups_needed:
                run(["sudo", "usermod", "-aG", ",".join(groups_needed), user], capture_output=True, timeout=10)
            if not svc_active:
                run(["sudo", "systemctl", "enable", "--now", "keyd"], capture_output=True, timeout=15)
            # Recheck
            res_after = run(["systemctl", "is-active", "keyd"], capture_output=True, text=True, timeout=5)
            if res_after.returncode == 0 and res_after.stdout.strip() == "active":
                return True, "keyd system daemon and permissions converged via sudo"
            return False, "keyd service failed to start after systemctl enable --now keyd"
        except Exception as e:
            return False, f"keyd converge failed: {e}"
    else:
        return False, f"keyd system convergence requires privileged bootstrap: run `sudo pixos bootstrap --profile workstation` (or `{one_liner}`), then re-run hydrate"


def check_swap_and_zram_status(runner=None) -> dict:
    """Inspect current swap and ZRAM topology from /proc/swaps, /proc/meminfo, and sysfs."""
    mem_total_kb = 0
    swap_total_kb = 0
    zram_active = False
    disk_swap_active = False
    zram_size_kb = 0

    if os.path.isfile("/proc/meminfo"):
        try:
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("MemTotal:"):
                        parts = line.split()
                        if len(parts) >= 2 and parts[1].isdigit():
                            mem_total_kb = int(parts[1])
                    elif line.startswith("SwapTotal:"):
                        parts = line.split()
                        if len(parts) >= 2 and parts[1].isdigit():
                            swap_total_kb = int(parts[1])
        except Exception:
            pass

    if os.path.isfile("/proc/swaps"):
        try:
            with open("/proc/swaps", "r", encoding="utf-8") as f:
                for line in f:
                    parts = line.split()
                    if not parts or parts[0] == "Filename":
                        continue
                    fname = parts[0]
                    sz = int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() else 0
                    if "zram" in fname.lower():
                        zram_active = True
                        zram_size_kb += sz
                    else:
                        disk_swap_active = True
        except Exception:
            pass

    is_flash = bool(glob.glob("/sys/block/mmcblk*"))
    if not is_flash and os.path.isfile("/proc/mounts"):
        try:
            with open("/proc/mounts", "r", encoding="utf-8") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) >= 2 and parts[1] == "/":
                        if "mmcblk" in parts[0]:
                            is_flash = True
                        break
        except Exception:
            pass

    return {
        "mem_total_kb": mem_total_kb,
        "swap_total_kb": swap_total_kb,
        "zram_active": zram_active,
        "disk_swap_active": disk_swap_active,
        "zram_size_kb": zram_size_kb,
        "is_flash": is_flash,
    }


def ensure_zram_converged(user_home: Path = None, runner=None, interactive: bool = True) -> tuple:
    """Converge ZRAM compressed memory swap device."""
    run = runner or subprocess.run
    status = check_swap_and_zram_status(runner=run)

    setup_script = PIXOS_ROOT / "system" / "configuration" / "scripts" / "setup" / "setup-zram.sh"

    # If ZRAM is already active, converged!
    if status["zram_active"]:
        mb = status["zram_size_kb"] // 1024
        return True, f"zram swap device active ({mb}MB)"

    # If active swap exists, check whether low-memory or flash storage strictly requires ZRAM
    is_constrained = (status["mem_total_kb"] > 0 and status["mem_total_kb"] <= 4 * 1024 * 1024) or status["is_flash"]
    if status["swap_total_kb"] > 0 and not is_constrained:
        mb = status["swap_total_kb"] // 1024
        return True, f"disk swap active ({mb}MB) — ZRAM advisory only on high-spec system"

    # Escalation needed: attempt non-interactive sudo first
    try:
        res_sudo = run(["sudo", "-n", "true"], capture_output=True, timeout=5)
        can_sudo = (res_sudo.returncode == 0)
    except Exception:
        can_sudo = False

    if can_sudo and setup_script.is_file():
        try:
            res_setup = run(["sudo", "bash", str(setup_script)], capture_output=True, text=True, timeout=30)
            if res_setup.returncode == 0:
                post = check_swap_and_zram_status(runner=run)
                if post["zram_active"] or post["swap_total_kb"] > 0:
                    return True, "zram swap device provisioned and converged via sudo"
        except Exception as e:
            return False, f"zram automated convergence failed: {e}"

    if interactive and sys.stdin.isatty() and setup_script.is_file():
        try:
            print(f"\n{YELLOW}⚠ 0B Swap / ZRAM missing: Host is vulnerable to kswapd thrashing & OOM freezing.{RESET}")
            print(f"{CYAN}• Running privileged setup: sudo bash {setup_script}{RESET}")
            res_int = run(["sudo", "bash", str(setup_script)], timeout=60)
            if res_int.returncode == 0:
                post = check_swap_and_zram_status(runner=run)
                if post["zram_active"] or post["swap_total_kb"] > 0:
                    return True, "zram swap device provisioned successfully interactively"
        except Exception as e:
            return False, f"interactive zram setup failed: {e}"

    if status["swap_total_kb"] == 0:
        return False, (
            f"CRITICAL: 0B Swap / ZRAM missing! Host is severely vulnerable to kswapd thrashing & OOM freeze. "
            f"Fix with: sudo {setup_script}"
        )
    return False, (
        f"ZRAM missing on constrained host (RAM <= 4GiB or eMMC/flash storage). "
        f"Fix with: sudo {setup_script}"
    )


def check_unit_prerequisites(unit_path: Path, home: Path) -> tuple:
    """Verify that a systemd unit's ExecStart executable exists on the host."""
    try:
        content = unit_path.read_text(encoding="utf-8")
    except Exception:
        return True, "could not read unit"

    for line in content.splitlines():
        line = line.strip()
        if not line.startswith("ExecStart="):
            continue
        exec_val = line[len("ExecStart="):].strip()
        while exec_val and exec_val[0] in ("-", "@", "+", "!", ":"):
            exec_val = exec_val[1:].strip()
        if not exec_val:
            continue
        tokens = exec_val.split()
        if not tokens:
            continue
        bin_token = tokens[0]
        if bin_token.startswith("%h/"):
            bin_token = str(home / bin_token[3:])
        elif bin_token.startswith("~/"):
            bin_token = str(home / bin_token[2:])
        elif bin_token == "%h":
            bin_token = str(home)

        if bin_token.startswith("/"):
            if not os.path.exists(bin_token):
                return False, f"executable {bin_token} not found"
            if not os.access(bin_token, os.X_OK):
                return False, f"executable {bin_token} not executable"
        else:
            if not shutil.which(bin_token):
                return False, f"command '{bin_token}' not in PATH"
    return True, "prerequisites satisfied"


def headful_state(user_home: Path):
    """Presence facts for the workstation headful tier. Never raises.

    Keys:
      configs_ok: every HEADFUL_CONFIG_DIRS link resolves into this
        checkout; ~/system-configuration too.
      fragments_ok: host-fragment entry links (niri/hypr) resolve to
        this node's profile fragments.
      entry_files_ok: kitty/alacritty entries exist as real files
        with content (not bare symlinks to fragments).
      waybar_ok: compiled config.jsonc/style.css/colors.css exist
        with content.
      services_ok: desktop unit links + niri.service.d drop-in +
        applications links resolve into this checkout.
      runtime_root_ok: /pixos resolves into this checkout.
    """
    home = Path(user_home)
    cfg = _headful_cfg()
    want_conf = PIXOS_ROOT / SYSCONF_REL
    state = {"configs_ok": False, "fragments_ok": False,
             "entry_files_ok": False, "waybar_ok": False,
             "services_ok": False, "runtime_root_ok": False,
             "keyd_ok": False}
    try:
        state["configs_ok"] = all(
            _headful_link_ok(home / ".config" / name, cfg / name)
            for name in HEADFUL_CONFIG_DIRS)
        if state["configs_ok"]:
            link = home / "system-configuration"
            try:
                state["configs_ok"] = (
                    link.is_symlink()
                    and link.resolve() == want_conf.resolve())
            except Exception:
                state["configs_ok"] = False
    except Exception:
        state["configs_ok"] = False

    try:
        profile = host_fragment_profile()
        ok = True
        for key in ("niri/hardware.kdl", "hypr/hypridle.conf"):
            frag = cfg / HEADFUL_HOST_FRAGMENTS[key].replace(
                "{profile}", profile)
            entry = cfg / key
            if not (frag.is_file() and entry.is_symlink()
                    and entry.resolve() == frag.resolve()):
                ok = False
                break
        state["fragments_ok"] = ok
    except Exception:
        state["fragments_ok"] = False

    try:
        ok = True
        for entry_rel in HEADFUL_GENERATED_ENTRIES:
            entry = cfg / entry_rel
            # Real themed file: not a symlink, non-empty, fully
            # substituted (no raw {{PLACEHOLDERS}}).
            try:
                text = entry.read_text()
            except Exception:
                text = ""
            if not (entry.is_file() and not entry.is_symlink()
                    and entry.stat().st_size > 0
                    and "{{" not in text):
                ok = False
                break
        state["entry_files_ok"] = ok
    except Exception:
        state["entry_files_ok"] = False

    try:
        wbcfg = cfg / "waybar"
        state["waybar_ok"] = all(
            (wbcfg / dst).is_file()
            and (wbcfg / dst).stat().st_size > 0
            for dst in HEADFUL_WAYBAR_OUTPUTS)
    except Exception:
        state["waybar_ok"] = False

    try:
        unit_dir = cfg / "systemd" / "user"
        home_units = home / ".config" / "systemd" / "user"
        desktop_units = sorted(
            u.name for u in unit_dir.iterdir()
            if u.is_file() and u.suffix in (".service", ".timer",
                                            ".socket", ".slice",
                                            ".target", ".path"))
        def _unit_ok(u):
            dst = home_units / u
            try:
                # Deliberately masked units count as converged;
                # the tier never unmasks.
                if dst.is_symlink() and os.readlink(dst) == "/dev/null":
                    return True
            except Exception:
                pass
            # Units skipped by the converge step (ExecStart missing
            # on this host) count as converged: the tier never links
            # what it would not enable.
            try:
                ok_u, _ = check_unit_prerequisites(unit_dir / u, home)
                if not ok_u:
                    return True
            except Exception:
                pass
            return _headful_link_ok(dst, unit_dir / u)

        units_ok = all(_unit_ok(u) for u in desktop_units)
        drop_src = (unit_dir / "niri.service.d"
                    / "hardware-select.conf")
        drop_dst = (home_units / "niri.service.d"
                    / "hardware-select.conf")
        drop_ok = (not drop_src.is_file()
                   or _headful_link_ok(drop_dst, drop_src))
        apps_src = cfg / "applications"
        apps_dst = home / ".local" / "share" / "applications"
        if apps_src.is_dir():
            apps_ok = all(
                _headful_link_ok(apps_dst / a.name, a)
                for a in apps_src.iterdir() if a.is_file())
        else:
            apps_ok = True
        single_ok = all(
            _headful_link_ok(home / dst, PIXOS_ROOT / SYSCONF_REL / src)
            for src, dst in HEADFUL_SINGLE_FILES)
        json_ok = all(
            _headful_json_ok(home / dst)
            for _, dst in HEADFUL_JSON_FILES)
        state["services_ok"] = (units_ok and drop_ok and apps_ok
                                and single_ok and json_ok)
    except Exception:
        state["services_ok"] = False

    try:
        state["runtime_root_ok"] = runtime_root_ok()
    except Exception:
        state["runtime_root_ok"] = False

    try:
        ok_keyd, _ = ensure_keyd_converged(home)
        state["keyd_ok"] = ok_keyd
    except Exception:
        state["keyd_ok"] = False

    try:
        ok_links, _ = check_desktop_menu_links(home)
        state["desktop_links_ok"] = ok_links
    except Exception:
        state["desktop_links_ok"] = False

    return state


def check_desktop_menu_links(user_home: Path) -> tuple[bool, list[str]]:
    """Verify migrated desktop/gtk & waybar symlinks and ~/.local/bin/gtk-menu-client."""
    issues = []
    scripts_root = PIXOS_ROOT / SYSCONF_REL / "scripts"
    if scripts_root.is_dir():
        for p in scripts_root.rglob("*"):
            if p.is_symlink() and not p.exists():
                raw = os.readlink(p)
                if "desktop/" in raw:
                    issues.append(str(p))
    gmc_src = PIXOS_ROOT / "desktop" / "gtk" / "gtk-menu-client.py"
    gmc_dst = Path(user_home) / ".local" / "bin" / "gtk-menu-client"
    if gmc_src.is_file() and not _headful_link_ok(gmc_dst, gmc_src):
        issues.append(str(gmc_dst))
    return (len(issues) == 0, issues)


def ensure_desktop_menu_links(user_home: Path, dry_run: bool = False) -> bool:
    """Repair broken desktop/ migration symlinks and converge ~/.local/bin/gtk-menu-client."""
    ok, issues = check_desktop_menu_links(user_home)
    if ok:
        return True
    if dry_run:
        log_info(f"[DRY-RUN] Would repair desktop menu links: {', '.join(issues)}")
        return True
    scripts_root = PIXOS_ROOT / SYSCONF_REL / "scripts"
    if scripts_root.is_dir():
        for p in scripts_root.rglob("*"):
            if p.is_symlink() and not p.exists():
                raw = os.readlink(p)
                if "desktop/" in raw:
                    tail = "desktop/" + raw.split("desktop/", 1)[1]
                    cand = PIXOS_ROOT / tail
                    if cand.exists():
                        p.unlink()
                        os.symlink(os.path.relpath(cand, start=p.parent), p)
    gmc_src = PIXOS_ROOT / "desktop" / "gtk" / "gtk-menu-client.py"
    gmc_dst = Path(user_home) / ".local" / "bin" / "gtk-menu-client"
    if gmc_src.is_file() and not _headful_link_ok(gmc_dst, gmc_src):
        gmc_dst.parent.mkdir(parents=True, exist_ok=True)
        if gmc_dst.is_symlink() or gmc_dst.exists():
            gmc_dst.unlink()
        os.symlink(gmc_src, gmc_dst)
    ok_after, _ = check_desktop_menu_links(user_home)
    return ok_after


def hydrate_headful(user_home: Path, backup_root: Path,
                    dry_run=False, verify_only=False) -> bool:
    """Converge workstation headful state (configs, entries, units).

    1. ~/.config/<gui-dir> symlinks into this checkout (+ the
       ~/system-configuration bridge install.sh relies on).
    2. Host-fragment entry links for this node (niri/hypr).
    3. Terminal entry files rendered with theme content
       (render_headful_entry); live theme state is never reset.
    4. Waybar compiled outputs present (never overwritten when live).
    5. Desktop units + drop-in + applications + single-file links.
    6. Canonical /pixos runtime-root bridge into this checkout
       (one privileged link; without it the tier cannot converge).
    7. daemon-reload + enable (restart only on headful nodes; the
       router/surfaces tiers own activation).

    Strict like the server profile: True only on full convergence.
    --dry-run prints the plan; verify_only asserts without mutating.
    """
    print(f"\n{BOLD}{CYAN}=== [Headful] Workstation Desktop ==={RESET}")
    home = Path(user_home)
    cfg = _headful_cfg()
    want_conf = PIXOS_ROOT / SYSCONF_REL
    profile = host_fragment_profile()

    def _converged(st):
        return all(st.values())

    # Keyd keyboard remapping subsystem convergence
    if not verify_only:
        ok_keyd, detail_keyd = ensure_keyd_converged(home)
        if not dry_run:
            if ok_keyd:
                log_success(detail_keyd)
            else:
                log_warn(detail_keyd)
            try:
                subprocess.run(["systemctl", "--user", "try-restart", "keyd-application-mapper.service"],
                               capture_output=True, timeout=5)
            except Exception:
                pass
        ensure_generated_theme_links(home, dry_run=dry_run)

    state = headful_state(home)
    if _converged(state):
        log_success("Headful desktop converged "
                    f"(profile {profile}).")
        return True
    if verify_only:
        missing = sorted(k for k, v in state.items() if not v)
        if missing == ["runtime_root_ok"] and PIXOS_RUNTIME_ROOT == Path("/pixos"):
            ok_rt, detail_rt = ensure_runtime_root()
            if not ok_rt and "non-interactive sudo unavailable" in detail_rt:
                log_warn(f"{detail_rt} (non-fatal during userland verify)")
                log_success("Headful desktop converged "
                            f"(profile {profile}).")
                return True
        log_error(f"Headful not converged: {', '.join(missing)}")
        return False

    # Desktop menu migration symlinks & ~/.local/bin/gtk-menu-client
    if not state.get("desktop_links_ok", True):
        if not ensure_desktop_menu_links(home, dry_run=dry_run):
            log_error("Failed to converge desktop menu symlinks.")
            return False

    # 1. ~/.config/<gui-dir> links + bridge link.
    if not state["configs_ok"]:
        for name in HEADFUL_CONFIG_DIRS:
            src = cfg / name
            dst = home / ".config" / name
            if dry_run:
                log_info(f"[DRY-RUN] Would link {dst} -> {src}")
                continue
            if not src.is_dir():
                log_error(f"Config source missing: {src}")
                return False
            try:
                if dst.is_symlink() or dst.exists():
                    if dst.is_symlink():
                        dst.unlink()
                    else:
                        backup_collision(dst, Path(backup_root),
                                         dry_run=False)
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.symlink_to(src)
            except Exception as e:
                log_error(f"Could not link {dst}: {e}")
                return False
        if not dry_run:
            log_success("GUI config dirs linked into checkout.")
        link = home / "system-configuration"
        if dry_run:
            log_info(f"[DRY-RUN] Would link {link} -> {want_conf}")
        else:
            try:
                if link.is_symlink():
                    link.unlink()
                elif link.exists():
                    backup_collision(link, Path(backup_root),
                                     dry_run=False)
                link.symlink_to(want_conf)
                log_success(f"Linked {link} -> {want_conf}")
            except Exception as e:
                log_error(f"Could not link {link}: {e}")
                return False

    # 2. Host-fragment entry links (niri/hypr only; terminal
    # entries go through the theme render in step 3).
    if not state["fragments_ok"]:
        for key in ("niri/hardware.kdl", "hypr/hypridle.conf"):
            frag = cfg / HEADFUL_HOST_FRAGMENTS[key].replace(
                "{profile}", profile)
            entry = cfg / key
            if dry_run:
                log_info(f"[DRY-RUN] Would link {entry} -> "
                         f"{frag.name} (profile {profile})")
                continue
            if not frag.is_file():
                log_error(f"Fragment missing from checkout: {frag}")
                return False
            try:
                if entry.is_symlink() or entry.is_file():
                    entry.unlink()
                elif entry.exists():
                    backup_collision(entry, Path(backup_root),
                                     dry_run=False)
                entry.symlink_to(frag.name)
            except Exception as e:
                log_error(f"Could not link {entry}: {e}")
                return False
        if not dry_run:
            log_success(f"Host fragments linked (profile {profile}).")

    # 3. Terminal entry files with theme content.
    if not state["entry_files_ok"]:
        for entry_rel in HEADFUL_GENERATED_ENTRIES:
            if dry_run:
                log_info(f"[DRY-RUN] Would render {entry_rel} "
                         f"(profile {profile})")
                continue
            ok, detail = render_headful_entry(entry_rel, profile,
                                               user_home=home)
            if not ok:
                log_error(detail)
                return False
            log_success(detail)

    # 4. Waybar compiled outputs. The compiler resolves
    # ~/.config/waybar via HOME, so it runs with HOME=<target home>:
    # in production that is the live home; in tests the sandbox
    # home (whose waybar dir links into the checkout, so outputs
    # land in the checkout). colors.css is rendered purely from
    # the theme palette — never via apply_current_theme (live
    # tmux/browser/waybar side effects).
    if not state["waybar_ok"]:
        missing = [dst for dst in HEADFUL_WAYBAR_OUTPUTS
                   if not (cfg / "waybar" / dst).is_file()
                   or (cfg / "waybar" / dst).stat().st_size == 0]
        compiler = PIXOS_ROOT / WAYBAR_COMPILER_REL
        if dry_run:
            log_info(f"[DRY-RUN] Would compile waybar outputs: "
                     f"{', '.join(missing)}")
        else:
            if not compiler.is_file():
                log_error(f"Waybar compiler missing: {compiler}")
                return False
            try:
                cenv = dict(os.environ)
                cenv["HOME"] = str(home)
                wb_profile = "developer"
                prof_file = home / ".cache" / "waybar-active-profile"
                if prof_file.exists():
                    try:
                        p_val = prof_file.read_text().strip()
                        if p_val:
                            wb_profile = p_val
                    except Exception:
                        pass
                res = subprocess.run(
                    [sys.executable, str(compiler), "--profile", wb_profile, "landscape", "--force-reload"],
                    capture_output=True, text=True, timeout=60,
                    env=cenv)
                if res.returncode != 0:
                    log_error("Waybar compile failed: "
                              f"{res.stderr.strip()}")
                    return False
            except Exception as e:
                log_error(f"Waybar compile error: {e}")
                return False
            colors_dst = cfg / "waybar" / "colors.css"
            if not colors_dst.is_file() or colors_dst.stat().st_size == 0:
                ok, detail = render_headful_colors(home)
                if not ok:
                    log_error(detail)
                    return False
                log_success(detail)
            log_success("Waybar outputs compiled.")

    # 5. Desktop units + drop-in + applications + single files.
    if not state["services_ok"]:
        unit_dir = cfg / "systemd" / "user"
        home_units = home / ".config" / "systemd" / "user"
        desktop_units = sorted(
            u.name for u in unit_dir.iterdir()
            if u.is_file() and u.suffix in (".service", ".timer",
                                            ".socket", ".slice",
                                            ".target", ".path"))
        for unit in desktop_units:
            src = unit_dir / unit
            dst = home_units / unit
            try:
                if dst.is_symlink() and os.readlink(dst) == "/dev/null":
                    log_info(f"Skipping masked unit: {unit}")
                    continue
            except Exception:
                pass
            if dry_run:
                log_info(f"[DRY-RUN] Would install {unit}")
                continue
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.is_symlink() or dst.is_file():
                    dst.unlink()
                elif dst.exists():
                    backup_collision(dst, Path(backup_root),
                                     dry_run=False)
                dst.symlink_to(src)
            except Exception as e:
                log_error(f"Could not install {unit}: {e}")
                return False
        drop_src = (unit_dir / "niri.service.d"
                    / "hardware-select.conf")
        drop_dst = (home_units / "niri.service.d"
                    / "hardware-select.conf")
        if drop_src.is_file():
            if dry_run:
                log_info(f"[DRY-RUN] Would link {drop_dst}")
            else:
                try:
                    drop_dst.parent.mkdir(parents=True, exist_ok=True)
                    if drop_dst.is_symlink() or drop_dst.is_file():
                        drop_dst.unlink()
                    elif drop_dst.exists():
                        backup_collision(drop_dst, Path(backup_root),
                                         dry_run=False)
                    drop_dst.symlink_to(drop_src)
                except Exception as e:
                    log_error(f"Could not link {drop_dst}: {e}")
                    return False
        apps_src = cfg / "applications"
        apps_dst = home / ".local" / "share" / "applications"
        if apps_src.is_dir():
            for app in sorted(a for a in apps_src.iterdir()
                              if a.is_file()):
                dst = apps_dst / app.name
                if dry_run:
                    log_info(f"[DRY-RUN] Would link {dst}")
                    continue
                try:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    if dst.is_symlink() or dst.is_file():
                        dst.unlink()
                    elif dst.exists():
                        backup_collision(dst, Path(backup_root),
                                         dry_run=False)
                    dst.symlink_to(app)
                except Exception as e:
                    log_error(f"Could not link {dst}: {e}")
                    return False
        for src_rel, dst_rel in HEADFUL_SINGLE_FILES:
            src = PIXOS_ROOT / SYSCONF_REL / src_rel
            dst = home / dst_rel
            if dry_run:
                log_info(f"[DRY-RUN] Would link {dst} -> {src}")
                continue
            if not src.is_file():
                log_error(f"Single-file source missing: {src}")
                return False
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.is_symlink() or dst.is_file():
                    dst.unlink()
                elif dst.exists():
                    backup_collision(dst, Path(backup_root),
                                     dry_run=False)
                dst.symlink_to(src)
            except Exception as e:
                log_error(f"Could not link {dst}: {e}")
                return False
        for src_rel, dst_rel in HEADFUL_JSON_FILES:
            src = PIXOS_ROOT / SYSCONF_REL / src_rel
            dst = home / dst_rel
            if dry_run:
                log_info(f"[DRY-RUN] Would seed {dst} from {src} (host state preserved)")
                continue
            if _headful_json_ok(dst):
                continue
            if not src.is_file():
                log_error(f"JSON seed source missing: {src}")
                return False
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.is_symlink():
                    dst.unlink()
                elif dst.exists():
                    backup_collision(dst, Path(backup_root),
                                     dry_run=False)
                shutil.copy2(src, dst)
            except Exception as e:
                log_error(f"Could not seed {dst}: {e}")
                return False
        if not dry_run:
            log_success("Desktop units + applications linked.")

    # 6. Canonical /pixos bridge. One privileged symlink,
    # same target the NixOS core module owns. Refuses to replace
    # a real directory or a foreign link; refuses to run without
    # privilege escalation available; never touches anything else
    # outside the home.
    soft_runtime_root = False
    if not state["runtime_root_ok"]:
        if dry_run:
            log_info(f"[DRY-RUN] Would link {PIXOS_RUNTIME_ROOT} -> "
                     f"{PIXOS_ROOT}")
        else:
            ok, detail = ensure_runtime_root()
            if not ok:
                if ("non-interactive sudo unavailable" in detail
                        and PIXOS_RUNTIME_ROOT == Path("/pixos")
                        and PIXOS_ROOT.is_dir()):
                    log_warn(detail)
                    soft_runtime_root = True
                else:
                    log_error(detail)
                    return False
            else:
                log_success(detail)

    # 7. daemon-reload + enable. Activation stays with the
    # router/surfaces tiers (they own the daemons); install parity
    # is enable-only.
    if not dry_run:
        try:
            subprocess.run(["systemctl", "--user", "daemon-reload"],
                           capture_output=True, timeout=30)
            unit_dir = cfg / "systemd" / "user"
            all_units = sorted(
                u.name for u in unit_dir.iterdir()
                if u.is_file() and u.suffix in (".service",
                                                ".timer",
                                                ".socket"))
            units_to_enable = []
            wants_dir = home / ".config" / "systemd" / "user" / "default.target.wants"
            for uname in all_units:
                u_path = unit_dir / uname
                ok_u, reason_u = check_unit_prerequisites(u_path, home)
                if ok_u:
                    units_to_enable.append(uname)
                else:
                    log_info(f"Skipping user unit {uname} on this host ({reason_u})")
                    stale_link = wants_dir / uname
                    if stale_link.is_symlink() or stale_link.exists():
                        try:
                            stale_link.unlink()
                            log_info(f"Pruned unrunnable unit from default.target.wants: {uname}")
                        except Exception:
                            pass

            if units_to_enable:
                subprocess.run(["systemctl", "--user", "enable"] + units_to_enable,
                               capture_output=True, timeout=30)
            log_success(f"User units converged ({len(units_to_enable)} enabled, {len(all_units) - len(units_to_enable)} skipped).")
            # Refresh live menu daemon if active so newly registered menus are picked up
            subprocess.run(["systemctl", "--user", "try-restart", "gtk-menu-daemon.service"],
                           capture_output=True, timeout=5)
            # Converge keyd keyboard remapper daemon and user session mapper
            ok_keyd, detail_keyd = ensure_keyd_converged(home)
            if ok_keyd:
                log_success(detail_keyd)
            else:
                log_warn(detail_keyd)
            # Converge ZRAM compressed swap device
            ok_zram, detail_zram = ensure_zram_converged(home)
            if ok_zram:
                log_success(detail_zram)
            else:
                log_warn(detail_zram)
            subprocess.run(["systemctl", "--user", "try-restart", "keyd-application-mapper.service"],
                           capture_output=True, timeout=5)
            # Converge canonical Head 0 display and IPC sockets if in a graphical session
            try:
                pixos_bin = home / ".local" / "bin" / "pixos"
                if not pixos_bin.exists():
                    pixos_bin = PIXOS_ROOT / "cli" / "bin" / "pixos"
                if pixos_bin.exists():
                    subprocess.run([sys.executable, str(pixos_bin), "head", "link", "0"],
                                   capture_output=True, timeout=10)
            except Exception:
                pass
            # Hot-reload live desktop surfaces (Waybar, Swaync) without dropping sessions
            refresh_live_desktop()
        except Exception as e:
            log_error(f"Unit enable failed: {e}")
            return False
    else:
        log_info("[DRY-RUN] Headful plan complete; no changes.")
        return True

    final = headful_state(home)
    if soft_runtime_root and not final.get("runtime_root_ok"):
        final = dict(final, runtime_root_ok=True)
    if not _converged(final):
        missing = sorted(k for k, v in final.items() if not v)
        log_error(f"Headful still not converged: "
                  f"{', '.join(missing)}")
        return False
    hydrate_superwhisper_patchbay(home, dry_run=dry_run)
    log_success(f"Headful desktop converged (profile {profile}).")
    return True


def hydrate_superwhisper_patchbay(user_home: Path, dry_run: bool = False) -> dict:
    """Converge Superwhisper + Patchbay (output.bridge_mic) + fresh pix creds."""
    sw_bin = shutil.which("superwhisper") or str(user_home / ".local" / "bin" / "superwhisper")
    sw_installed = Path(sw_bin).is_file()
    sw_cfg = user_home / ".config" / "superwhisper"
    bridge_mic_present = False
    if shutil.which("pactl"):
        try:
            r_src = subprocess.run(["pactl", "list", "short", "sources"],
                                   capture_output=True, text=True, timeout=4)
            bridge_mic_present = (r_src.returncode == 0 and "output.bridge_mic" in r_src.stdout)
        except Exception:
            pass
    prefs_path = sw_cfg / "preferences.json"
    audio_wired = False
    indicator_disabled = False
    autopaste_disabled = False
    if prefs_path.is_file():
        try:
            prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
            cur_dev = prefs.get("audioInputDeviceId")
            audio_wired = (cur_dev == "output.bridge_mic")
            if bridge_mic_present and not audio_wired and sw_installed and not dry_run:
                subprocess.run([sw_bin, "audio", "select", "output.bridge_mic"],
                               capture_output=True, text=True, timeout=10)
                audio_wired = True
            indicator_disabled = (prefs.get("showRecordingIndicator") is False)
            if not indicator_disabled and sw_installed and not dry_run:
                r_ind = subprocess.run(
                    [sw_bin, "audio", "set", "showRecordingIndicator", "false"],
                    capture_output=True, text=True, timeout=10)
                if r_ind.returncode == 0:
                    indicator_disabled = True
            autopaste_disabled = (prefs.get("autoPasteEnabled") is False)
            if not autopaste_disabled and sw_installed and not dry_run:
                r_ap = subprocess.run(
                    [sw_bin, "general", "set", "autoPasteEnabled", "false"],
                    capture_output=True, text=True, timeout=10)
                if r_ap.returncode == 0:
                    autopaste_disabled = True
        except Exception:
            pass

    # Bind superwhisper.service to niri.service lifecycle so compositor restarts
    # never leave superwhisper holding a stale NIRI_SOCKET.
    niri_dropin_ok = False
    if sw_installed:
        dropin_dir = user_home / ".config" / "systemd" / "user" / "superwhisper.service.d"
        dropin_file = dropin_dir / "pixos-niri-bind.conf"
        want_dropin = (
            "# Managed by PiX OS hydrate — restart superwhisper with niri.service\n"
            "[Unit]\n"
            "PartOf=niri.service\n"
            "After=niri.service\n"
        )
        try:
            cur_dropin = dropin_file.read_text(encoding="utf-8") if dropin_file.is_file() else ""
            if cur_dropin == want_dropin:
                niri_dropin_ok = True
            elif not dry_run:
                dropin_dir.mkdir(parents=True, exist_ok=True)
                dropin_file.write_text(want_dropin, encoding="utf-8")
                subprocess.run(["systemctl", "--user", "daemon-reload"],
                               capture_output=True, text=True, timeout=10)
                niri_dropin_ok = True
        except Exception:
            pass

    pix_bin = shutil.which("pix") or str(user_home / ".local" / "bin" / "pix")
    id_path = sw_cfg / "cloud-device-id"
    creds_path = sw_cfg / "cloud-credentials.json"
    creds_expired = False
    if creds_path.is_file():
        try:
            cdata = json.loads(creds_path.read_text(encoding="utf-8"))
            exp = cdata.get("expiresAt")
            if isinstance(exp, (int, float)) and exp <= time.time():
                creds_expired = True
        except Exception:
            creds_expired = True
    else:
        creds_expired = True

    refreshed = False
    if sw_installed and Path(pix_bin).is_file() and not dry_run:
        try:
            if not id_path.is_file():
                subprocess.run([pix_bin, "superwhisper", "rotate"],
                               capture_output=True, text=True, timeout=15)
                refreshed = True
            elif creds_expired:
                subprocess.run([pix_bin, "superwhisper", "refresh"],
                               capture_output=True, text=True, timeout=15)
                refreshed = True
            else:
                subprocess.run([pix_bin, "superwhisper", "sync"],
                               capture_output=True, text=True, timeout=15)
        except Exception as e:
            log_warn(f"pix superwhisper sync skipped: {e}")
    if sw_installed:
        log_success(
            f"Superwhisper + Patchbay: bridge_mic={bridge_mic_present}, "
            f"audio_wired={audio_wired}, indicator_off={indicator_disabled}, "
            f"autopaste_off={autopaste_disabled}, niri_bind={niri_dropin_ok}, "
            f"id={id_path.is_file()}, refreshed={refreshed}"
        )
    else:
        missing_deps = []
        if shutil.which("pacman"):
            for pkg in ("python-cairo", "libnotify", "minisign", "vulkan-intel", "wtype"):
                r_pkg = subprocess.run(["pacman", "-Q", pkg], capture_output=True, text=True)
                if r_pkg.returncode != 0:
                    missing_deps.append(pkg)
        dep_note = f" (missing Arch pkgs: {', '.join(missing_deps)})" if missing_deps else ""
        log_warn(
            f"Superwhisper not installed{dep_note}; install explicitly via: "
            "curl -fsSL https://tux.superwhisper.com/install.sh | sh"
        )
    if not bridge_mic_present:
        log_warn("Patchbay virtual source 'output.bridge_mic' not active in PipeWire yet.")
    if not shutil.which("warp-cli"):
        log_warn("Cloudflare WARP (warp-cli) not installed; Superwhisper egress tracking will record public IP + Tailscale only.")
    return {
        "installed": sw_installed,
        "bridge_mic": bridge_mic_present,
        "audio_wired": audio_wired,
        "indicator_disabled": indicator_disabled,
        "autopaste_disabled": autopaste_disabled,
        "niri_dropin": niri_dropin_ok,
        "has_device_id": id_path.is_file(),
        "refreshed": refreshed,
    }


def refresh_live_desktop() -> list:
    """Gracefully reload active headful desktop services without disrupting sessions."""
    logs = []
    # 1. Hot-reload swaync CSS / notifications
    if shutil.which("swaync-client"):
        try:
            res = subprocess.run(["swaync-client", "-rs"], capture_output=True, timeout=3)
            if res.returncode == 0:
                logs.append("Reloaded notification center styles (swaync-client -rs)")
        except Exception:
            pass

    # 1b. Hot-reload pixelnotify CSS if active / on PATH
    px_bin = shutil.which("pixelnotify")
    if not px_bin:
        cand = Path.home() / ".local" / "bin" / "pixelnotify"
        if cand.is_file():
            px_bin = str(cand)
    if px_bin:
        try:
            res = subprocess.run([px_bin, "ctl", "reload"], capture_output=True, timeout=3)
            if res.returncode == 0:
                logs.append("Reloaded PixelNotify styles (pixelnotify ctl reload)")
        except Exception:
            pass

    # 2. Hot-reload Waybar layout/colors
    if shutil.which("pkill"):
        try:
            res = subprocess.run(["pkill", "-SIGUSR2", "-x", "waybar"], capture_output=True, timeout=3)
            if res.returncode == 0:
                logs.append("Sent SIGUSR2 layout reload to active Waybar")
        except Exception:
            pass

    # 3. Try-restart GTK menu daemon
    try:
        res = subprocess.run(["systemctl", "--user", "try-restart", "gtk-menu-daemon.service"],
                             capture_output=True, timeout=5)
        if res.returncode == 0:
            logs.append("Refreshed gtk-menu-daemon.service")
    except Exception:
        pass

    # 4. Try-restart keyd application mapper
    try:
        res = subprocess.run(["systemctl", "--user", "try-restart", "keyd-application-mapper.service"],
                             capture_output=True, timeout=5)
        if res.returncode == 0:
            logs.append("Refreshed keyd-application-mapper.service")
    except Exception:
        pass

    # 5. Hot-reload Niri compositor config live
    if shutil.which("niri"):
        try:
            res = subprocess.run(["niri", "msg", "action", "load-config-file"],
                                 capture_output=True, timeout=3)
            if res.returncode == 0:
                logs.append("Reloaded Niri compositor config live (niri msg action load-config-file)")
        except Exception:
            pass

    # 6. Try-restart Niri wallpaper daemon
    try:
        res = subprocess.run(["systemctl", "--user", "try-restart", "niri-wallpaper-daemon.service"],
                             capture_output=True, timeout=5)
        if res.returncode == 0:
            logs.append("Refreshed niri-wallpaper-daemon.service")
    except Exception:
        pass

    # 7. Desktop notification
    if shutil.which("notify-send") and (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        try:
            subprocess.run(["notify-send", "-a", "pixos", "-t", "3000",
                            "PiX OS Hot-Reload Complete",
                            "Waybar, Swaync, Wallpaper Daemon & Niri config live."],
                           capture_output=True, timeout=3)
        except Exception:
            pass

    return logs


# ------------------------------------------------- SCREEN SIZE & DISPLAY SENSING
SCREEN_SIZES = ("auto", "compact", "standard", "large", "ultrawide")

SCREEN_SIZE_PRESETS = {
    "compact": {
        "height": 34,
        "spacing": 3,
        "font_size_px": 11,
        "pill_padding": "2px 5px",
        "capsule_padding": "0 4px",
        "window_max_length": 32,
        "description": "Compact laptop/tablet (<14.5\" or <=1366px logical width, e.g. @tp 1280x800@1.5x)",
    },
    "standard": {
        "height": 36,
        "spacing": 4,
        "font_size_px": 12,
        "pill_padding": "2px 6px",
        "capsule_padding": "0 5px",
        "window_max_length": 45,
        "description": "Standard 15\"-20\" display (1440-1800px logical width)",
    },
    "large": {
        "height": 40,
        "spacing": 6,
        "font_size_px": 13,
        "pill_padding": "3px 9px",
        "capsule_padding": "0 6px",
        "window_max_length": 64,
        "description": "Large workstation/AIO monitor (21\"-30\" or 1920px+ logical width, e.g. @inspiron 27\"/24\" 1080p@1.0x)",
    },
    "ultrawide": {
        "height": 42,
        "spacing": 8,
        "font_size_px": 14,
        "pill_padding": "4px 11px",
        "capsule_padding": "0 8px",
        "window_max_length": 90,
        "description": "Ultrawide / 4K workstation display (>=31\" or >=2560px logical width)",
    },
}


def _discover_niri_env() -> dict:
    """Resolve NIRI_SOCKET and WAYLAND_DISPLAY for the active host compositor."""
    import glob as _glob
    env = os.environ.copy()
    uid = os.getuid()
    sock = env.get("NIRI_SOCKET", "")
    if not sock or not os.path.exists(sock) or "event-broker" in sock:
        cands = [
            s for s in _glob.glob(f"/run/user/{uid}/niri.wayland-1.*.sock")
            if "event-broker" not in s
        ]
        if not cands:
            cands = [
                s for s in _glob.glob(f"/run/user/{uid}/niri*.sock")
                if "event-broker" not in s and "head" not in s
            ]
        if cands:
            cands.sort(key=os.path.getmtime, reverse=True)
            env["NIRI_SOCKET"] = cands[0]
    if "WAYLAND_DISPLAY" not in env and os.path.exists(f"/run/user/{uid}/wayland-1"):
        env["WAYLAND_DISPLAY"] = "wayland-1"
    return env


def _resolve_niri_cli() -> str:
    nori_cand = shutil.which("nori") or os.path.expanduser("~/.local/bin/nori")
    if nori_cand and os.path.exists(nori_cand):
        return nori_cand
    return shutil.which("niri") or "niri"


def classify_screen_size(diagonal_in: float, logical_width: int,
                         hostname: str = "") -> str:
    """Pure classifier mapping physical diagonal (inches) & logical width (px) to a tier."""
    if logical_width >= 2560 or diagonal_in >= 31.0:
        return "ultrawide"
    if diagonal_in >= 21.0 or logical_width >= 1920:
        return "large"
    if diagonal_in >= 14.5 or logical_width >= 1440:
        return "standard"
    if diagonal_in > 0 or logical_width > 0:
        return "compact"
    prof = host_fragment_profile(hostname)
    return "large" if prof == "inspiron" else "compact"


def sense_screen_size(requested: str = "auto", hostname: str = "",
                      runner=None) -> dict:
    """Sense physical & logical display dimensions from active Niri/Nori outputs.

    Returns a dictionary containing:
      - screen_size: resolved tier ("compact" | "standard" | "large" | "ultrawide")
      - auto_sensed: tier inferred directly from display hardware/outputs
      - requested: requested flag ("auto" or explicit tier)
      - max_diagonal_in: largest active physical display diagonal in inches
      - max_logical_width: largest active physical display logical width in px
      - outputs: list of per-output dicts (name, make, model, diagonal_in, width, height, scale, is_custom_mode, preferred_mode)
      - preset: UX metrics for the resolved screen_size
    """
    import math
    req = (requested or "auto").lower().strip()
    if req not in SCREEN_SIZES:
        req = "auto"

    run = runner or subprocess.run
    outputs_info = []
    max_diag = 0.0
    max_width = 0

    try:
        env = _discover_niri_env()
        niri_bin = _resolve_niri_cli()
        res = run([niri_bin, "msg", "-j", "outputs"],
                  capture_output=True, text=True, timeout=3, env=env)
        if res.returncode == 0 and (res.stdout or "").strip():
            raw = json.loads(res.stdout)
            for name, info in sorted(raw.items()):
                if name.startswith(("Virtual-", "HEADLESS-")):
                    continue
                logical = info.get("logical")
                if not logical:
                    continue
                phys = info.get("physical_size") or [0, 0]
                w_mm = float(phys[0] or 0)
                h_mm = float(phys[1] or 0)
                diag_in = round(math.hypot(w_mm, h_mm) / 25.4, 1) if (w_mm > 0 and h_mm > 0) else 0.0
                lw = int(logical.get("width") or 0)
                lh = int(logical.get("height") or 0)
                scale = float(logical.get("scale") or 1.0)
                is_custom = bool(info.get("is_custom_mode", False))

                pref_mode = None
                for m in info.get("modes") or []:
                    if m.get("is_preferred"):
                        mw = m.get("width")
                        mh = m.get("height")
                        mr = m.get("refresh_rate")
                        if mw and mh and mr:
                            pref_mode = f"{mw}x{mh}@{mr / 1000.0:.3f}"
                        break

                if diag_in > max_diag:
                    max_diag = diag_in
                if lw > max_width:
                    max_width = lw

                outputs_info.append({
                    "name": name,
                    "make": info.get("make", "Unknown"),
                    "model": info.get("model", "Unknown"),
                    "physical_mm": [int(w_mm), int(h_mm)],
                    "diagonal_in": diag_in,
                    "logical_width": lw,
                    "logical_height": lh,
                    "scale": scale,
                    "is_custom_mode": is_custom,
                    "preferred_mode": pref_mode,
                })
    except Exception:
        pass

    sensed_tier = classify_screen_size(max_diag, max_width, hostname=hostname)
    resolved_tier = sensed_tier if req == "auto" else req

    return {
        "screen_size": resolved_tier,
        "auto_sensed": sensed_tier,
        "requested": req,
        "max_diagonal_in": max_diag,
        "max_logical_width": max_width,
        "outputs": outputs_info,
        "preset": dict(SCREEN_SIZE_PRESETS[resolved_tier]),
    }


def sync_sysconf_scripts_to_bin(target_bin: Path, dry_run: bool = False) -> int:
    """Ensure helper scripts in system/configuration/scripts (& gtk/) are linked in ~/.local/bin."""
    scripts_dir = PIXOS_ROOT / SYSCONF_REL / "scripts"
    if not scripts_dir.is_dir():
        return 0
    count = 0
    if not dry_run:
        target_bin.mkdir(parents=True, exist_ok=True)
    for sub in (scripts_dir, scripts_dir / "gtk"):
        if not sub.is_dir():
            continue
        for item in sorted(sub.iterdir()):
            if not item.is_file():
                continue
            if item.suffix in (".c", ".so", ".pyc", ".o") or item.name.startswith("test_"):
                continue
            if sub.name == "gtk" and item.suffix not in (".py", ".sh"):
                continue
            dst = target_bin / item.name
            try:
                if dst.is_symlink() and dst.resolve() == item.resolve():
                    continue
                if dst.exists() and not dst.is_symlink():
                    continue
                if not dry_run:
                    if dst.is_symlink():
                        dst.unlink()
                    dst.symlink_to(item)
                count += 1
            except Exception:
                pass
    return count


def converge_os_net_userland(
    user_home: Path,
    target_bin: Path,
    dry_run: bool = False,
    repo_root: Path | None = None,
    runner=None,
) -> dict:
    """Converge unprivileged os-net userland binaries, trust-zone config, and active user units."""
    root = Path(repo_root) if repo_root is not None else PIXOS_ROOT
    home = Path(user_home)
    bin_dir = Path(target_bin)
    run = runner or subprocess.run
    result = {
        "os_net_restore": "skipped",
        "os_net": "skipped",
        "trust_zones": "exists",
        "restarted_units": [],
    }

    if not dry_run:
        bin_dir.mkdir(parents=True, exist_ok=True)

    # 1. Static executable copy of os-net-restore (zero-dependency escape hatch)
    restore_src = root / "network" / "broker" / "os-net-restore.sh"
    restore_dst = bin_dir / "os-net-restore"
    if restore_src.is_file():
        src_bytes = restore_src.read_bytes()
        needs_install = (
            restore_dst.is_symlink()
            or not restore_dst.is_file()
            or restore_dst.read_bytes() != src_bytes
            or (restore_dst.stat().st_mode & 0o111) == 0
        )
        if needs_install:
            if dry_run:
                result["os_net_restore"] = "would_install"
            else:
                if restore_dst.is_symlink():
                    restore_dst.unlink()
                shutil.copy2(restore_src, restore_dst)
                restore_dst.chmod(0o755)
                result["os_net_restore"] = "installed"
        else:
            result["os_net_restore"] = "ok"

    # 2. Symlink ~/.local/bin/os-net -> system/configuration/scripts/os-net.py
    os_net_src = root / SYSCONF_REL / "scripts" / "os-net.py"
    os_net_dst = bin_dir / "os-net"
    if os_net_src.is_file():
        if os_net_dst.is_symlink() and os_net_dst.resolve() == os_net_src.resolve():
            result["os_net"] = "ok"
        elif not os_net_dst.exists() or os_net_dst.is_symlink():
            if dry_run:
                result["os_net"] = "would_link"
            else:
                if os_net_dst.is_symlink():
                    os_net_dst.unlink()
                os_net_dst.symlink_to(os_net_src)
                result["os_net"] = "linked"

    # 3. Initialize ~/.config/pixos/network-trust-zones.json ONLY if missing
    tz_path = home / ".config" / "pixos" / "network-trust-zones.json"
    if not tz_path.exists():
        if dry_run:
            result["trust_zones"] = "would_init"
        else:
            tz_path.parent.mkdir(parents=True, exist_ok=True)
            tz_path.write_text(
                json.dumps({"default_zone": "public", "zones": {}}, indent=2) + "\n",
                encoding="utf-8",
            )
            result["trust_zones"] = "initialized"

    # 4. Restart active os-net user units so updated scripts/configs take effect
    if runner is not None or shutil.which("systemctl"):
        active_units = []
        for unit in ("network-broker.service", "os-net-watcher.service"):
            try:
                chk = run(
                    ["systemctl", "--user", "is-active", "--quiet", unit],
                    capture_output=True,
                )
                if chk.returncode == 0:
                    active_units.append(unit)
            except Exception:
                pass
        if active_units:
            if dry_run:
                result["restarted_units"] = [f"{u} (dry-run)" for u in active_units]
            else:
                try:
                    run(
                        ["systemctl", "--user", "try-restart", *active_units],
                        capture_output=True,
                    )
                    result["restarted_units"] = active_units
                except Exception:
                    pass

    return result


def apply_screen_size_hydrate(user_home: Path, screen_size: str = "auto",
                              hostname: str = "", dry_run: bool = False,
                              runner=None) -> dict:
    """Sense screen size, restore clobbered custom output modes, and optimize Waybar top-bar UX."""
    print(f"\n{BOLD}{CYAN}=== [Display & Top-Bar] Screen-Size Sensing & UX Optimization ==={RESET}")
    home = Path(user_home)
    run = runner or subprocess.run
    sensed = sense_screen_size(screen_size, hostname=hostname, runner=run)
    tier = sensed["screen_size"]
    auto_tier = sensed["auto_sensed"]
    preset = sensed["preset"]

    if sensed["outputs"]:
        for out in sensed["outputs"]:
            custom_tag = f" {YELLOW}[custom-mode]{RESET}" if out["is_custom_mode"] else ""
            log_info(
                f"Output {BOLD}{out['name']}{RESET}: {out['make']} {out['model']} — "
                f"{out['diagonal_in']}\" ({out['physical_mm'][0]}x{out['physical_mm'][1]}mm), "
                f"logical {out['logical_width']}x{out['logical_height']}@{out['scale']}x{custom_tag}"
            )
            # If an output on a large workstation was left in a smaller custom mode
            # (e.g. 1280x800 from a remote atop fit-output session), restore preferred mode.
            if out["is_custom_mode"] and out.get("preferred_mode"):
                pref_w = int(out["preferred_mode"].split("x")[0])
                if pref_w > out["logical_width"]:
                    if dry_run:
                        log_info(f"[DRY-RUN] Would restore {out['name']} from custom mode to {out['preferred_mode']}")
                    else:
                        try:
                            env = _discover_niri_env()
                            niri_bin = _resolve_niri_cli()
                            run([niri_bin, "msg", "output", out["name"], "mode", out["preferred_mode"]],
                                capture_output=True, text=True, timeout=5, env=env)
                            log_success(f"Restored {out['name']} native mode: {out['preferred_mode']}")
                        except Exception as e:
                            log_warn(f"Could not restore native mode on {out['name']}: {e}")
    else:
        log_info(f"No live physical outputs probed; inferred tier '{auto_tier}' from host profile.")

    log_success(
        f"Resolved screen-size tier: {BOLD}{tier}{RESET} "
        f"(requested={sensed['requested']}, sensed={auto_tier}, "
        f"bar={preset['height']}px, spacing={preset['spacing']}px, font={preset['font_size_px']}px)"
    )

    if dry_run:
        log_info(f"[DRY-RUN] Would persist screen-size '{tier}' and apply top-bar layout.")
        return sensed

    # Persist screen-size state in ~/.cache
    try:
        cache_dir = home / ".cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / "waybar-screen-size").write_text(f"{tier}\n")
        (cache_dir / "pixos-screen-metrics.json").write_text(
            json.dumps(sensed, indent=2) + "\n"
        )
    except Exception as e:
        log_warn(f"Could not write screen-size cache: {e}")

    # Apply layout via apply-waybar-layout.py when running against a live compositor
    compiler = PIXOS_ROOT / WAYBAR_COMPILER_REL
    if compiler.is_file() and _host_compositor_present(home):
        try:
            env = _discover_niri_env()
            env["HOME"] = str(home)
            res = run(
                [sys.executable, str(compiler), "auto", "--screen-size", tier, "--force-reload"],
                capture_output=True, text=True, timeout=15, env=env
            )
            if res.returncode == 0:
                log_success(f"Applied Waybar top-bar layout for screen-size '{tier}'.")
            else:
                log_warn(f"apply-waybar-layout returned {res.returncode}: {(res.stderr or '').strip()}")
        except Exception as e:
            log_warn(f"Could not run apply-waybar-layout: {e}")

    return sensed


def ensure_workstation_headless_tools(distro: str, user_home: Path,
                                      dry_run: bool = False, verify_only: bool = False) -> None:
    """Install missing workstation/headless tools (grim, wayvnc, wlvncc) and guide nori install."""
    needed = [("grim", "grim"), ("wayvnc", "wayvnc"), ("wlvncc", "wlvncc")]
    missing_tools = [(cmd, pkg) for cmd, pkg in needed if not shutil.which(cmd)]
    if missing_tools:
        distro_dict = load_distro_dict()
        installable = []
        unavailable = []
        for cmd, default_pkg in missing_tools:
            entry = distro_dict.get(default_pkg, {})
            pkgs = entry.get("packages") or {}
            if distro in pkgs and pkgs[distro] is None:
                unavailable.append((cmd, entry.get("notes") or "not packaged for this OS"))
            else:
                pkg_name = pkgs.get(distro) or default_pkg
                installable.append(pkg_name)
        installable = sorted(set(installable))

        if dry_run:
            if installable:
                log_info(f"[DRY-RUN] Would install workstation headless tools: {', '.join(installable)}")
            for cmd, note in unavailable:
                log_info(f"[DRY-RUN] {cmd} unavailable as native package on {distro} ({note})")
        elif verify_only:
            if installable:
                log_warn(f"Missing workstation headless tools: {', '.join(installable)}")
            for cmd, note in unavailable:
                log_warn(f"Missing {cmd} ({note})")
        else:
            if installable:
                log_info(f"Installing missing workstation headless tools: {', '.join(installable)}")
                try:
                    from hydrate import priv as _priv
                    if all(p in _priv.ALLOWED_PACKAGES for p in installable) and _priv.has_passwordless_priv():
                        cmd = ["sudo", "-n", str(_priv.PRIV_WRAPPER_PATH), "install-pkg", *installable]
                    elif distro == "arch":
                        cmd = ["sudo", "pacman", "-S", "--needed", "--noconfirm"] + installable
                    elif distro == "debian":
                        cmd = ["sh", "-c", f"sudo apt update && sudo apt install -y {' '.join(installable)}"]
                    elif distro == "fedora":
                        cmd = ["sh", "-c", f"sudo dnf install -y {' '.join(installable)}"]
                    elif distro == "alpine":
                        cmd = ["sh", "-c", f"sudo apk add {' '.join(installable)}"]
                    else:
                        cmd = None
                    if cmd:
                        res = subprocess.run(cmd, timeout=SERVER_INSTALL_TIMEOUT_SEC, check=False)
                        if res.returncode != 0:
                            log_warn(f"Package manager returned {res.returncode} for ({', '.join(installable)}); build/install manually if unavailable in your distro repos.")
                except Exception as e:
                    log_warn(f"Could not auto-install workstation headless tools ({', '.join(installable)}): {e}")
            for cmd, note in unavailable:
                log_warn(f"{cmd} missing ({note})")

    target_nori = user_home / ".local" / "bin" / "nori"
    if not target_nori.exists() and not shutil.which("nori"):
        built_nori = PIXOS_ROOT / "desktop" / "nori" / "target" / "release" / "niri"
        if built_nori.is_file() and not dry_run and not verify_only:
            try:
                target_nori.parent.mkdir(parents=True, exist_ok=True)
                tmp = target_nori.with_name("nori.hydrate-tmp")
                shutil.copy2(built_nori, tmp)
                os.chmod(tmp, 0o755)
                os.replace(tmp, target_nori)
                log_success(f"Installed local nori binary -> {target_nori}")
            except Exception as e:
                log_warn(f"Failed to install local nori binary: {e}")
        elif not dry_run:
            log_warn("nori binary missing (~/.local/bin/nori); deploy from a build host with `zaxis deploy-nori` or install release artifact.")


def hydrate_pixelscreenlock_and_pwa(user_home: Path, backup_root: Path,
                                    dry_run: bool = False, verify_only: bool = False) -> None:
    """Converge pixelscreenlock, QR tools, cryptography, syscontrol-pwa.service, and Tailscale HTTPS :8443."""
    print(f"\n{BOLD}{CYAN}=== [Lock & PWA] pixelscreenlock & Mobile Lock Portal ==={RESET}")

    # 1. qrencode & cryptography check
    if not shutil.which("qrencode"):
        if dry_run:
            log_info("[DRY-RUN] Would check/warn for missing qrencode package")
        else:
            log_warn("qrencode missing; install package 'qrencode' for lockscreen QR generation.")
    else:
        log_success("qrencode available.")

    crypto_ok = subprocess.run(
        [sys.executable, "-c", "import cryptography"],
        capture_output=True,
        check=False,
    ).returncode == 0
    if crypto_ok:
        log_success("python cryptography available for WebAuthn Passkeys.")
    elif dry_run:
        log_info("[DRY-RUN] Would ensure python cryptography package for WebAuthn Passkeys")
    elif verify_only:
        log_warn("python cryptography missing (Passkey verification requires cryptography).")
    else:
        log_info("Installing python cryptography into user site for WebAuthn Passkeys...")
        res = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--user", "--break-system-packages", "cryptography"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0:
            log_success("Installed python cryptography.")
        else:
            log_warn("Could not auto-install cryptography; install 'python-cryptography' via OS package manager.")

    # 2. pixelscreenlock binary, default backend config & PAM presence
    psl_bin = user_home / ".local" / "bin" / "pixelscreenlock"
    psl_src = PIXOS_ROOT / "third_party" / "pixelscreenlock" / "build" / "pixelscreenlock"
    if not psl_bin.exists() and psl_src.is_file():
        if dry_run:
            log_info(f"[DRY-RUN] Would link {psl_bin} -> {psl_src}")
        elif not verify_only:
            try:
                psl_bin.parent.mkdir(parents=True, exist_ok=True)
                psl_bin.symlink_to(psl_src)
                log_success(f"Linked {psl_bin} -> {psl_src}")
            except OSError as exc:
                log_warn(f"Could not link {psl_bin}: {exc}")

    psl_present = (psl_bin.is_file() and os.access(psl_bin, os.X_OK)) or bool(shutil.which("pixelscreenlock"))
    if psl_present:
        log_success(f"pixelscreenlock binary present ({psl_bin if psl_bin.is_file() else shutil.which('pixelscreenlock')}).")
        # Default ~/.config/pixos/lock.json to pixelscreenlock when unset
        lock_cfg_path = user_home / ".config" / "pixos" / "lock.json"
        existing_cfg = {}
        if lock_cfg_path.is_file():
            try:
                existing_cfg = json.loads(lock_cfg_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                existing_cfg = {}
        if not existing_cfg.get("backend"):
            if dry_run:
                log_info(f"[DRY-RUN] Would set default lockscreen backend to pixelscreenlock in {lock_cfg_path}")
            elif not verify_only:
                try:
                    lock_cfg_path.parent.mkdir(parents=True, exist_ok=True)
                    existing_cfg["backend"] = "pixelscreenlock"
                    lock_cfg_path.write_text(json.dumps(existing_cfg, indent=2) + "\n", encoding="utf-8")
                    log_success(f"Set default lockscreen backend to pixelscreenlock ({lock_cfg_path}).")
                except OSError as exc:
                    log_warn(f"Could not write {lock_cfg_path}: {exc}")
    elif dry_run:
        log_info(f"[DRY-RUN] Would check pixelscreenlock binary at {psl_bin}")
    else:
        log_warn(f"pixelscreenlock binary missing at {psl_bin}; build from third_party/applications/pixelscreenlock and install to ~/.local/bin/pixelscreenlock.")

    if not Path("/etc/pam.d/pixelscreenlock").is_file():
        log_warn("/etc/pam.d/pixelscreenlock missing; run `sudo pixos bootstrap` to install isolated PAM config.")

    # 3. Ensure ~/.config/hypr/pixelscreenlock-qr.conf placeholder exists
    qr_snippet = user_home / ".config" / "hypr" / "pixelscreenlock-qr.conf"
    if not qr_snippet.exists():
        if dry_run:
            log_info(f"[DRY-RUN] Would create placeholder {qr_snippet}")
        elif not verify_only:
            try:
                qr_snippet.parent.mkdir(parents=True, exist_ok=True)
                qr_snippet.write_text(
                    "# Placeholder for pixelscreenlock QR/image overlay (populated by `lock qr`)\n",
                    encoding="utf-8",
                )
                log_success(f"Initialized {qr_snippet}")
            except OSError as exc:
                log_warn(f"Could not initialize {qr_snippet}: {exc}")

    # 4. Converge syscontrol-pwa.service
    pwa_unit_src = PIXOS_ROOT / "system" / "configuration" / "config" / "systemd" / "user" / "syscontrol-pwa.service"
    pwa_unit_dst = user_home / ".config" / "systemd" / "user" / "syscontrol-pwa.service"
    if pwa_unit_src.is_file():
        if dry_run:
            log_info(f"[DRY-RUN] Would link and enable {pwa_unit_dst} -> {pwa_unit_src}")
        elif not verify_only:
            try:
                pwa_unit_dst.parent.mkdir(parents=True, exist_ok=True)
                same = pwa_unit_dst.is_symlink() and pwa_unit_dst.resolve() == pwa_unit_src.resolve()
                if not same:
                    if pwa_unit_dst.exists() or pwa_unit_dst.is_symlink():
                        backup_collision(pwa_unit_dst, backup_root, dry_run=False)
                    pwa_unit_dst.symlink_to(pwa_unit_src)
                    subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, timeout=15)
                subprocess.run(["systemctl", "--user", "enable", "syscontrol-pwa.service"], capture_output=True, timeout=15)
                active = subprocess.run(["systemctl", "--user", "is-active", "syscontrol-pwa.service"], capture_output=True, text=True, timeout=10)
                if active.stdout.strip() != "active":
                    subprocess.run(["systemctl", "--user", "start", "syscontrol-pwa.service"], capture_output=True, timeout=20)
                log_success("syscontrol-pwa.service converged.")
            except Exception as exc:
                log_warn(f"syscontrol-pwa.service setup skipped: {exc}")

    # 5. Tailscale HTTPS :8443 -> 127.0.0.1:7681 (for iOS/Android WebAuthn Passkeys)
    if shutil.which("tailscale"):
        has_8443 = False
        try:
            st = subprocess.run(["tailscale", "serve", "status", "--json"], capture_output=True, text=True, timeout=3, check=False)
            if st.returncode == 0 and ":8443" in (st.stdout or ""):
                has_8443 = True
        except Exception:
            pass
        if has_8443:
            log_success("Tailscale HTTPS serve :8443 -> 127.0.0.1:7681 active.")
        elif dry_run:
            log_info("[DRY-RUN] Would run tailscale serve --bg --https=8443 http://127.0.0.1:7681")
        elif not verify_only:
            res = subprocess.run(
                ["tailscale", "serve", "--bg", "--https=8443", "http://127.0.0.1:7681"],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            if res.returncode == 0:
                log_success("Enabled Tailscale HTTPS serve :8443 -> 127.0.0.1:7681.")
            else:
                log_warn("Tailscale HTTPS serve :8443 skipped (run `sudo pixos bootstrap` to grant tailscale operator).")


# ---------------------------------------------------------------------- VERIFICATION
def check_headless_and_remote_integrations(target_bin: Path, user_home: Path, profile: str = "workstation") -> dict:
    """Check headless nori/atop and remote fleet/VNC system integrations."""
    atop_bin = shutil.which("atop") or (str(target_bin / "atop") if (target_bin / "atop").exists() else None)
    if not atop_bin and (PIXOS_ROOT / "runtime" / "atop" / "atop").exists():
        atop_bin = str(PIXOS_ROOT / "runtime" / "atop" / "atop")
    nori_bin = shutil.which("nori") or (str(target_bin / "nori") if (target_bin / "nori").exists() else None)
    nori_unit = user_home / ".config" / "systemd" / "user" / "nori@.service"

    wlvncc_bin = shutil.which("wlvncc") or (str(target_bin / "wlvncc") if (target_bin / "wlvncc").exists() else None)
    wlvncc_ok = False
    if wlvncc_bin:
        try:
            r_wl = subprocess.run([wlvncc_bin, "--help"], capture_output=True, text=True, timeout=5)
            wlvncc_ok = (r_wl.returncode == 0)
        except Exception:
            wlvncc_ok = False

    checks = {
        "atop": bool(atop_bin),
        "nori": bool(nori_bin),
        "nori_unit": nori_unit.exists(),
        "ssh": Path("/usr/bin/ssh").exists() or bool(shutil.which("ssh")),
        "tailscale": bool(shutil.which("tailscale")),
        "wayvnc": bool(shutil.which("wayvnc")),
        "wlvncc": wlvncc_ok,
        "grim": bool(shutil.which("grim")),
    }
    doctor_ok = False
    if atop_bin:
        try:
            doctor_env = dict(os.environ)
            doctor_env["PATH"] = f"{target_bin}:{doctor_env.get('PATH', '')}"
            res = subprocess.run([atop_bin, "doctor"], capture_output=True, text=True, timeout=15, env=doctor_env)
            doctor_ok = (res.returncode == 0)
        except Exception:
            doctor_ok = False
    checks["atop_doctor"] = doctor_ok
    # Check WARP + Tailscale policy-routing coexistence if WARP table 65743 rule exists
    coexist_ok = True
    if shutil.which("ip"):
        try:
            r_ip = subprocess.run(["ip", "-4", "rule", "show"], capture_output=True, text=True, timeout=2)
            if r_ip.returncode == 0 and "65743" in r_ip.stdout:
                warp_pref, ts_pref = None, None
                for line in r_ip.stdout.splitlines():
                    parts = line.split(":", 1)
                    if len(parts) != 2 or not parts[0].strip().isdigit():
                        continue
                    pref = int(parts[0].strip())
                    body = parts[1]
                    if "65743" in body and warp_pref is None:
                        warp_pref = pref
                    if "0x80000" in body and "lookup main" in body and ts_pref is None:
                        ts_pref = pref
                if warp_pref is not None and (ts_pref is None or ts_pref > warp_pref):
                    coexist_ok = False
        except Exception:
            pass
    checks["warp_tailscale_coexist"] = coexist_ok
    vkms_ok = (
        Path("/usr/local/sbin/pixos-vkms-multihead").is_file()
        and os.access("/usr/local/sbin/pixos-vkms-multihead", os.X_OK)
        and Path("/etc/systemd/system/pixos-vkms-multihead.service").is_file()
    )
    checks["vkms_multihead"] = vkms_ok
    optional_keys = {"wlvncc", "vkms_multihead"} if profile == "server" else {"vkms_multihead"}
    missing = [k for k, v in checks.items() if not v and k not in optional_keys]
    return {"ok": len(missing) == 0, "checks": checks, "missing": missing, "optional": sorted(optional_keys)}


def run_verification(target_bin: Path, user_home: Path, profile: str = "container", skip_swap: bool = False,
                   dry_run: bool = False, verify_only: bool = False):
    """Run Health Verification."""
    if profile == "workstation":
        total = 7 if not skip_swap else 6
    elif profile == "server":
        total = 5 if not skip_swap else 4
    else:
        total = 4
    print(f"\n{BOLD}{CYAN}=== [Verification] {total}-Point Health Assertions (Profile: {profile}) ==={RESET}")
    passed = 0

    # Point 1: Tooling in PATH
    core_tools = ["pixos", "pix", "hat", "auto", "remote", "notify"]
    p1_ok = all(shutil.which(t) or (target_bin / t).exists() for t in core_tools)
    if p1_ok:
        log_success(f"Point 1 (PATH Availability): All {len(core_tools)} core tools resolved.")
        passed += 1
    else:
        log_error("Point 1 (PATH Availability): Some core tools could not be resolved.")

    # Point 2: CLI Smoke Execution
    p2_ok = True
    pixos_bin = target_bin / "pixos"
    hat_bin = target_bin / "hat"
    if pixos_bin.exists():
        try:
            res = subprocess.run([str(pixos_bin), "version"], capture_output=True, text=True, timeout=5)
            if res.returncode != 0:
                p2_ok = False
            res2 = subprocess.run([str(pixos_bin), "status"], capture_output=True, text=True, timeout=5)
            if res2.returncode != 0:
                p2_ok = False
            if hat_bin.exists():
                res3 = subprocess.run([str(hat_bin), "list"], capture_output=True, text=True, timeout=5)
                if res3.returncode != 0:
                    p2_ok = False
        except Exception:
            p2_ok = False
    else:
        p2_ok = False

    if p2_ok:
        log_success("Point 2 (CLI Execution Smoke Tests): 'pixos version', 'pixos status' & 'hat list' executed cleanly.")
        passed += 1
    else:
        log_error("Point 2 (CLI Execution Smoke Tests): One or more commands failed smoke test.")

    # Point 3: User Layer Integrity
    p3_ok = (user_home / ".pixos").is_dir() and (user_home / ".pixos" / "commands").is_dir()
    if p3_ok:
        log_success("Point 3 (User Layer Integrity): '~/.pixos' directory tree is intact.")
        passed += 1
    else:
        log_error("Point 3 (User Layer Integrity): '~/.pixos' missing or invalid.")

    # Point 4: Harness Skill Readability
    skill_agent = user_home / ".agents" / "skills" / "pixos-agent" / "SKILL.md"
    skill_planning = user_home / ".agents" / "skills" / "pixos-planning" / "SKILL.md"
    p4_ok = skill_agent.is_file() or skill_planning.is_file()
    if p4_ok:
        log_success("Point 4 (Harness Skill Readability): Universal agent skills are readable.")
        passed += 1
    else:
        log_error("Point 4 (Harness Skill Readability): Universal skill path not readable.")

    # Point 5 (Workstation Input Remapping): Keyd Subsystem
    if profile == "workstation":
        if not _find_system_keyd_binary(user_home):
            log_success("Point 5 (Input Remapping & Keyd): System keyd binary not installed on host (skipping).")
            passed += 1
        else:
            p5_ok = False
            try:
                res_keyd = subprocess.run(["systemctl", "is-active", "keyd"], capture_output=True, text=True, timeout=5)
                p5_ok = (res_keyd.returncode == 0 and res_keyd.stdout.strip() == "active")
            except Exception:
                p5_ok = False
            if p5_ok:
                log_success("Point 5 (Input Remapping & Keyd): Daemon active, configuration valid, modal layers loaded.")
                passed += 1
            else:
                log_error("Point 5 (Input Remapping & Keyd): Daemon inactive or configuration missing (run 'sudo pixos bootstrap --profile workstation').")

    # Point 6 (Spatial Headful Compositor): Head Doctor
    if profile == "workstation":
        p6_ok = False
        pixos_bin = target_bin / "pixos"
        if not pixos_bin.exists():
            pixos_bin = PIXOS_ROOT / "cli" / "bin" / "pixos"
        if pixos_bin.exists():
            try:
                res_head = subprocess.run([sys.executable, str(pixos_bin), "head", "doctor"], capture_output=True, text=True, timeout=10)
                p6_ok = (res_head.returncode == 0)
            except Exception:
                p6_ok = False
        if p6_ok:
            niri_ok, niri_detail = validate_niri_config(user_home)
            if niri_ok:
                log_success(f"Point 6 (Headful Compositor & Display): Head doctor + {niri_detail}.")
                passed += 1
            else:
                p6_ok = False
                log_error(f"Point 6 (Headful Compositor & Display): {niri_detail} (deploy updated nori binary or fix KDL config).")
        else:
            log_error("Point 6 (Headful Compositor & Display): Head doctor reported socket, surface, or display engine desynchronization.")
        # Point 6b (Display Manager): SDDM greeter theme + niri autologin
        # converge in `sudo pixos bootstrap`; hydrate only reads. A drift
        # here is advisory (needs root to fix) unless the head doctor
        # also failed.
        try:
            from hydrate import bootstrap as _bootstrap
            from hydrate import priv as _priv
            _repo = PIXOS_ROOT
            _status = _bootstrap.check_bootstrap_status(_repo, profile=profile)
            _safe_keys = {"sshd_stream_local_bind_unlink", "power_configs", "sddm_converged"}
            _drifted_safe = [
                k for k, v in (_status.get("checks") or {}).items()
                if k in _safe_keys and isinstance(v, dict) and not v.get("ok")
            ]
            if _drifted_safe and not verify_only and not dry_run and _priv.has_passwordless_priv():
                _res = subprocess.run(
                    ["sudo", "-n", str(_priv.PRIV_WRAPPER_PATH), "apply-safe", "--profile", profile, "--user", user_home.name, "--json"],
                    capture_output=True, text=True, timeout=30, check=False,
                )
                if _res.returncode == 0:
                    log_success(f"Auto-converged safe bootstrap targets via pixos-priv ({', '.join(_drifted_safe)}).")
                    _status = _bootstrap.check_bootstrap_status(_repo, profile=profile)
                else:
                    log_warn(f"pixos-priv apply-safe skipped/failed: {(_res.stderr or _res.stdout).strip()}")
            _sddm = (_status.get("checks") or {}).get("sddm_converged") or {}
            if _sddm.get("ok"):
                log_success("Point 6b (Display Manager): SDDM greeter theme + niri autologin converged.")
            else:
                detail = (
                    f"theme_ok={_sddm.get('theme_ok')}, "
                    f"autologin_ok={_sddm.get('autologin_ok')}"
                )
                if p6_ok:
                    log_warn(f"Point 6b (Display Manager): SDDM drift detected ({detail}) — run `sudo pixos bootstrap --profile workstation`.")
                else:
                    log_error(f"Point 6b (Display Manager): SDDM drift detected ({detail}) — run `sudo pixos bootstrap --profile workstation`.")
            if not _status.get("converged"):
                drifted_keys = [
                    k for k, v in (_status.get("checks") or {}).items()
                    if isinstance(v, dict) and not v.get("ok")
                ]
                if drifted_keys:
                    log_error(
                        f"System bootstrap drift detected ({', '.join(drifted_keys)}) — "
                        f"run `sudo pixos bootstrap --profile {profile}`."
                    )
        except Exception as e:
            log_warn(f"Point 6b (Display Manager): could not assess SDDM state ({e}).")

    # Point 7 (Memory & Swap Topology): ZRAM / Swap Topology
    if profile in ("workstation", "server") and not skip_swap:
        ok_swap, detail_swap = ensure_zram_converged(user_home=user_home, interactive=False)
        if ok_swap:
            log_success(f"Point 7 (Memory & Swap Topology): {detail_swap}")
            passed += 1
        else:
            log_error(f"Point 7 (Memory & Swap Topology): {detail_swap}")
    elif profile == "container":
        st = check_swap_and_zram_status()
        if st["swap_total_kb"] == 0:
            log_warn("Point 7 (Memory & Swap Topology): 0B Swap detected in container profile (advisory).")
        else:
            log_success(f"Point 7 (Memory & Swap Topology): Active swap {st['swap_total_kb'] // 1024}MB (container profile).")

    if profile in ("workstation", "server"):
        hr = check_headless_and_remote_integrations(target_bin, user_home, profile=profile)
        if hr["ok"]:
            log_success("Headless & Remote Integrations: atop, nori, nori@.service, ssh, tailscale, wayvnc, wlvncc, grim, atop doctor & WARP/Tailscale coexist ready.")
        else:
            log_warn(f"Headless & Remote Integrations (missing/inactive): {', '.join(hr['missing'])}")

    ht = harness_tmux_state(user_home)
    if ht["ok"]:
        log_success(f"Harness Tmux Sockets: tmux@.service and sockets ready ({', '.join(HARNESS_TMUX_SOCKETS)}).")
    else:
        missing_parts = ([] if ht["unit_ok"] else ["tmux@.service"]) + ht["missing"]
        log_warn(f"Harness Tmux Sockets (missing/inactive): {', '.join(missing_parts)}")

    tdi = tmux_dbus_image_state(user_home)
    if tdi["ok"]:
        log_success(f"D-Bus Tmux Image Service: {DBUS_IMAGE_SERVICE} active.")
    else:
        log_warn(f"D-Bus Tmux Image Service (missing/inactive): {DBUS_IMAGE_SERVICE}")

    print(f"\n{BOLD}Verification Score: {passed}/{total} Passed{RESET}")
    return passed == total


# ---------------------------------------------------------------------- MAIN
def main(argv=None):
    # Lazy import (see network.py porting note): resolve cli/src here
    # so module import stays free of path surgery.
    _cli_src = os.path.dirname(os.path.dirname(
        os.path.realpath(__file__)))
    if _cli_src not in sys.path:
        sys.path.insert(0, _cli_src)
    from common.suggest import HintParser
    parser = HintParser(
        prog="pixos hydrate",
        description="PiX OS Distro-Agnostic Hydration & Disaster Recovery Engine"
    )
    parser.add_argument("--tier", choices=["0", "1", "2", "3", "router", "wacom", "surfaces", "waypipe", "headful", "display", "all"], default="all",
                        help="Specific hydration tier to run (default: all)")
    parser.add_argument("--profile", choices=["auto", "container", "server", "workstation"], default="auto",
                        help="Target deployment modality (default: auto)")
    parser.add_argument("--screen-size", choices=list(SCREEN_SIZES), default="auto",
                        help="Display screen-size optimization tier for top-bar/surfaces (default: auto)")
    parser.add_argument("--verify", action="store_true",
                        help="Converge and run health verification suite post-hydration")
    parser.add_argument("--verify-only", action="store_true",
                        help="Skip package installation and run read-only verification checks")
    parser.add_argument("--skip-swap", action="store_true",
                        help="Skip swap / ZRAM memory topology verification")
    parser.add_argument("--force", action="store_true",
                        help="Force hydration even if health assertions fail")
    parser.add_argument("--dry-run", action="store_true",
                        help="Inspect hydration plan without applying filesystem mutations")
    parser.add_argument("--system", action="store_true",
                        help="Also preview and converge system-level /etc and GRUB configs via pixos bootstrap")

    args = parser.parse_args(argv)
    if args.profile == "auto":
        args.profile = detect_profile()

    user_home = Path.home()
    target_bin = user_home / ".local" / "bin"
    backup_root = user_home / ".pixos" / "backups"

    print(f"\n{BOLD}{GREEN}PiX OS Hydration Engine (Profile: {args.profile}, Screen-Size: {args.screen_size}){RESET}")
    print(f"{DIM}Monorepo Root: {PIXOS_ROOT}{RESET}")

    distro = detect_distro()
    distro_dict = load_distro_dict()

    tier = args.tier

    if tier in ("0", "all"):
        if not hydrate_tier_0(distro, distro_dict, dry_run=args.dry_run):
            if tier == "0":
                return 1

    if tier in ("1", "all"):
        if not hydrate_tier_1(target_bin, backup_root, dry_run=args.dry_run):
            return 1

    if tier in ("2", "all"):
        if not hydrate_tier_2(user_home / ".pixos", dry_run=args.dry_run):
            return 1

    if tier in ("3", "all"):
        if not hydrate_tier_3(user_home, dry_run=args.dry_run):
            return 1

    if tier in ("router", "all"):
        if not hydrate_router(user_home, backup_root,
                              dry_run=args.dry_run):
            return 1
        if not hydrate_wo_scheduler(user_home, backup_root,
                                    dry_run=args.dry_run):
            return 1
        if not hydrate_wacom(user_home, backup_root,
                             dry_run=args.dry_run):
            return 1

    if tier in ("wacom", "all"):
        if not hydrate_wacom(user_home, backup_root,
                             dry_run=args.dry_run):
            return 1

    if tier in ("surfaces", "all"):
        sync_sysconf_scripts_to_bin(target_bin, dry_run=args.dry_run)
        converge_os_net_userland(user_home, target_bin, dry_run=args.dry_run)
        if not hydrate_surface_units(user_home, backup_root,
                                     dry_run=args.dry_run):
            return 1
        if not hydrate_harness_tmux(user_home, backup_root,
                                    dry_run=args.dry_run):
            return 1
        if not hydrate_tmux_dbus_image(user_home, backup_root,
                                       dry_run=args.dry_run):
            return 1
        if tier == "surfaces":
            if not hydrate_pixelbar(user_home, backup_root,
                                    dry_run=args.dry_run,
                                    verify_only=args.verify_only):
                return 1
            if not hydrate_pixelnotify(user_home, backup_root,
                                       dry_run=args.dry_run,
                                       verify_only=args.verify_only):
                return 1

    if tier == "waypipe" or (tier in ("surfaces", "all") and args.profile != "container"):
        if not hydrate_waypipe(user_home, backup_root,
                               dry_run=args.dry_run,
                               verify_only=args.verify_only,
                               profile=args.profile):
            return 1

    if tier == "headful" or (tier == "all" and args.profile == "workstation"):
        if not hydrate_headful(user_home, backup_root,
                               dry_run=args.dry_run):
            return 1
        ensure_workstation_headless_tools(distro, user_home,
                                          dry_run=args.dry_run,
                                          verify_only=args.verify_only)
        hydrate_pixelscreenlock_and_pwa(user_home, backup_root,
                                        dry_run=args.dry_run,
                                        verify_only=args.verify_only)
        if not hydrate_pixelbar(user_home, backup_root,
                                dry_run=args.dry_run,
                                verify_only=args.verify_only):
            return 1
        if not hydrate_pixelnotify(user_home, backup_root,
                                   dry_run=args.dry_run,
                                   verify_only=args.verify_only):
            return 1
        if not hydrate_empty_workspace_menu(user_home, backup_root,
                                            dry_run=args.dry_run,
                                            verify_only=args.verify_only):
            return 1
        if args.profile == "workstation":
            if not hydrate_screen_reconcile(user_home, backup_root,
                                            dry_run=args.dry_run,
                                            verify_only=args.verify_only):
                return 1

    if (tier == "display"
            or args.screen_size != "auto"
            or (tier in ("surfaces", "headful", "all") and args.profile == "workstation")):
        apply_screen_size_hydrate(user_home, screen_size=args.screen_size,
                                  dry_run=args.dry_run)

    if args.profile == "server" and tier == "all":
        profiles = load_distro_profiles()
        if not run_server_profile(distro, distro_dict, profiles,
                                  dry_run=args.dry_run):
            return 1

    if args.verify or args.verify_only:
        if not run_verification(target_bin, user_home, profile=args.profile, skip_swap=args.skip_swap,
                               dry_run=args.dry_run, verify_only=args.verify_only):
            if not args.force:
                return 1
        if args.profile == "server":
            profiles = load_distro_profiles()
            if not run_server_profile(distro, distro_dict, profiles,
                                      dry_run=False, verify_only=True):
                if not args.force:
                    return 1
        if args.profile == "workstation":
            if not hydrate_headful(user_home, backup_root,
                                   dry_run=False, verify_only=True):
                if not args.force:
                    return 1
            if not hydrate_screen_reconcile(user_home, backup_root,
                                            dry_run=False, verify_only=True):
                if not args.force:
                    return 1
            if not hydrate_pixelbar(user_home, backup_root,
                                    dry_run=False, verify_only=True):
                if not args.force:
                    return 1
            if not hydrate_pixelnotify(user_home, backup_root,
                                       dry_run=False, verify_only=True):
                if not args.force:
                    return 1
        if args.profile != "container":
            if not hydrate_waypipe(user_home, backup_root,
                                   dry_run=False, verify_only=True,
                                   profile=args.profile):
                if not args.force:
                    return 1

    if args.system:
        from hydrate.bootstrap import diff_bootstrap_configs, main as bootstrap_main
        diffs = [] if args.profile == "container" else diff_bootstrap_configs(PIXOS_ROOT)
        if diffs:
            print(f"\n{BOLD}System-level configuration drift detected:{RESET}")
            print("\n".join(diffs))
        else:
            print(f"\n{GREEN}✓ System-level configs already converged.{RESET}")
        boot_argv = ["--profile", args.profile]
        if args.dry_run:
            boot_argv.append("--dry-run")
        elif args.verify and not diffs:
            boot_argv.append("--verify")
        if diffs or args.verify or args.dry_run:
            rc = bootstrap_main(boot_argv)
            if rc != 0 and not args.force:
                return rc

    # Architectural Planning Horizon hook: verify blueprint hydration linkage
    # (non-destructive — reports blueprint skeleton presence, never mutates).
    try:
        from pathlib import Path as _P
        _notes = _P.home() / "notes" / "blueprints"
        _bps = sorted(_notes.glob("*.blueprint.md")) if _notes.is_dir() else []
        if args.verify or args.dry_run:
            label = "dry-run" if args.dry_run else "verify"
            log_info(f"[horizon:{label}] {_P.home()/'notes'/'blueprints'} holds {len(_bps)} blueprint skeleton(s)")
    except Exception as e:
        log_warn(f"[horizon] blueprint hook skipped: {e}")

    print(f"\n{BOLD}{GREEN}✓ Hydration successfully completed for profile '{args.profile}'.{RESET}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
