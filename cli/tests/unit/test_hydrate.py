"""Unit tests for PiX OS Hydration Engine (WO-HYDRATE-001)."""

import os
import sys
import shutil
import tempfile
from pathlib import Path
from unittest.mock import patch, MagicMock

# Ensure cli/src is on path
CLI_SRC = Path(__file__).resolve().parent.parent.parent / "src"
if str(CLI_SRC) not in sys.path:
    sys.path.insert(0, str(CLI_SRC))

from hydrate.hydrate import (
    detect_distro,
    load_distro_dict,
    load_distro_profiles,
    backup_collision,
    hydrate_tier_0,
    hydrate_tier_1,
    hydrate_tier_2,
    hydrate_tier_3,
    run_verification,
    server_missing_tools,
    server_install_command,
    deck_status,
    run_server_profile,
    router_state,
    hydrate_router,
    wacom_state,
    hydrate_wacom,
    WACOM_UNITS,
    host_fragment_profile,
    runtime_root_ok,
    ensure_runtime_root,
    ensure_keyd_converged,
    check_swap_and_zram_status,
    ensure_zram_converged,
    check_unit_prerequisites,
    headful_state,
    hydrate_headful,
    main as hydrate_main,
)


def test_detect_distro():
    distro = detect_distro()
    assert distro in ("arch", "debian", "fedora", "alpine", "nix", "generic")


def test_load_distro_dict():
    d = load_distro_dict()
    assert isinstance(d, dict)
    assert "git" in d
    assert "tmux" in d


def test_backup_collision():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        target = tmp_path / "colliding_file.bin"
        target.write_text("existing content")
        backup_root = tmp_path / "backups"

        assert target.is_file()
        backup_collision(target, backup_root, dry_run=False)

        assert not target.exists()
        # Ensure it was moved into backup_root
        backup_files = list(backup_root.glob("*/*"))
        assert len(backup_files) == 1
        assert backup_files[0].name == "colliding_file.bin"
        assert backup_files[0].read_text() == "existing content"


def test_hydrate_tier_0():
    distro_dict = load_distro_dict()
    # In test environment, python3 and git exist
    res = hydrate_tier_0("arch", distro_dict, dry_run=True)
    assert res is True


def test_jujutsu_dictionary_entry():
    distro_dict = load_distro_dict()
    entry = distro_dict.get("jujutsu")
    assert entry is not None
    assert entry["tier"] == "tier_0_core"
    assert entry["binary_name"] == "jj"
    assert entry["packages"]["arch"] == "jujutsu"
    assert "x86_64" in entry["static_fallback"]
    assert entry["static_fallback"]["x86_64"].startswith(
        "https://github.com/jj-vcs/jj/releases/download/")
    assert "musl" in entry["static_fallback"]["x86_64"]


def test_hydrate_tier_0_requires_jj():
    distro_dict = load_distro_dict()
    real_which = shutil.which
    with patch("hydrate.hydrate.shutil.which",
               side_effect=lambda n: None if n == "jj" else real_which(n)):
        res = hydrate_tier_0("arch", distro_dict, dry_run=True)
    assert res is False


def test_hydrate_tier_0_jj_reports_arch_package():
    distro_dict = load_distro_dict()
    real_which = shutil.which
    with patch("hydrate.hydrate.shutil.which",
               side_effect=lambda n: None if n == "jj" else real_which(n)), \
         patch("hydrate.hydrate.log_error") as mock_err:
        hydrate_tier_0("arch", distro_dict, dry_run=True)
    assert any("jujutsu" in str(c) for c in mock_err.call_args_list)


def test_hydrate_tier_0_jj_static_hint_when_no_package():
    distro_dict = load_distro_dict()
    real_which = shutil.which
    with patch("hydrate.hydrate.shutil.which",
               side_effect=lambda n: None if n == "jj" else real_which(n)), \
         patch("hydrate.hydrate.log_info") as mock_info, \
         patch("hydrate.hydrate.platform.machine", return_value="x86_64"):
        hydrate_tier_0("debian", distro_dict, dry_run=True)
    assert any("github.com/jj-vcs/jj/releases" in str(c)
               for c in mock_info.call_args_list)


def test_hydrate_tier_1():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        target_bin = tmp_path / "bin"
        backup_root = tmp_path / "backups"

        res = hydrate_tier_1(target_bin, backup_root, dry_run=False)
        assert res is True
        assert (target_bin / "pixos").is_symlink()
        assert (target_bin / "pix").is_symlink()
        assert (target_bin / "hat").is_symlink()


def test_hydrate_tier_1_skips_shadowing_names():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        target_bin = tmp_path / "bin"
        backup_root = tmp_path / "backups"

        res = hydrate_tier_1(target_bin, backup_root, dry_run=False)
        assert res is True
        for stale in ("head", "cal", "touch", "sync"):
            assert not (target_bin / stale).exists(), stale
            assert not (target_bin / stale).is_symlink(), stale
        for renamed in ("pix-head", "pix-touch", "pix-sync"):
            assert (target_bin / renamed).is_symlink(), renamed


def test_hydrate_tier_1_removes_stale_shims():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        target_bin = tmp_path / "bin"
        target_bin.mkdir()
        backup_root = tmp_path / "backups"
        decoy = tmp_path / "decoy"
        decoy.write_text("x")
        for stale in ("head", "touch", "sync"):
            (target_bin / stale).symlink_to(decoy)

        res = hydrate_tier_1(target_bin, backup_root, dry_run=False)
        assert res is True
        for stale in ("head", "touch", "sync"):
            assert not (target_bin / stale).is_symlink(), stale


def test_ensure_sudo_pixos_link():
    from hydrate.hydrate import ensure_sudo_pixos_link
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        src = tmp_path / "pixos"
        src.write_text("#!/bin/sh\n")
        dst = tmp_path / "usr_local_bin" / "pixos"
        assert ensure_sudo_pixos_link(src, system_bin=dst, dry_run=False) is True
        assert dst.is_symlink()
        assert dst.resolve() == src.resolve()


def test_hydrate_tier_2_fallback():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        user_dir = tmp_path / ".pixos"

        # Mock clone failure to test fallback
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=1, stderr="offline")
            res = hydrate_tier_2(user_dir, dry_run=False)
            assert res is True
            assert (user_dir / "commands").is_dir()
            assert (user_dir / "hats").is_dir()


def test_hydrate_tier_3():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        user_home = tmp_path / "home"
        user_home.mkdir()

        res = hydrate_tier_3(user_home, dry_run=False)
        assert res is True
        assert (user_home / ".agents" / "skills").is_symlink()
        assert (user_home / ".pixos" / "hats" / "operator.json").is_file()


def test_hydrate_main_dry_run():
    exit_code = hydrate_main(["--tier", "all", "--profile", "container", "--dry-run"])
    assert exit_code == 0


def test_hydrate_flag_typo_guesses(capsys):
    import pytest
    with pytest.raises(SystemExit) as exc:
        hydrate_main(["--verfiy"])
    assert exc.value.code == 2
    assert "did you mean --verify?" in capsys.readouterr().err


def test_server_profile_dictionary_complete():
    profiles = load_distro_profiles()
    assert "server_graphical" in profiles
    tools = profiles["server_graphical"]["tools"]
    # The exact set verified on bl/zb 2026-10-22 + greetd/niri additions.
    assert tools == ["greetd", "tuigreet", "niri", "waybar", "foot", "grim", "swaync", "wl-clipboard",
                     "wayvnc", "seatd", "python-cairo", "python-gobject",
                     "gtk4", "gtk4-layer-shell", "libadwaita", "python-pillow"]
    d = load_distro_dict()
    for tool_key in tools:
        assert tool_key in d, f"{tool_key} missing from tools"
        pkgs = d[tool_key]["packages"]
        for distro in ("arch", "fedora", "alpine"):
            assert pkgs.get(distro) or d[tool_key].get("static_fallback") or d[tool_key].get("notes"), f"{tool_key} has no {distro} package or fallback"


def test_server_missing_tools_detects_absent_binary():
    d = load_distro_dict()
    profiles = load_distro_profiles()
    with patch("shutil.which", return_value=None):
        with patch("builtins.__import__", side_effect=ImportError("nope")):
            missing = server_missing_tools("arch", d, profiles)
    keys = [k for k, _ in missing]
    assert "waybar" in keys
    assert "python-cairo" in keys
    assert ("waybar", "waybar") in missing


def test_server_missing_tools_debian_package_names():
    d = load_distro_dict()
    profiles = load_distro_profiles()
    with patch("shutil.which", return_value=None):
        with patch("builtins.__import__", side_effect=ImportError("nope")):
            missing = server_missing_tools("debian", d, profiles)
    by_key = dict(missing)
    assert by_key["python-cairo"] == "python3-cairo"
    assert by_key["gtk4"] == "libgtk-4-1"
    assert by_key["python-pillow"] == "python3-pil"


def test_server_missing_tools_present_passes():
    d = load_distro_dict()
    profiles = load_distro_profiles()
    real_import = __import__

    def fake_import(name, *args, **kwargs):
        if name in ("cairo", "gi", "PIL"):
            return MagicMock()
        return real_import(name, *args, **kwargs)

    def fake_which(binary):
        # Binaries in the set exist; everything else is absent.
        if binary in ("greetd", "tuigreet", "niri", "waybar", "foot", "grim", "swaync", "wl-copy",
                      "wayvnc", "seatd"):
            return f"/usr/bin/{binary}"
        return None

    def fake_run(cmd, **kwargs):
        # pacman -Q confirms the bare libraries.
        assert cmd[:2] == ["pacman", "-Q"]
        return MagicMock(returncode=0)

    with patch("shutil.which", side_effect=fake_which):
        with patch("builtins.__import__", side_effect=fake_import):
            with patch("subprocess.run", side_effect=fake_run):
                missing = server_missing_tools("arch", d, profiles)
    assert missing == []


def test_server_missing_tools_bare_lib_absent_strict():
    d = load_distro_dict()
    profiles = load_distro_profiles()

    def fake_which(binary):
        if binary in ("greetd", "tuigreet", "niri", "waybar", "foot", "grim", "swaync", "wl-copy",
                      "wayvnc", "seatd"):
            return f"/usr/bin/{binary}"
        return None

    def fake_run(cmd, **kwargs):
        # gtk4 installed; layer-shell and libadwaita absent.
        pkg = cmd[-1]
        rc = 0 if pkg == "gtk4" else 1
        return MagicMock(returncode=rc)

    with patch("shutil.which", side_effect=fake_which):
        with patch("builtins.__import__", return_value=MagicMock()):
            with patch("subprocess.run", side_effect=fake_run):
                missing = server_missing_tools("arch", d, profiles)
    assert [k for k, _ in missing] == ["gtk4-layer-shell", "libadwaita"]


def test_server_install_command_per_distro():
    assert server_install_command("arch", ["waybar"]) == \
        "sudo pacman -S --needed waybar"
    assert server_install_command("debian", ["waybar"]) == \
        "sudo apt update && sudo apt install -y waybar"
    assert "dnf" in server_install_command("fedora", ["waybar"])
    assert "apk" in server_install_command("alpine", ["waybar"])


def _no_install_run(*args, **kwargs):
    """subprocess.run stub: read-only probes pass, installs explode."""
    cmd = args[0] if args else []
    text = " ".join(cmd) if isinstance(cmd, list) else str(cmd)
    if "pacman -S" in text or "apt install" in text or "dnf install" in text \
            or "apk add" in text:
        raise AssertionError(f"install attempted in dry-run/verify: {text}")
    if isinstance(cmd, list) and cmd[:2] == ["pacman", "-Q"]:
        return MagicMock(returncode=1)  # bare libs absent
    return MagicMock(returncode=0, stdout="", stderr="")


def test_run_server_profile_dry_run_never_installs():
    d = load_distro_dict()
    profiles = load_distro_profiles()
    with patch("shutil.which", return_value=None):
        with patch("builtins.__import__", side_effect=ImportError("nope")):
            with patch("subprocess.run", side_effect=_no_install_run):
                ok = run_server_profile("arch", d, profiles, dry_run=True)
    assert ok is True


def test_run_server_profile_verify_only_fails_on_missing():
    d = load_distro_dict()
    profiles = load_distro_profiles()
    with patch("shutil.which", return_value=None):
        with patch("builtins.__import__", side_effect=ImportError("nope")):
            with patch("subprocess.run", side_effect=_no_install_run):
                ok = run_server_profile("arch", d, profiles,
                                        verify_only=True)
    assert ok is False


def test_run_server_profile_missing_dictionary_profile():
    ok = run_server_profile("arch", {}, {}, dry_run=True)
    assert ok is False


def _fake_atop_sm(running_names):
    import types
    fake_sm = types.ModuleType("atop_surface_manager")
    fake_sm.CORE_DECK = ["topbar", "glasses-dock", "pocket", "sidebar"]
    fake_sm.is_surface_running = lambda surf, slot=1: (
        (surf in running_names), [1234] if surf in running_names else [])
    fake_sm.ensure_deck = lambda slot=1: True
    return fake_sm


def test_deck_status_reports_stopped():
    fake_sm = _fake_atop_sm(["topbar", "glasses-dock", "sidebar"])
    with patch("hydrate.hydrate.load_atop_surface_manager",
               return_value=fake_sm):
        running, err = deck_status(slot=1)
    assert err is None
    assert running == ["topbar", "glasses-dock", "sidebar"]


def test_deck_status_loader_failure_reports_error():
    with patch("hydrate.hydrate.load_atop_surface_manager",
               side_effect=ImportError("no atop here")):
        running, err = deck_status(slot=1)
    assert running == []
    assert "no atop here" in err


def test_load_atop_surface_manager_pins_atop_file():
    from hydrate.hydrate import load_atop_surface_manager
    sm = load_atop_surface_manager()
    assert sm.__file__.endswith("runtime/atop/surface_manager.py")
    assert hasattr(sm, "ensure_deck")
    assert hasattr(sm, "CORE_DECK")


def test_run_server_profile_fails_on_incomplete_deck():
    d = load_distro_dict()
    profiles = load_distro_profiles()
    fake_sm = _fake_atop_sm([])
    with patch("hydrate.hydrate.server_missing_tools", return_value=[]):
        with patch("hydrate.hydrate.subprocess.run") as run:
            run.return_value = MagicMock(returncode=0, stdout="active\n",
                                         stderr="")
            with patch("hydrate.hydrate.load_atop_surface_manager",
                       return_value=fake_sm):
                with patch("time.sleep"):
                    ok = run_server_profile("arch", d, profiles)
    assert ok is False


def test_run_server_profile_succeeds_on_full_deck():
    d = load_distro_dict()
    profiles = load_distro_profiles()
    fake_sm = _fake_atop_sm(["topbar", "glasses-dock", "pocket", "sidebar"])
    with patch("hydrate.hydrate.server_missing_tools", return_value=[]):
        with patch("hydrate.hydrate.subprocess.run") as run:
            run.return_value = MagicMock(returncode=0, stdout="active\n",
                                         stderr="")
            with patch("hydrate.hydrate.load_atop_surface_manager",
                       return_value=fake_sm):
                with patch("time.sleep"):
                    ok = run_server_profile("arch", d, profiles)
    assert ok is True


def _router_home(monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / ".config" / "niri").mkdir(parents=True)
    (home / ".config" / "systemd" / "user").mkdir(parents=True)
    return home


def _active_run(*args, **kwargs):
    cmd = args[0] if args else []
    if cmd[:3] == ["systemctl", "--user", "is-active"]:
        return MagicMock(returncode=0, stdout="active\n", stderr="")
    if cmd[:2] == ["systemctl", "is-active"]:
        return MagicMock(returncode=0, stdout="active\n", stderr="")
    return MagicMock(returncode=0, stdout="", stderr="")


def test_router_state_converged(tmp_path, monkeypatch):
    import hydrate.hydrate as hh
    home = _router_home(monkeypatch, tmp_path)
    (home / "system-configuration").symlink_to(
        hh.PIXOS_ROOT / "system" / "configuration")
    (home / ".config" / "systemd" / "user"
     / "niri-workspace-router.service").write_text("[Unit]\n")
    (home / ".config" / "niri" / "router-options.json").write_text("{}\n")
    with patch("hydrate.hydrate.subprocess.run", side_effect=_active_run):
        state = router_state(home)
    assert state == {"symlink_ok": True, "script_ok": True,
                     "unit_ok": True, "unit_active": True,
                     "options_ok": True}


def test_router_state_fresh_node_all_false(tmp_path, monkeypatch):
    home = _router_home(monkeypatch, tmp_path)
    with patch("hydrate.hydrate.subprocess.run",
               return_value=MagicMock(returncode=3, stdout="inactive\n")):
        state = router_state(home)
    assert state["symlink_ok"] is False
    assert state["unit_ok"] is False
    assert state["unit_active"] is False
    assert state["options_ok"] is False


def test_router_state_bad_options_json_false(tmp_path, monkeypatch):
    home = _router_home(monkeypatch, tmp_path)
    (home / ".config" / "niri" / "router-options.json").write_text(
        "{oops\n")
    with patch("hydrate.hydrate.subprocess.run",
               return_value=MagicMock(returncode=0, stdout="active\n")):
        assert router_state(home)["options_ok"] is False


def test_hydrate_router_verify_only_never_mutates(tmp_path, monkeypatch):
    home = _router_home(monkeypatch, tmp_path)
    with patch("hydrate.hydrate.subprocess.run",
               return_value=MagicMock(returncode=3, stdout="inactive\n")):
        ok = hydrate_router(home, home / ".pixos" / "backups",
                            verify_only=True)
    assert ok is False
    assert not (home / "system-configuration").exists()


def test_hydrate_router_dry_run_never_mutates(tmp_path, monkeypatch):
    home = _router_home(monkeypatch, tmp_path)
    with patch("hydrate.hydrate.subprocess.run",
               return_value=MagicMock(returncode=3, stdout="inactive\n")):
        ok = hydrate_router(home, home / ".pixos" / "backups",
                            dry_run=True)
    assert ok is True
    assert not (home / "system-configuration").exists()


def test_hydrate_router_converges_fresh_home(tmp_path, monkeypatch):
    home = _router_home(monkeypatch, tmp_path)
    with patch("hydrate.hydrate.subprocess.run",
               side_effect=_active_run), \
         patch("hydrate.hydrate._host_compositor_present",
               return_value=True):
        ok = hydrate_router(home, home / ".pixos" / "backups")
    assert ok is True
    assert (home / "system-configuration").is_symlink()
    assert (home / ".config" / "systemd" / "user"
            / "niri-workspace-router.service").is_symlink()
    opts = home / ".config" / "niri" / "router-options.json"
    assert opts.is_file()
    import json
    json.loads(opts.read_text())


def test_hydrate_router_never_overwrites_live_options(tmp_path,
                                                      monkeypatch):
    home = _router_home(monkeypatch, tmp_path)
    live = home / ".config" / "niri" / "router-options.json"
    live.write_text('{"keep": "mine"}\n')
    import hydrate.hydrate as hh
    (home / "system-configuration").symlink_to(
        hh.PIXOS_ROOT / "system" / "configuration")
    (home / ".config" / "systemd" / "user"
     / "niri-workspace-router.service").write_text("[Unit]\n")
    with patch("hydrate.hydrate.subprocess.run",
               side_effect=_active_run):
        ok = hydrate_router(home, home / ".pixos" / "backups")
    assert ok is True
    assert live.read_text() == '{"keep": "mine"}\n'


def test_hydrate_router_rejects_corrupt_options(tmp_path, monkeypatch):
    home = _router_home(monkeypatch, tmp_path)
    (home / ".config" / "niri" / "router-options.json").write_text(
        "{oops\n")
    with patch("hydrate.hydrate.subprocess.run",
               side_effect=_active_run):
        with patch("hydrate.hydrate.router_state",
                   wraps=router_state) as probed:
            ok = hydrate_router(home, home / ".pixos" / "backups")
    assert ok is False
    assert probed.called


def test_hydrate_router_headless_skips_unit(tmp_path, monkeypatch):
    home = _router_home(monkeypatch, tmp_path)
    import hydrate.hydrate as hh
    (home / "system-configuration").symlink_to(
        hh.PIXOS_ROOT / "system" / "configuration")
    with patch("hydrate.hydrate.subprocess.run",
               return_value=MagicMock(returncode=3,
                                      stdout="inactive\n")), \
         patch("hydrate.hydrate._host_compositor_present",
               return_value=False):
        ok = hydrate_router(home, home / ".pixos" / "backups")
    assert ok is True
    assert not (home / ".config" / "systemd" / "user"
                / "niri-workspace-router.service").exists()
    opts = home / ".config" / "niri" / "router-options.json"
    import json
    json.loads(opts.read_text())


def test_hydrate_router_headless_verify_ignores_unit(tmp_path,
                                                     monkeypatch):
    home = _router_home(monkeypatch, tmp_path)
    import hydrate.hydrate as hh
    (home / "system-configuration").symlink_to(
        hh.PIXOS_ROOT / "system" / "configuration")
    (home / ".config" / "niri" / "router-options.json").write_text(
        "{}\n")
    with patch("hydrate.hydrate.subprocess.run",
               return_value=MagicMock(returncode=3,
                                      stdout="inactive\n")), \
         patch("hydrate.hydrate._host_compositor_present",
               return_value=False):
        ok = hydrate_router(home, home / ".pixos" / "backups",
                            verify_only=True)
    assert ok is True


def _surfaces_home(monkeypatch, tmp_path):
    home = tmp_path / "shome"
    (home / ".config" / "systemd" / "user").mkdir(parents=True)
    return home


def test_surface_unit_state_converged(tmp_path, monkeypatch):
    from hydrate.hydrate import (surface_unit_state,
                                 SURFACE_UNITS_ALWAYS_ACTIVE,
                                 SURFACE_UNITS_ONESHOT)
    home = _surfaces_home(monkeypatch, tmp_path)
    import hydrate.hydrate as hh
    want = hh.PIXOS_ROOT / hh.SURFACE_UNIT_DIR_REL
    for u in SURFACE_UNITS_ALWAYS_ACTIVE + SURFACE_UNITS_ONESHOT:
        (home / ".config" / "systemd" / "user" / u).symlink_to(
            want / u)
    with patch("hydrate.hydrate.subprocess.run",
               side_effect=_active_run):
        st = surface_unit_state(home)
    assert all(st["installed"].values())
    assert all(st["active"].values())


def test_hydrate_surfaces_verify_only_never_mutates(tmp_path,
                                                    monkeypatch):
    from hydrate.hydrate import hydrate_surface_units
    home = _surfaces_home(monkeypatch, tmp_path)
    with patch("hydrate.hydrate.subprocess.run",
               return_value=MagicMock(returncode=3,
                                      stdout="inactive\n")), \
         patch("hydrate.hydrate._host_compositor_present",
               return_value=True):
        ok = hydrate_surface_units(home, home / "backups",
                                   verify_only=True)
    assert ok is False
    assert list((home / ".config" / "systemd" / "user").iterdir()) == []


def test_hydrate_surfaces_converges_fresh_home(tmp_path, monkeypatch):
    from hydrate.hydrate import (hydrate_surface_units,
                                 SURFACE_UNITS_ALWAYS_ACTIVE)
    home = _surfaces_home(monkeypatch, tmp_path)
    with patch("hydrate.hydrate.subprocess.run",
               side_effect=_active_run), \
         patch("hydrate.hydrate._host_compositor_present",
               return_value=True):
        ok = hydrate_surface_units(home, home / "backups")
    assert ok is True
    for u in SURFACE_UNITS_ALWAYS_ACTIVE:
        assert (home / ".config" / "systemd" / "user" / u).is_symlink()


def test_hydrate_surfaces_headless_skips_activation(tmp_path,
                                                     monkeypatch):
    from hydrate.hydrate import hydrate_surface_units
    home = _surfaces_home(monkeypatch, tmp_path)
    seen = []

    def spy_run(*args, **kwargs):
        seen.append(args[0] if args else [])
        return MagicMock(returncode=3, stdout="inactive\n")

    with patch("hydrate.hydrate.subprocess.run",
               side_effect=spy_run), \
         patch("hydrate.hydrate._host_compositor_present",
               return_value=False):
        ok = hydrate_surface_units(home, home / "backups")
    assert ok is True
    joined = [" ".join(c) for c in seen if isinstance(c, list)]
    assert not any("restart" in c or "enable" in c for c in joined)


def _headful_home(tmp_path):
    home = tmp_path / "hhome"
    (home / ".config").mkdir(parents=True)
    (home / ".pixos" / "backups").mkdir(parents=True)
    return home


def _headful_srcs():
    import hydrate.hydrate as hh
    cfg = hh.PIXOS_ROOT / "system" / "configuration" / "config"
    return hh, cfg


def _restore_staged(saved):
    for pstr, item in saved.items():
        p = Path(pstr)
        # New shape: (kind, payload). Old shape (bytes|None) kept for
        # the two inline staging sites below.
        if isinstance(item, tuple):
            kind, payload = item
            if p.is_symlink() or p.is_file():
                p.unlink()
            if kind == "link":
                p.symlink_to(payload)
            elif kind == "file":
                p.write_bytes(payload)
            continue
        if item is None:
            if p.is_file() or p.is_symlink():
                p.unlink()
        else:
            p.write_bytes(item)


def _converged_headful_home(tmp_path, request, profile="tp"):
    import socket
    orig_gethostname = socket.gethostname
    socket.gethostname = lambda: profile
    try:
        hh, cfg = _headful_srcs()
        home = _headful_home(tmp_path)
        for name in hh.HEADFUL_CONFIG_DIRS:
            (home / ".config" / name).symlink_to(cfg / name)
        for name in hh.HEADFUL_GENERATED_ENTRIES:
            (home / ".config" / name).parent.mkdir(parents=True,
                                                   exist_ok=True)
            (cfg / name).parent.mkdir(parents=True, exist_ok=True)
        (home / "system-configuration").symlink_to(
            cfg.parent)
        # Staged files below are all gitignored (host-fragment
        # entries, rendered terminal entries, compiled waybar
        # outputs); the helper must never write a tracked file.
        staged = [cfg / "waybar" / d for d in ("config.jsonc",
                                                     "style.css",
                                                     "colors.css")]
        # Terminal entries render into the shared checkout too
        # (sandbox homes fall back to DEFAULTS theme); snapshot them
        # or test runs repaint the live theme.
        staged += [cfg / e for e in hh.HEADFUL_GENERATED_ENTRIES]
        staged_saved = {}
        for p in staged:
            if p.is_symlink():
                staged_saved[str(p)] = ("link", os.readlink(p))
            elif p.is_file():
                staged_saved[str(p)] = ("file", p.read_bytes())
            else:
                staged_saved[str(p)] = ("absent", None)
        request.addfinalizer(
            lambda: _restore_staged(staged_saved))
        for entry, frag in hh.HEADFUL_HOST_FRAGMENTS.items():
            frag_file = cfg / frag.replace("{profile}", profile)
            assert frag_file.is_file(), frag_file
            link = cfg / entry
            if link.is_symlink() or link.is_file():
                link.unlink()
            link.symlink_to(frag_file.name)
        for entry_rel in hh.HEADFUL_GENERATED_ENTRIES:
            ok, detail = hh.render_headful_entry(entry_rel, profile,
                                                 user_home=home)
            assert ok, detail
        for dst in ("config.jsonc", "style.css", "colors.css"):
            wtarget = cfg / "waybar" / dst
            if wtarget.is_symlink():
                wtarget.unlink()
            wtarget.write_text("# compiled\n")
        (home / ".config" / "pixos").mkdir(exist_ok=True)
        (home / ".config" / "pixos" / "pricing_tables.json").symlink_to(
            cfg / "pricing_tables.json")
        for src_rel, dst_rel in hh.HEADFUL_SINGLE_FILES:
            src = hh.PIXOS_ROOT / hh.SYSCONF_REL / src_rel
            dst = home / dst_rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            if not dst.exists() and not dst.is_symlink():
                dst.symlink_to(src)
        for _, dst_rel in hh.HEADFUL_JSON_FILES:
            dst = home / dst_rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            if not dst.is_file() or dst.is_symlink():
                if dst.is_symlink() or dst.is_file():
                    dst.unlink()
                dst.write_text("{}\n")
        unit_dir = cfg / "systemd" / "user"
        home_units = home / ".config" / "systemd" / "user"
        home_units.mkdir(parents=True, exist_ok=True)
        for u in unit_dir.iterdir():
            if u.is_file() and u.suffix in (".service", ".timer",
                                            ".socket", ".slice",
                                            ".target", ".path"):
                (home_units / u.name).symlink_to(u)
        drop_src = unit_dir / "niri.service.d" / "hardware-select.conf"
        if drop_src.is_file():
            (home_units / "niri.service.d").mkdir(parents=True,
                                                 exist_ok=True)
            (home_units / "niri.service.d"
             / "hardware-select.conf").symlink_to(drop_src)
        apps_src = cfg / "applications"
        if apps_src.is_dir():
            apps_dst = home / ".local" / "share" / "applications"
            apps_dst.mkdir(parents=True, exist_ok=True)
            for a in apps_src.iterdir():
                if a.is_file():
                    (apps_dst / a.name).symlink_to(a)
        with patch("hydrate.hydrate.subprocess.run",
                   return_value=MagicMock(returncode=0,
                                          stdout="",
                                          stderr="")):
            state = headful_state(home)
        return home, state
    finally:
        socket.gethostname = orig_gethostname
        # The "# compiled" stubs above overwrite live-checkout files
        # (cfg/waybar is the real ~/.config/waybar via symlink): restore
        # here as well as in the request finalizer, so a crash/kill
        # between stub-write and teardown can't leave the stub live to
        # crash-loop the bar (2026-11-18).
        try:
            _restore_staged(staged_saved)
        except Exception:
            pass


def test_host_fragment_profile_maps_nodes(tmp_path, monkeypatch):
    assert host_fragment_profile("tp") == "tp"
    assert host_fragment_profile("inspiron") == "inspiron"
    # install.sh falls back to tp fragments on unknown hosts.
    assert host_fragment_profile("bl") == "tp"
    assert host_fragment_profile("sus") == "tp"


def test_headful_state_converged(tmp_path, monkeypatch, request):
    home, state = _converged_headful_home(tmp_path, request)
    assert state["configs_ok"] is True, state
    assert state["fragments_ok"] is True, state
    assert state["entry_files_ok"] is True, state
    assert state["waybar_ok"] is True, state
    assert state["services_ok"] is True, state


def test_headful_state_fresh_home_links_false(tmp_path, monkeypatch):
    # Home-backed keys read False on a fresh home. Checkout-backed
    # keys (fragments/entry_files/waybar) reflect the shared
    # checkout, not the home; their negative is covered by
    # test_headful_state_missing_entry_file_not_converged.
    home = _headful_home(tmp_path)
    with patch("hydrate.hydrate.subprocess.run",
               side_effect=_active_run):
        state = headful_state(home)
    assert state["configs_ok"] is False
    assert state["services_ok"] is False


def test_headful_state_missing_entry_file_not_converged(tmp_path, monkeypatch, request):
    home, state = _converged_headful_home(tmp_path, request)
    assert state["entry_files_ok"] is True
    (home / ".config" / "kitty" / "kitty.conf").unlink()
    with patch("hydrate.hydrate.subprocess.run",
               side_effect=_active_run):
        state = headful_state(home)
    assert state["entry_files_ok"] is False, state


def test_hydrate_headful_verify_only_never_mutates(
        tmp_path, monkeypatch):
    home = _headful_home(tmp_path)
    with patch("hydrate.hydrate.subprocess.run",
               side_effect=_active_run):
        ok = hydrate_headful(home, home / ".pixos" / "backups",
                             verify_only=True)
    assert ok is False
    assert list((home / ".config").iterdir()) == []


def test_hydrate_headful_dry_run_never_mutates(tmp_path, monkeypatch):
    home = _headful_home(tmp_path)
    with patch("hydrate.hydrate.subprocess.run",
               side_effect=_active_run):
        ok = hydrate_headful(home, home / ".pixos" / "backups",
                             dry_run=True)
    assert ok is True
    assert list((home / ".config").iterdir()) == []


def _with_runtime_root_pinned(monkeypatch, tmp_path):
    """Pin the /pixos bridge into the sandbox for headful converge tests.

    The headful tier is strict: without a converged runtime root the
    converge tests would attempt a privileged link. Pinning keeps them
    hermetic while runtime_root_ok/ensure_runtime_root carry the real
    coverage in their own tests above.
    """
    import hydrate.hydrate as _hh

    link = tmp_path / "pinned-pixos"
    if not link.is_symlink():
        link.symlink_to(_hh.PIXOS_ROOT)
    monkeypatch.setattr(_hh, "PIXOS_RUNTIME_ROOT", link)
    monkeypatch.setattr(_hh, "ensure_keyd_converged", lambda *a, **k: (True, "mocked keyd"))


def test_hydrate_headful_converges_fresh_home(tmp_path, monkeypatch,
                                               request):
    import socket
    _with_runtime_root_pinned(monkeypatch, tmp_path)
    home = _headful_home(tmp_path)
    # The compiler subprocess is mocked (it would need live niri
    # outputs); stage its two layout outputs, restored after.
    import hydrate.hydrate as _hh
    _wbcfg = (_hh.PIXOS_ROOT / "system" / "configuration" / "config"
              / "waybar")
    _staged = {}
    for d in ("config.jsonc", "style.css"):
        _p = _wbcfg / d
        if _p.is_symlink():
            _staged[str(_p)] = ("link", os.readlink(_p))
            _p.unlink()
        elif _p.is_file():
            _staged[str(_p)] = ("file", _p.read_bytes())
        else:
            _staged[str(_p)] = ("absent", None)
    request.addfinalizer(lambda: _restore_staged(_staged))
    for d in ("config.jsonc", "style.css"):
        (_wbcfg / d).write_text("# staged\n")
    orig_gethostname = socket.gethostname
    socket.gethostname = lambda: "inspiron"
    try:
        with patch("hydrate.hydrate.subprocess.run",
                   side_effect=_active_run), \
             patch("hydrate.hydrate._host_compositor_present",
                   return_value=True):
            ok = hydrate_headful(home, home / ".pixos" / "backups")
    finally:
        socket.gethostname = orig_gethostname
    assert ok is True
    hh, cfg = _headful_srcs()
    for name in hh.HEADFUL_CONFIG_DIRS:
        assert (home / ".config" / name).is_symlink(), name
    # Host fragments resolve per-node; terminal entries are real
    # themed files, not fragment symlinks.
    kitty_entry = cfg / "kitty" / "kitty.conf"
    assert not kitty_entry.is_symlink()
    assert kitty_entry.stat().st_size > 0
    assert (cfg / "niri" / "hardware.kdl").resolve().name == \
        "hardware-inspiron.kdl"
    assert (home / ".config" / "kitty" / "kitty.conf").is_file()
    assert (home / ".config" / "alacritty" / "alacritty.toml").is_file()
    assert (home / ".config" / "waybar" / "config.jsonc").is_file()


def test_hydrate_headful_regenerates_clobbered_entry(tmp_path, monkeypatch, request):
    import hydrate.hydrate as hh
    _with_runtime_root_pinned(monkeypatch, tmp_path)
    home, _ = _converged_headful_home(tmp_path, request)
    entry = home / ".config" / "kitty" / "kitty.conf"
    assert entry.is_file()
    entry.unlink()
    assert not entry.exists()
    with patch("hydrate.hydrate.subprocess.run",
               side_effect=_active_run), \
         patch("hydrate.hydrate._host_compositor_present",
               return_value=True):
        ok = hydrate_headful(home, home / ".pixos" / "backups")
    assert ok is True
    assert entry.is_file()
    assert "Cyberpunk" in entry.read_text() or "color" in entry.read_text()


def test_hydrate_headful_never_calls_live_configurator(
        tmp_path, monkeypatch, request):
    """The tier renders purely; live-mutating entry points stay dead.

    Regression: an earlier render_headful_entry called
    generate_config/apply_current_theme, which reloaded live
    terminals, drove live tmux, rewrote browser prefs, and
    recompiled the live waybar from test runs.
    """
    import hydrate.hydrate as hh
    _with_runtime_root_pinned(monkeypatch, tmp_path)
    home = _headful_home(tmp_path)
    for name in hh.HEADFUL_CONFIG_DIRS:
        (home / ".config" / name).symlink_to(
            hh.PIXOS_ROOT / "system" / "configuration" / "config"
            / name)
    (home / "system-configuration").symlink_to(
        hh.PIXOS_ROOT / "system" / "configuration")
    import socket
    orig_gethostname = socket.gethostname
    socket.gethostname = lambda: "tp"
    # The compiler subprocess is mocked; stage its outputs (restored
    # after) so the final convergence check passes.
    wbcfg = (hh.PIXOS_ROOT / "system" / "configuration" / "config"
             / "waybar")
    staged = {}
    for d in ("config.jsonc", "style.css", "colors.css"):
        _p = wbcfg / d
        if _p.is_symlink():
            staged[str(_p)] = ("link", os.readlink(_p))
            _p.unlink()
        elif _p.is_file():
            staged[str(_p)] = ("file", _p.read_bytes())
        else:
            staged[str(_p)] = ("absent", None)
    request.addfinalizer(lambda: _restore_staged(staged))
    for d in ("config.jsonc", "style.css", "colors.css"):
        (wbcfg / d).write_text("# staged\n")
    try:
        with patch("hydrate.hydrate.subprocess.run",
                   side_effect=_active_run), \
             patch("hydrate.hydrate._host_compositor_present",
                   return_value=True):
            tc = hh._headful_configurator()
            with patch.object(tc, "generate_config",
                              side_effect=AssertionError(
                                  "live generate_config called")), \
                 patch.object(tc, "apply_current_theme",
                              side_effect=AssertionError(
                                  "live apply_current_theme called")), \
                 patch("hydrate.hydrate._headful_configurator",
                       return_value=tc):
                ok = hydrate_headful(home, home / ".pixos" / "backups")
    finally:
        socket.gethostname = orig_gethostname
    assert ok is True


def test_render_headful_entry_leaves_no_placeholders(tmp_path,
                                                      monkeypatch,
                                                      request):
    """Rendered entries substitute every {{PLACEHOLDER}}.

    Regression: the pure alacritty render shipped raw
    {{FONT_FAMILY}}/{{OPACITY}}/… tokens to the live config.
    """
    import hydrate.hydrate as hh
    home = _headful_home(tmp_path)
    cfg = hh.PIXOS_ROOT / "system" / "configuration" / "config"
    staged = {}
    for e in hh.HEADFUL_GENERATED_ENTRIES:
        p = cfg / e
        if p.is_symlink():
            staged[str(p)] = ("link", os.readlink(p))
        elif p.is_file():
            staged[str(p)] = ("file", p.read_bytes())
        else:
            staged[str(p)] = ("absent", None)
    request.addfinalizer(lambda: _restore_staged(staged))
    for e in hh.HEADFUL_GENERATED_ENTRIES:
        ok, detail = hh.render_headful_entry(e, "tp", user_home=home)
        assert ok, detail
        text = (cfg / e).read_text()
        assert "{{" not in text, f"{e} has raw placeholders"


def test_headful_state_rejects_placeholder_entries(tmp_path,
                                                    monkeypatch,
                                                    request):
    """entry_files_ok is False when an entry has raw {{tokens}}."""
    home, state = _converged_headful_home(tmp_path, request)
    assert state["entry_files_ok"] is True
    entry = home / ".config" / "alacritty" / "alacritty.toml"
    with open(entry, "a") as f:
        f.write('\n# font = "{{FONT_FAMILY}}"\n')
    with patch("hydrate.hydrate.subprocess.run",
               side_effect=_active_run):
        state = headful_state(home)
    assert state["entry_files_ok"] is False, state


def test_headful_configurator_cached(tmp_path, monkeypatch):
    import hydrate.hydrate as hh
    hh._HEADFUL_TC_CACHE.clear()
    try:
        first = hh._headful_configurator()
        second = hh._headful_configurator()
        assert first is second
    finally:
        hh._HEADFUL_TC_CACHE.clear()


def test_headful_theme_settings_propagates_load_failure(tmp_path,
                                                        monkeypatch):
    """A missing configurator fails loudly, never misthemes."""
    import hydrate.hydrate as hh
    with patch("hydrate.hydrate._headful_configurator",
               side_effect=ImportError("no configurator")):
        try:
            hh._headful_theme_settings("kitty", tmp_path)
        except ImportError:
            pass
        else:
            raise AssertionError("expected ImportError")
        ok, detail = hh.render_headful_entry(
            "kitty/kitty.conf", "tp", user_home=tmp_path)
        assert ok is False
        assert "configurator" in detail.lower() or \
            "render error" in detail.lower()


def test_hydrate_headful_never_unmasks_units(tmp_path, monkeypatch,
                                              request):
    """Units masked to /dev/null are left alone and count converged."""
    import hydrate.hydrate as hh
    _with_runtime_root_pinned(monkeypatch, tmp_path)
    home, _ = _converged_headful_home(tmp_path, request)
    masked = (home / ".config" / "systemd" / "user"
              / "agent-hud.service")
    masked.unlink()
    masked.symlink_to("/dev/null")
    with patch("hydrate.hydrate.subprocess.run",
               side_effect=_active_run), \
         patch("hydrate.hydrate._host_compositor_present",
               return_value=True):
        assert headful_state(home)["services_ok"] is True
        ok = hydrate_headful(home, home / ".pixos" / "backups")
    assert ok is True
    assert os.readlink(masked) == "/dev/null"


def test_hydrate_headful_never_overwrites_live_theme_options(tmp_path, monkeypatch, request):
    _with_runtime_root_pinned(monkeypatch, tmp_path)
    home, _ = _converged_headful_home(tmp_path, request)
    live = home / ".config" / "tmux" / "profiles" / \
        "term-config-state.json"
    if live.is_file():
        before = live.read_text()
    else:
        before = None
    with patch("hydrate.hydrate.subprocess.run",
               side_effect=_active_run), \
         patch("hydrate.hydrate._host_compositor_present",
               return_value=True):
        ok = hydrate_headful(home, home / ".pixos" / "backups")
    assert ok is True
    if before is not None:
        assert live.read_text() == before


def test_runtime_root_ok_matches_checkout(tmp_path):
    import hydrate.hydrate as hh
    link = tmp_path / "pixos"
    link.symlink_to(hh.PIXOS_ROOT)
    assert runtime_root_ok(link) is True
    assert runtime_root_ok(tmp_path / "missing") is False
    (tmp_path / "realdir").mkdir()
    assert runtime_root_ok(tmp_path / "realdir") is False
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    other = tmp_path / "other-link"
    other.symlink_to(foreign)
    assert runtime_root_ok(other) is False


def test_ensure_runtime_root_idempotent(tmp_path):
    import hydrate.hydrate as hh
    link = tmp_path / "pixos"
    link.symlink_to(hh.PIXOS_ROOT)
    seen = []

    def _runner(cmd, **kwargs):
        seen.append(cmd)
        return MagicMock(returncode=0, stdout="", stderr="")

    ok, detail = ensure_runtime_root(link, runner=_runner)
    assert ok is True
    assert seen == [], "no subprocess when already converged"


def test_ensure_runtime_root_refuses_real_dir(tmp_path):
    target = tmp_path / "pixos"
    target.mkdir()
    ok, detail = ensure_runtime_root(
        target, runner=lambda *a, **k: MagicMock(returncode=0))
    assert ok is False
    assert "refusing" in detail


def test_ensure_runtime_root_needs_escalation(tmp_path):
    def _runner(cmd, **kwargs):
        if cmd[:3] == ["sudo", "-n", "true"]:
            return MagicMock(returncode=1, stdout="", stderr="")
        raise AssertionError(f"unexpected call: {cmd}")

    ok, detail = ensure_runtime_root(tmp_path / "pixos",
                                     runner=_runner)
    assert ok is False
    assert "sudo ln -sfn" in detail


def test_ensure_runtime_root_links_one_symlink(tmp_path):
    import hydrate.hydrate as hh
    link = tmp_path / "pixos"

    def _runner(cmd, **kwargs):
        if cmd[:3] == ["sudo", "-n", "true"]:
            return MagicMock(returncode=0, stdout="", stderr="")
        assert cmd[:3] == ["sudo", "ln", "-sfn"], cmd
        assert cmd[3] == str(hh.PIXOS_ROOT.resolve()), cmd
        assert cmd[4] == str(link), cmd
        link.symlink_to(hh.PIXOS_ROOT)
        return MagicMock(returncode=0, stdout="", stderr="")

    ok, detail = ensure_runtime_root(link, runner=_runner)
    assert ok is True, detail
    assert runtime_root_ok(link) is True


def test_headful_state_reports_runtime_root(tmp_path, monkeypatch,
                                            request):
    import hydrate.hydrate as hh
    home, _ = _converged_headful_home(tmp_path, request)
    with patch("hydrate.hydrate.subprocess.run",
               side_effect=_active_run), \
         patch.object(hh, "PIXOS_RUNTIME_ROOT",
                      tmp_path / "pixos-missing"):
        state = headful_state(home)
    assert state["runtime_root_ok"] is False
    assert sorted(state) == ["configs_ok", "desktop_links_ok",
                             "entry_files_ok", "fragments_ok", "keyd_ok",
                             "runtime_root_ok", "services_ok", "waybar_ok"]


def test_ensure_desktop_menu_links_repairs_broken_symlinks(tmp_path):
    import hydrate.hydrate as hh
    repo = tmp_path / "repo"
    target = repo / "desktop" / "gtk" / "gtk-menu-client.py"
    target.parent.mkdir(parents=True)
    target.write_text("#!/usr/bin/env python3\n")
    link = repo / "system" / "configuration" / "scripts" / "gtk" / "gtk-menu-client.py"
    link.parent.mkdir(parents=True)
    # Simulate stale absolute symlink from another host
    os.symlink("/other-host/pixos/desktop/gtk/gtk-menu-client.py", link)
    home = tmp_path / "home"
    with patch.object(hh, "PIXOS_ROOT", repo):
        ok_before, issues = hh.check_desktop_menu_links(home)
        assert ok_before is False
        assert str(link) in issues
        assert hh.ensure_desktop_menu_links(home) is True
        ok_after, issues_after = hh.check_desktop_menu_links(home)
        assert ok_after is True
        assert issues_after == []
        assert not os.path.isabs(os.readlink(link))
        assert (home / ".local" / "bin" / "gtk-menu-client").resolve() == target.resolve()


def test_ensure_keyd_converged_when_missing(tmp_path, monkeypatch):
    import hydrate.hydrate as hh
    monkeypatch.setattr(hh.shutil, "which", lambda cmd: None)
    monkeypatch.setattr(hh.os.path, "isfile", lambda p: False)
    ok, detail = ensure_keyd_converged(tmp_path)
    assert ok is True
    assert "skipping" in detail


def test_find_system_keyd_binary_ignores_cli_wrapper(tmp_path, monkeypatch):
    import hydrate.hydrate as hh
    cli_wrapper = tmp_path / ".local" / "bin" / "keyd"
    cli_wrapper.parent.mkdir(parents=True)
    cli_wrapper.write_text("#!/usr/bin/env python3\n")
    monkeypatch.setattr(hh.shutil, "which", lambda cmd: str(cli_wrapper))
    monkeypatch.setattr(hh.os.path, "isfile", lambda p: False)
    assert hh._find_system_keyd_binary(tmp_path) is None

    monkeypatch.setattr(hh.shutil, "which", lambda cmd: "/usr/bin/keyd")
    monkeypatch.setattr(hh.os.path, "isfile", lambda p: p == "/usr/bin/keyd")
    assert hh._find_system_keyd_binary(tmp_path) == "/usr/bin/keyd"


def test_ensure_keyd_converged_ignores_cli_wrapper_shadowing(tmp_path, monkeypatch):
    import hydrate.hydrate as hh
    cli_wrapper = tmp_path / ".local" / "bin" / "keyd"
    cli_wrapper.parent.mkdir(parents=True)
    cli_wrapper.write_text("#!/usr/bin/env python3\n")
    monkeypatch.setattr(hh.shutil, "which", lambda cmd: str(cli_wrapper))
    monkeypatch.setattr(hh.os.path, "isfile", lambda p: False)
    ok, detail = ensure_keyd_converged(tmp_path)
    assert ok is True
    assert "skipping" in detail


def test_find_system_keyd_binary_ignores_cli_wrapper(tmp_path, monkeypatch):
    import hydrate.hydrate as hh
    cli_wrapper = tmp_path / ".local" / "bin" / "keyd"
    cli_wrapper.parent.mkdir(parents=True)
    cli_wrapper.write_text("#!/usr/bin/env python3\n")
    monkeypatch.setattr(hh.shutil, "which", lambda cmd: str(cli_wrapper))
    monkeypatch.setattr(hh.os.path, "isfile", lambda p: False)
    assert hh._find_system_keyd_binary(tmp_path) is None

    monkeypatch.setattr(hh.shutil, "which", lambda cmd: "/usr/bin/keyd")
    monkeypatch.setattr(hh.os.path, "isfile", lambda p: p == "/usr/bin/keyd")
    assert hh._find_system_keyd_binary(tmp_path) == "/usr/bin/keyd"


def test_ensure_keyd_converged_needs_escalation(tmp_path, monkeypatch):
    import hydrate.hydrate as hh
    monkeypatch.setattr(hh.shutil, "which", lambda cmd: "/usr/bin/keyd")
    monkeypatch.setattr(hh.os.path, "isfile", lambda p: True)

    def _runner(cmd, **kwargs):
        if cmd[:3] == ["sudo", "-n", "true"]:
            return MagicMock(returncode=1, stdout="", stderr="")
        if cmd[:2] == ["systemctl", "is-active"]:
            return MagicMock(returncode=1, stdout="inactive", stderr="")
        return MagicMock(returncode=0, stdout="", stderr="")

    ok, detail = ensure_keyd_converged(tmp_path, runner=_runner)
    assert ok is False
    assert "sudo systemctl enable --now keyd" in detail


def test_ensure_keyd_converged_with_sudo(tmp_path, monkeypatch):
    import hydrate.hydrate as hh
    monkeypatch.setattr(hh.shutil, "which", lambda cmd: "/usr/bin/keyd")
    monkeypatch.setattr(hh.os.path, "isfile", lambda p: True)
    seen = []

    def _runner(cmd, **kwargs):
        seen.append(cmd)
        if cmd[:3] == ["sudo", "-n", "true"]:
            return MagicMock(returncode=0, stdout="", stderr="")
        if cmd[:2] == ["systemctl", "is-active"]:
            # Active on second check
            is_second = len([c for c in seen if c[:2] == ["systemctl", "is-active"]]) > 1
            return MagicMock(returncode=0 if is_second else 1,
                             stdout="active" if is_second else "inactive",
                             stderr="")
        return MagicMock(returncode=0, stdout="", stderr="")

    ok, detail = ensure_keyd_converged(tmp_path, runner=_runner)
    assert ok is True
    assert "converged via sudo" in detail


def test_classify_screen_size_tiers():
    import hydrate.hydrate as hh
    # @tp 13.3" 1280x800 panel -> compact
    assert hh.classify_screen_size(13.3, 1280) == "compact"
    # 15.6" 1600x900 laptop -> standard
    assert hh.classify_screen_size(15.6, 1600) == "standard"
    # @inspiron 27" AIO 1920x1080 -> large
    assert hh.classify_screen_size(27.2, 1920) == "large"
    # @inspiron 24" external 1920x1080 -> large
    assert hh.classify_screen_size(23.8, 1920) == "large"
    # 34" ultrawide 3440x1440 -> ultrawide
    assert hh.classify_screen_size(34.0, 3440) == "ultrawide"


def test_sense_screen_size_auto_and_override():
    import json as _json
    import hydrate.hydrate as hh

    fake_inspiron_outputs = {
        "HDMI-A-1": {
            "name": "HDMI-A-1",
            "physical_size": [600, 340],
            "logical": {"width": 1920, "height": 1080, "scale": 1.0},
            "modes": [{"width": 1920, "height": 1080, "refresh_rate": 60000, "is_preferred": True}],
            "current_mode": 0,
        },
        "HDMI-A-2": {
            "name": "HDMI-A-2",
            "physical_size": [530, 300],
            "logical": {"width": 1920, "height": 1080, "scale": 1.0},
            "modes": [{"width": 1920, "height": 1080, "refresh_rate": 60000, "is_preferred": True}],
            "current_mode": 0,
        },
    }

    def _runner(cmd, **kwargs):
        return MagicMock(returncode=0, stdout=_json.dumps(fake_inspiron_outputs), stderr="")

    sensed = hh.sense_screen_size(requested="auto", runner=_runner)
    assert sensed["auto_sensed"] == "large"
    assert sensed["screen_size"] == "large"
    assert sensed["preset"]["height"] == 40
    assert sensed["preset"]["font_size_px"] == 13

    overridden = hh.sense_screen_size(requested="compact", runner=_runner)
    assert overridden["auto_sensed"] == "large"
    assert overridden["screen_size"] == "compact"
    assert overridden["preset"]["height"] == 34


def test_check_swap_and_zram_status(tmp_path, monkeypatch):
    import hydrate.hydrate as hh
    fake_meminfo = tmp_path / "meminfo"
    fake_meminfo.write_text("MemTotal:        3800000 kB\nSwapTotal:       2000000 kB\n")
    fake_swaps = tmp_path / "swaps"
    fake_swaps.write_text("Filename\t\t\t\tType\t\tSize\t\tUsed\t\tPriority\n/dev/zram0                              partition\t2000000\t0\t100\n")

    monkeypatch.setattr(hh.os.path, "isfile", lambda p: True if p in ("/proc/meminfo", "/proc/swaps") else False)
    real_open = open

    def fake_open(p, *args, **kwargs):
        if p == "/proc/meminfo":
            return real_open(fake_meminfo, *args, **kwargs)
        if p == "/proc/swaps":
            return real_open(fake_swaps, *args, **kwargs)
        return real_open(p, *args, **kwargs)

    monkeypatch.setattr("builtins.open", fake_open)
    monkeypatch.setattr(hh.glob, "glob", lambda pat: [])

    st = check_swap_and_zram_status()
    assert st["mem_total_kb"] == 3800000
    assert st["swap_total_kb"] == 2000000
    assert st["zram_active"] is True
    assert st["zram_size_kb"] == 2000000
    assert st["disk_swap_active"] is False


def test_ensure_zram_converged_active(monkeypatch):
    import hydrate.hydrate as hh
    monkeypatch.setattr(hh, "check_swap_and_zram_status", lambda runner=None: {
        "mem_total_kb": 4000000,
        "swap_total_kb": 2000000,
        "zram_active": True,
        "disk_swap_active": False,
        "zram_size_kb": 2000000,
        "is_flash": False,
    })
    ok, detail = ensure_zram_converged()
    assert ok is True
    assert "zram swap device active" in detail


def test_ensure_zram_converged_zero_swap_fails(monkeypatch):
    import hydrate.hydrate as hh
    monkeypatch.setattr(hh, "check_swap_and_zram_status", lambda runner=None: {
        "mem_total_kb": 3800000,
        "swap_total_kb": 0,
        "zram_active": False,
        "disk_swap_active": False,
        "zram_size_kb": 0,
        "is_flash": True,
    })
    # Sudo unavailable, non-interactive
    def _runner(cmd, **kwargs):
        return MagicMock(returncode=1, stdout="", stderr="")

    ok, detail = ensure_zram_converged(runner=_runner, interactive=False)
    assert ok is False
    assert "CRITICAL: 0B Swap / ZRAM missing" in detail


def test_ensure_zram_converged_disk_swap_low_ram_requires_zram(monkeypatch):
    import hydrate.hydrate as hh
    # RAM <= 4GB with disk swap only
    monkeypatch.setattr(hh, "check_swap_and_zram_status", lambda runner=None: {
        "mem_total_kb": 3800000,
        "swap_total_kb": 2000000,
        "zram_active": False,
        "disk_swap_active": True,
        "zram_size_kb": 0,
        "is_flash": False,
    })
    def _runner(cmd, **kwargs):
        return MagicMock(returncode=1, stdout="", stderr="")

    ok, detail = ensure_zram_converged(runner=_runner, interactive=False)
    assert ok is False
    assert "ZRAM missing on constrained host" in detail


def test_ensure_zram_converged_with_sudo(tmp_path, monkeypatch):
    import hydrate.hydrate as hh
    fake_script = tmp_path / "setup-zram.sh"
    fake_script.write_text("#!/bin/bash\nexit 0\n")
    fake_script.chmod(0o755)

    calls = []
    def _status(runner=None):
        if any("setup-zram.sh" in str(c) for c in calls):
            return {
                "mem_total_kb": 4000000,
                "swap_total_kb": 2000000,
                "zram_active": True,
                "disk_swap_active": False,
                "zram_size_kb": 2000000,
                "is_flash": False,
            }
        return {
            "mem_total_kb": 4000000,
            "swap_total_kb": 0,
            "zram_active": False,
            "disk_swap_active": False,
            "zram_size_kb": 0,
            "is_flash": False,
        }

    monkeypatch.setattr(hh, "check_swap_and_zram_status", _status)
    monkeypatch.setattr(hh, "PIXOS_ROOT", tmp_path)
    scripts_dir = tmp_path / "system" / "configuration" / "scripts" / "setup"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    real_setup = scripts_dir / "setup-zram.sh"
    real_setup.write_text("#!/bin/bash\nexit 0\n")

    def _runner(cmd, **kwargs):
        calls.append(cmd)
        return MagicMock(returncode=0, stdout="", stderr="")

    ok, detail = ensure_zram_converged(runner=_runner, interactive=False)
    assert ok is True
    assert "converged via sudo" in detail


def test_check_unit_prerequisites(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    bin_dir = home / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    real_bin = bin_dir / "my_daemon.py"
    real_bin.write_text("#!/usr/bin/env python3\n")
    real_bin.chmod(0o755)

    unit_ok = tmp_path / "good.service"
    unit_ok.write_text(f"[Service]\nExecStart=%h/.local/bin/my_daemon.py\n")

    ok, _ = check_unit_prerequisites(unit_ok, home)
    assert ok is True

    unit_missing = tmp_path / "bad.service"
    unit_missing.write_text(f"[Service]\nExecStart=/opt/missing/node/index.js\n")

    ok_bad, reason = check_unit_prerequisites(unit_missing, home)
    assert ok_bad is False
    assert "not found" in reason


def test_run_verification_point_7(tmp_path, monkeypatch):
    import hydrate.hydrate as hh
    monkeypatch.setattr(hh, "check_swap_and_zram_status", lambda runner=None: {
        "mem_total_kb": 8000000,
        "swap_total_kb": 4000000,
        "zram_active": True,
        "disk_swap_active": False,
        "zram_size_kb": 4000000,
        "is_flash": False,
    })
    # Mock points 1-6
    monkeypatch.setattr(hh.shutil, "which", lambda cmd: "/usr/bin/" + cmd)
    monkeypatch.setattr(hh.subprocess, "run", lambda *a, **kw: MagicMock(returncode=0, stdout="active"))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    (bin_dir / "pixos").write_text("#!/bin/sh\nexit 0\n")
    (bin_dir / "pixos").chmod(0o755)
    (bin_dir / "hat").write_text("#!/bin/sh\nexit 0\n")
    (bin_dir / "hat").chmod(0o755)

    pixos_dir = tmp_path / ".pixos" / "commands"
    pixos_dir.mkdir(parents=True)
    skills_dir = tmp_path / ".agents" / "skills" / "pixos-agent"
    skills_dir.mkdir(parents=True)
    (skills_dir / "SKILL.md").write_text("# Skill\n")
    niri_cfg = tmp_path / ".config" / "niri" / "config.kdl"
    niri_cfg.parent.mkdir(parents=True, exist_ok=True)
    niri_cfg.write_text("// valid\n")

    # Workstation profile has 7 points
    passed = run_verification(bin_dir, tmp_path, profile="workstation")
    assert passed is True

    # Container profile warns advisory if 0B swap, but does not hard fail Point 7
    monkeypatch.setattr(hh, "check_swap_and_zram_status", lambda runner=None: {
        "mem_total_kb": 8000000,
        "swap_total_kb": 0,
        "zram_active": False,
        "disk_swap_active": False,
        "zram_size_kb": 0,
        "is_flash": False,
    })
    passed_container = run_verification(bin_dir, tmp_path, profile="container")
    assert passed_container is True


def test_validate_niri_config_detects_errors(tmp_path, monkeypatch):
    import hydrate.hydrate as hh

    cfg = tmp_path / ".config" / "niri" / "config.kdl"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text("bad-node {}\n")
    monkeypatch.setattr(hh.shutil, "which", lambda cmd: "/usr/bin/" + cmd if cmd == "nori" else None)
    monkeypatch.setattr(
        hh.subprocess,
        "run",
        lambda *a, **kw: MagicMock(returncode=1, stdout="", stderr="Error: unexpected node `bad-node`\n"),
    )
    ok, detail = hh.validate_niri_config(tmp_path)
    assert ok is False
    assert "unexpected node" in detail


def test_check_headless_and_remote_integrations(tmp_path, monkeypatch):
    import hydrate.hydrate as hh
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    unit_dir = tmp_path / ".config" / "systemd" / "user"
    unit_dir.mkdir(parents=True)
    (unit_dir / "nori@.service").write_text("[Unit]\nDescription=nori\n")

    monkeypatch.setattr(hh.shutil, "which", lambda cmd: f"/usr/bin/{cmd}")
    monkeypatch.setattr(hh.subprocess, "run", lambda *a, **kw: MagicMock(returncode=0))

    res = hh.check_headless_and_remote_integrations(bin_dir, tmp_path)
    assert res["ok"] is True
    assert res["missing"] == []


def test_hydrate_harness_tmux(tmp_path, monkeypatch):
    import hydrate.hydrate as hh
    calls = []

    def fake_run(cmd, *a, **kw):
        calls.append(list(cmd))
        if cmd[:3] == ["systemctl", "--user", "is-active"]:
            unit = cmd[3]
            active = (tmp_path / ".config" / "systemd" / "user" / "tmux@.service").exists() and any(
                c[:4] == ["systemctl", "--user", "enable", "--now"] and unit in c for c in calls
            )
            return MagicMock(returncode=0 if active else 3, stdout="active" if active else "inactive")
        return MagicMock(returncode=0, stdout="")

    monkeypatch.setattr(hh.shutil, "which", lambda cmd: "/usr/bin/" + cmd)
    monkeypatch.setattr(hh.subprocess, "run", fake_run)

    st_before = hh.harness_tmux_state(tmp_path)
    assert st_before["ok"] is False
    assert st_before["unit_ok"] is False
    assert set(st_before["missing"]) == set(hh.HARNESS_TMUX_SOCKETS)

    ok = hh.hydrate_harness_tmux(tmp_path, tmp_path / "backups", dry_run=False)
    assert ok is True
    assert (tmp_path / ".config" / "systemd" / "user" / "tmux@.service").is_symlink()
    st_after = hh.harness_tmux_state(tmp_path)
    assert st_after["ok"] is True
    assert st_after["missing"] == []


def test_hydrate_tmux_dbus_image(tmp_path, monkeypatch):
    import hydrate.hydrate as hh
    calls = []

    def fake_run(cmd, *a, **kw):
        calls.append(list(cmd))
        if cmd[:3] == ["systemctl", "--user", "is-active"]:
            unit = cmd[3]
            active = (tmp_path / ".config" / "systemd" / "user" / unit).exists() and any(
                c[:4] == ["systemctl", "--user", "enable", "--now"] and unit in c for c in calls
            )
            return MagicMock(returncode=0 if active else 3, stdout="active" if active else "inactive")
        return MagicMock(returncode=0, stdout="")

    monkeypatch.setattr(hh.subprocess, "run", fake_run)

    st_before = hh.tmux_dbus_image_state(tmp_path)
    assert st_before["ok"] is False
    assert st_before["unit_ok"] is False

    ok = hh.hydrate_tmux_dbus_image(tmp_path, tmp_path / "backups", dry_run=False)
    assert ok is True
    assert (tmp_path / ".config" / "systemd" / "user" / hh.DBUS_IMAGE_SERVICE).is_symlink()
    st_after = hh.tmux_dbus_image_state(tmp_path)
    assert st_after["ok"] is True
    assert st_after["active"] is True


def test_headful_state_skipped_units_count_converged(tmp_path, monkeypatch, request):
    # Units whose ExecStart binary is absent are skipped by the converge
    # step; the state check must agree instead of demanding their links.
    import hydrate.hydrate as hh
    home, _ = _converged_headful_home(tmp_path, request)
    unit_dir = hh.PIXOS_ROOT / hh.SYSCONF_REL / "config" / "systemd" / "user"
    assert unit_dir.is_dir(), unit_dir
    home_units = home / ".config" / "systemd" / "user"
    removed = 0
    for u in unit_dir.iterdir():
        if not (u.is_file() and u.suffix == ".service"):
            continue
        ok_u, _ = hh.check_unit_prerequisites(u, home)
        if not ok_u:
            target = home_units / u.name
            if target.is_symlink() or target.is_file():
                target.unlink()
                removed += 1
            if removed >= 2:
                break
    assert removed >= 1, "expected at least one skippable unit in fixtures"
    with patch("hydrate.hydrate.subprocess.run",
               side_effect=_active_run):
        state = hh.headful_state(home)
    assert state["services_ok"] is True, state


def test_headful_state_theme_json_regular_file_converged(tmp_path, monkeypatch, request):
    # theme.json holds live mesh-synced host state: a regular non-empty
    # file counts as converged, and the converge step must preserve it
    # rather than replacing it with a repo symlink.
    import hydrate.hydrate as hh
    home, _ = _converged_headful_home(tmp_path, request)
    theme = home / ".config" / "system-menus" / "theme.json"
    assert theme.is_file() and not theme.is_symlink()
    with patch("hydrate.hydrate.subprocess.run",
               side_effect=_active_run):
        state = hh.headful_state(home)
    assert state["services_ok"] is True, state
    with patch("hydrate.hydrate.subprocess.run",
               side_effect=_active_run):
        ok = hh.hydrate_headful(home, home / ".pixos" / "backups",
                                verify_only=False)
    assert ok is True
    assert theme.is_file() and not theme.is_symlink(), \
        "converge must not replace live theme.json with a symlink"





def _wacom_home(monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / ".config" / "systemd" / "user").mkdir(parents=True)
    (home / ".local" / "bin").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


def test_hydrate_wacom_verify_only_never_mutates(tmp_path, monkeypatch):
    home = _wacom_home(monkeypatch, tmp_path)
    with patch("hydrate.hydrate.subprocess.run",
               return_value=MagicMock(returncode=3, stdout="inactive\n")):
        ok = hydrate_wacom(home, home / ".pixos" / "backups",
                           verify_only=True)
    assert ok is False
    for unit in WACOM_UNITS:
        assert not (home / ".config" / "systemd" / "user" / unit).exists()


def test_hydrate_wacom_converges_fresh_home(tmp_path, monkeypatch):
    home = _wacom_home(monkeypatch, tmp_path)
    with patch("hydrate.hydrate.subprocess.run",
               side_effect=_active_run), \
         patch("hydrate.hydrate._host_compositor_present",
               return_value=True):
        ok = hydrate_wacom(home, home / ".pixos" / "backups",
                           verify_only=False)
    assert ok is True
    for unit in WACOM_UNITS:
        dst = home / ".config" / "systemd" / "user" / unit
        assert dst.is_symlink(), f"{unit} not linked"


def test_hydrate_wacom_flags_stale_work_path(tmp_path, monkeypatch):
    home = _wacom_home(monkeypatch, tmp_path)
    stale = home / ".config" / "systemd" / "user" / WACOM_UNITS[0]
    stale.symlink_to("/home/super/Work/wacom-radial-menu/systemd/"
                     + WACOM_UNITS[0])
    with patch("hydrate.hydrate.subprocess.run",
               return_value=MagicMock(returncode=0, stdout="active\n")):
        state = wacom_state(home)
    assert state["installed"][WACOM_UNITS[0]] is False
    with patch("hydrate.hydrate.subprocess.run",
               side_effect=_active_run), \
         patch("hydrate.hydrate._host_compositor_present",
               return_value=True):
        ok = hydrate_wacom(home, home / ".pixos" / "backups",
                           verify_only=True)
    assert ok is False


def test_hydrate_pixelscreenlock_and_pwa_converges_unit_and_serve(tmp_path, monkeypatch):
    import hydrate.hydrate as hh

    home = tmp_path / "home"
    home.mkdir()
    (home / ".local" / "bin").mkdir(parents=True)
    psl = home / ".local" / "bin" / "pixelscreenlock"
    psl.write_text("#!/bin/sh\n", encoding="utf-8")

    seen_cmds = []

    def fake_run(cmd, **kwargs):
        seen_cmds.append(cmd)
        if cmd[:3] == ["tailscale", "serve", "status"]:
            return MagicMock(returncode=0, stdout="{}", stderr="")
        if cmd[:3] == ["systemctl", "--user", "is-active"]:
            return MagicMock(returncode=0, stdout="inactive\n", stderr="")
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(hh.shutil, "which", lambda c: f"/usr/bin/{c}" if c in ("qrencode", "tailscale") else None)
    monkeypatch.setattr(hh.subprocess, "run", fake_run)

    hh.hydrate_pixelscreenlock_and_pwa(home, home / ".pixos" / "backups", dry_run=False, verify_only=False)

    assert (home / ".config" / "hypr" / "pixelscreenlock-qr.conf").is_file()
    unit_dst = home / ".config" / "systemd" / "user" / "syscontrol-pwa.service"
    assert unit_dst.is_symlink()
    assert unit_dst.resolve() == (hh.PIXOS_ROOT / "system" / "configuration" / "config" / "systemd" / "user" / "syscontrol-pwa.service").resolve()
    assert ["tailscale", "serve", "--bg", "--https=8443", "http://127.0.0.1:7681"] in seen_cmds


def test_detect_profile_across_platforms(monkeypatch):
    import hydrate.hydrate as hh

    assert hh.detect_profile(os_name="Darwin", env={}) == "container"
    assert hh.detect_profile(os_name="Linux", env={"container": "podman"}) == "container"

    orig_exists = Path.exists
    orig_is_dir = Path.is_dir
    orig_is_file = Path.is_file

    monkeypatch.setattr(hh.Path, "exists", lambda p: False if str(p) in ("/.dockerenv", "/run/.containerenv") else orig_exists(p))
    monkeypatch.setattr(hh.Path, "is_file", lambda p: False if str(p) == "/proc/1/comm" else orig_is_file(p))
    monkeypatch.setattr(hh.Path, "is_dir", lambda p: True if str(p) == "/dev/dri" else (False if str(p) == "/sys/class/power_supply" else orig_is_dir(p)))
    assert hh.detect_profile(os_name="Linux", env={}) == "workstation"

    monkeypatch.setattr(hh.Path, "is_dir", lambda p: False if str(p) in ("/dev/dri", "/sys/class/power_supply") else orig_is_dir(p))
    assert hh.detect_profile(os_name="Linux", env={}) == "server"


def test_ensure_workstation_headless_tools_distro_dictionary(tmp_path, monkeypatch):
    import hydrate.hydrate as hh

    seen = []
    monkeypatch.setattr(hh.shutil, "which", lambda c: None)
    monkeypatch.setattr(
        hh, "load_distro_dict",
        lambda: {
            "grim": {"packages": {"debian": "grim"}},
            "wayvnc": {"packages": {"debian": "wayvnc"}},
            "wlvncc": {"packages": {"debian": None}, "notes": "build from source"},
        },
    )
    monkeypatch.setattr(hh.subprocess, "run", lambda cmd, **kw: seen.append(cmd) or MagicMock(returncode=0))

    import hydrate.priv as _priv
    monkeypatch.setattr(_priv, "has_passwordless_priv", lambda: False)

    # verify_only=True skips installation
    hh.ensure_workstation_headless_tools("debian", tmp_path, dry_run=False, verify_only=True)
    assert seen == []

    # verify_only=False installs only distro-packaged tools without failing on None
    hh.ensure_workstation_headless_tools("debian", tmp_path, dry_run=False, verify_only=False)
    assert len(seen) == 1
    assert "grim" in seen[0][2] and "wayvnc" in seen[0][2] and "wlvncc" not in seen[0][2]


def test_screen_reconcile_unit_exists_in_checkout():
    import hydrate.hydrate as hh

    unit_path = hh.PIXOS_ROOT / hh.SCREEN_RECONCILE_UNIT_REL
    assert unit_path.is_file()
    content = unit_path.read_text(encoding="utf-8")
    assert "After=graphical-session.target" in content
    assert "PartOf=graphical-session.target" in content
    assert "Type=simple" in content
    assert "screen.py virtual watch --interval 10 --grace 45" in content
    assert "Restart=always" in content
    assert "WantedBy=graphical-session.target" in content


def test_hydrate_screen_reconcile_converges_and_verifies(tmp_path, monkeypatch):
    import hydrate.hydrate as hh

    home = tmp_path / "home"
    home.mkdir()
    backup_root = home / ".pixos" / "backups"
    seen_cmds = []
    active_state = {"active": False}

    def fake_run(cmd, **kwargs):
        seen_cmds.append(cmd)
        if cmd[:3] == ["systemctl", "--user", "is-active"]:
            if active_state["active"]:
                return MagicMock(returncode=0, stdout="active\n", stderr="")
            return MagicMock(returncode=3, stdout="inactive\n", stderr="")
        if cmd[:3] == ["systemctl", "--user", "restart"]:
            active_state["active"] = True
            return MagicMock(returncode=0, stdout="", stderr="")
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(hh.subprocess, "run", fake_run)

    # verify_only=True fails before convergence without mutating
    assert hh.hydrate_screen_reconcile(home, backup_root, verify_only=True) is False
    unit_dst = home / ".config" / "systemd" / "user" / hh.SCREEN_RECONCILE_UNIT
    assert not unit_dst.exists()

    # dry_run=True succeeds without mutating or calling enable/restart
    cmds_before_dry = len(seen_cmds)
    assert hh.hydrate_screen_reconcile(home, backup_root, dry_run=True) is True
    assert not unit_dst.exists()
    assert not any("enable" in c or "restart" in c for c in seen_cmds[cmds_before_dry:])

    # Real run converges symlink + daemon-reload + enable + restart
    assert hh.hydrate_screen_reconcile(home, backup_root, dry_run=False, verify_only=False) is True
    assert unit_dst.is_symlink()
    assert unit_dst.resolve() == (hh.PIXOS_ROOT / hh.SCREEN_RECONCILE_UNIT_REL).resolve()
    assert ["systemctl", "--user", "daemon-reload"] in seen_cmds
    assert ["systemctl", "--user", "enable", hh.SCREEN_RECONCILE_UNIT] in seen_cmds
    assert ["systemctl", "--user", "restart", hh.SCREEN_RECONCILE_UNIT] in seen_cmds

    # verify_only=True passes once converged
    assert hh.hydrate_screen_reconcile(home, backup_root, verify_only=True) is True


def test_hydrate_screen_reconcile_skips_when_bus_unavailable(tmp_path, monkeypatch):
    import hydrate.hydrate as hh

    home = tmp_path / "home"
    home.mkdir()
    backup_root = home / ".pixos" / "backups"
    seen_cmds = []

    def fake_run(cmd, **kwargs):
        seen_cmds.append(cmd)
        if cmd[:3] == ["systemctl", "--user", "is-active"]:
            return MagicMock(returncode=1, stdout="", stderr="Failed to connect to bus")
        if cmd[:3] == ["systemctl", "--user", "daemon-reload"]:
            return MagicMock(returncode=1, stdout="", stderr="Failed to connect to user scope bus")
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(hh.subprocess, "run", fake_run)

    assert hh.hydrate_screen_reconcile(home, backup_root, dry_run=False, verify_only=False) is True
    unit_dst = home / ".config" / "systemd" / "user" / hh.SCREEN_RECONCILE_UNIT
    assert unit_dst.is_symlink()
    assert not any("restart" in c for c in seen_cmds)


def test_hydrate_main_skips_screen_reconcile_in_container(monkeypatch, tmp_path):
    import hydrate.hydrate as hh

    called = []
    monkeypatch.setattr(hh, "hydrate_tier_0", lambda *a, **kw: True)
    monkeypatch.setattr(hh, "hydrate_tier_1", lambda *a, **kw: True)
    monkeypatch.setattr(hh, "hydrate_tier_2", lambda *a, **kw: True)
    monkeypatch.setattr(hh, "hydrate_tier_3", lambda *a, **kw: True)
    monkeypatch.setattr(hh, "hydrate_router", lambda *a, **kw: True)
    monkeypatch.setattr(hh, "hydrate_wo_scheduler", lambda *a, **kw: True)
    monkeypatch.setattr(hh, "hydrate_wacom", lambda *a, **kw: True)
    monkeypatch.setattr(hh, "sync_sysconf_scripts_to_bin", lambda *a, **kw: None)
    monkeypatch.setattr(hh, "converge_os_net_userland", lambda *a, **kw: None)
    monkeypatch.setattr(hh, "hydrate_surface_units", lambda *a, **kw: True)
    monkeypatch.setattr(hh, "hydrate_harness_tmux", lambda *a, **kw: True)
    monkeypatch.setattr(hh, "hydrate_tmux_dbus_image", lambda *a, **kw: True)
    monkeypatch.setattr(hh, "hydrate_screen_reconcile", lambda *a, **kw: called.append(True) or True)
    monkeypatch.setattr(hh.Path, "home", staticmethod(lambda: tmp_path))

    rc = hh.main(["--tier", "all", "--profile", "container", "--dry-run"])
    assert rc == 0
    assert called == []


def test_hydrate_pixelnotify_links_unit_and_binary_when_present(tmp_path, monkeypatch):
    import hydrate.hydrate as hh

    repo = tmp_path / "repo"
    unit_src = repo / hh.PIXELNOTIFY_UNIT_REL
    bin_src = repo / hh.PIXELNOTIFY_BIN_REL
    unit_src.parent.mkdir(parents=True, exist_ok=True)
    bin_src.parent.mkdir(parents=True, exist_ok=True)
    unit_src.write_text("[Unit]\nDescription=PixelNotify\n", encoding="utf-8")
    bin_src.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    bin_src.chmod(0o755)

    home = tmp_path / "home"
    home.mkdir()
    backup_root = home / ".pixos" / "backups"
    seen_cmds = []

    def fake_run(cmd, **kwargs):
        seen_cmds.append(cmd)
        if cmd[:3] == ["systemctl", "--user", "is-active"]:
            return MagicMock(returncode=3, stdout="inactive\n", stderr="")
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(hh, "PIXOS_ROOT", repo)
    monkeypatch.setattr(hh.subprocess, "run", fake_run)

    assert hh.hydrate_pixelnotify(home, backup_root, dry_run=False, verify_only=False) is True
    unit_dst = home / ".config" / "systemd" / "user" / hh.PIXELNOTIFY_UNIT
    bin_dst = home / ".local" / "bin" / "pixelnotify"
    assert unit_dst.is_symlink() and unit_dst.resolve() == unit_src.resolve()
    assert bin_dst.is_symlink() and bin_dst.resolve() == bin_src.resolve()
    assert ["systemctl", "--user", "daemon-reload"] in seen_cmds
    assert ["systemctl", "--user", "enable", hh.PIXELNOTIFY_UNIT] in seen_cmds
    for legacy in hh.LEGACY_NOTIFY_UNITS:
        legacy_dst = home / ".config" / "systemd" / "user" / legacy
        assert legacy_dst.is_symlink() and os.readlink(legacy_dst) == "/dev/null"
    assert hh.hydrate_pixelnotify(home, backup_root, verify_only=True) is True


def test_hydrate_pixelbar_links_unit_binary_and_masks_waybar(tmp_path, monkeypatch):
    import hydrate.hydrate as hh

    repo = tmp_path / "repo"
    unit_src = repo / hh.PIXELBAR_UNIT_REL
    bin_src = repo / hh.PIXELBAR_BIN_REL
    unit_src.parent.mkdir(parents=True, exist_ok=True)
    bin_src.parent.mkdir(parents=True, exist_ok=True)
    unit_src.write_text("[Unit]\nDescription=PixelBar\n", encoding="utf-8")
    bin_src.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    bin_src.chmod(0o755)

    home = tmp_path / "home"
    home.mkdir()
    backup_root = home / ".pixos" / "backups"
    seen_cmds = []

    def fake_run(cmd, **kwargs):
        seen_cmds.append(cmd)
        if cmd[:3] == ["systemctl", "--user", "is-active"]:
            return MagicMock(returncode=3, stdout="inactive\n", stderr="")
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(hh, "PIXOS_ROOT", repo)
    monkeypatch.setattr(hh.subprocess, "run", fake_run)

    assert hh.hydrate_pixelbar(home, backup_root, dry_run=False, verify_only=False) is True
    unit_dst = home / ".config" / "systemd" / "user" / hh.PIXELBAR_UNIT
    bin_dst = home / ".local" / "bin" / "pixelbar"
    assert unit_dst.is_symlink() and unit_dst.resolve() == unit_src.resolve()
    assert bin_dst.is_symlink() and bin_dst.resolve() == bin_src.resolve()
    assert ["systemctl", "--user", "daemon-reload"] in seen_cmds
    assert ["systemctl", "--user", "enable", hh.PIXELBAR_UNIT] in seen_cmds
    for legacy in hh.LEGACY_BAR_UNITS:
        legacy_dst = home / ".config" / "systemd" / "user" / legacy
        assert legacy_dst.is_symlink() and os.readlink(legacy_dst) == "/dev/null"
    assert hh.hydrate_pixelbar(home, backup_root, verify_only=True) is True


def test_hydrate_pixelbar_nonfatal_and_keeps_waybar_when_binary_missing(tmp_path, monkeypatch):
    import hydrate.hydrate as hh

    repo = tmp_path / "repo"
    unit_src = repo / hh.PIXELBAR_UNIT_REL
    unit_src.parent.mkdir(parents=True, exist_ok=True)
    unit_src.write_text("[Unit]\nDescription=PixelBar\n", encoding="utf-8")

    home = tmp_path / "home"
    home.mkdir()
    backup_root = home / ".pixos" / "backups"

    monkeypatch.setattr(hh, "PIXOS_ROOT", repo)
    monkeypatch.setattr(
        hh.subprocess,
        "run",
        lambda *a, **kw: MagicMock(returncode=1, stdout="inactive\n", stderr=""),
    )

    assert hh.hydrate_pixelbar(home, backup_root, dry_run=False, verify_only=False) is True
    assert not (home / ".config" / "systemd" / "user" / "waybar.service").exists()
    assert hh.hydrate_pixelbar(home, backup_root, verify_only=True) is True


def test_hydrate_pixelnotify_nonfatal_when_binary_missing(tmp_path, monkeypatch):
    import hydrate.hydrate as hh

    repo = tmp_path / "repo"
    unit_src = repo / hh.PIXELNOTIFY_UNIT_REL
    unit_src.parent.mkdir(parents=True, exist_ok=True)
    unit_src.write_text("[Unit]\nDescription=PixelNotify\n", encoding="utf-8")

    home = tmp_path / "home"
    home.mkdir()
    backup_root = home / ".pixos" / "backups"

    monkeypatch.setattr(hh, "PIXOS_ROOT", repo)
    monkeypatch.setattr(
        hh.subprocess,
        "run",
        lambda *a, **kw: MagicMock(returncode=1, stdout="inactive\n", stderr=""),
    )

    assert hh.hydrate_pixelnotify(home, backup_root, dry_run=False, verify_only=False) is True
    unit_dst = home / ".config" / "systemd" / "user" / hh.PIXELNOTIFY_UNIT
    bin_dst = home / ".local" / "bin" / "pixelnotify"
    assert unit_dst.is_symlink() and unit_dst.resolve() == unit_src.resolve()
    assert not bin_dst.exists()
    assert hh.hydrate_pixelnotify(home, backup_root, verify_only=True) is True


def test_hydrate_pixelnotify_respects_masked_unit(tmp_path, monkeypatch):
    import hydrate.hydrate as hh

    repo = tmp_path / "repo"
    unit_src = repo / hh.PIXELNOTIFY_UNIT_REL
    unit_src.parent.mkdir(parents=True, exist_ok=True)
    unit_src.write_text("[Unit]\nDescription=PixelNotify\n", encoding="utf-8")

    home = tmp_path / "home"
    unit_dst = home / ".config" / "systemd" / "user" / hh.PIXELNOTIFY_UNIT
    unit_dst.parent.mkdir(parents=True, exist_ok=True)
    unit_dst.symlink_to("/dev/null")

    monkeypatch.setattr(hh, "PIXOS_ROOT", repo)
    monkeypatch.setattr(
        hh.subprocess,
        "run",
        lambda *a, **kw: MagicMock(returncode=1, stdout="inactive\n", stderr=""),
    )

    assert hh.hydrate_pixelnotify(home, home / ".pixos" / "backups") is True
    assert os.readlink(unit_dst) == "/dev/null"


def test_refresh_live_desktop_reloads_pixelnotify(monkeypatch):
    import hydrate.hydrate as hh

    seen = []
    monkeypatch.setattr(
        hh.shutil,
        "which",
        lambda name: f"/usr/local/bin/{name}" if name in ("swaync-client", "pixelnotify") else None,
    )

    def fake_run(cmd, **kwargs):
        seen.append(cmd)
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(hh.subprocess, "run", fake_run)
    logs = hh.refresh_live_desktop()
    assert ["/usr/local/bin/pixelnotify", "ctl", "reload"] in seen
    assert any("pixelnotify ctl reload" in line for line in logs)


def test_hydrate_waypipe_links_scripts_units_and_optional_bins(tmp_path, monkeypatch):
    import hydrate.hydrate as hh

    repo = tmp_path / "repo"
    (repo / hh.WAYPIPE_CONFIG_DEFAULTS_REL).parent.mkdir(parents=True, exist_ok=True)
    (repo / hh.WAYPIPE_CONFIG_DEFAULTS_REL).write_text("[transport]\ncompression = 'zstd'\n", encoding="utf-8")
    for rel_src, _ in hh.WAYPIPE_BIN_LINKS:
        p = repo / rel_src
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    for _, rel_src in hh.WAYPIPE_UNITS:
        p = repo / rel_src
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("[Unit]\nDescription=Waypipe\n", encoding="utf-8")
    shim_src = repo / "target/release/waypipe-shim"
    shim_src.parent.mkdir(parents=True, exist_ok=True)
    shim_src.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    shim_src.chmod(0o755)

    home = tmp_path / "home"
    home.mkdir()
    backup_root = home / ".pixos" / "backups"
    seen_cmds = []

    def fake_run(cmd, **kwargs):
        seen_cmds.append(cmd)
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(hh, "PIXOS_ROOT", repo)
    monkeypatch.setattr(hh.subprocess, "run", fake_run)
    monkeypatch.setattr(hh.shutil, "which", lambda name: None)

    assert hh.hydrate_waypipe(home, backup_root, dry_run=False, verify_only=False, profile="workstation") is True
    for rel_src, name in hh.WAYPIPE_BIN_LINKS:
        dst = home / ".local" / "bin" / name
        assert dst.is_symlink() and dst.resolve() == (repo / rel_src).resolve()
    assert (home / ".local" / "bin" / "waypipe-shim").is_symlink()
    for unit_name, _ in hh.WAYPIPE_UNITS:
        assert (home / ".config" / "systemd" / "user" / unit_name).is_symlink()
    assert ["systemctl", "--user", "daemon-reload"] in seen_cmds
    assert ["systemctl", "--user", "enable", "--now", hh.WAYPIPE_SLEEP_GUARD_UNIT] in seen_cmds
    assert ["systemctl", "--user", "enable", hh.WAYPIPE_SYSCONTROL_UNIT] in seen_cmds
    assert ["systemctl", "--user", "enable", hh.WAYPIPE_PORTAL_BRIDGE_UNIT] in seen_cmds
    assert ["systemctl", "--user", "enable", hh.WAYPIPE_FILE_PICKER_UNIT] in seen_cmds
    assert hh.hydrate_waypipe(home, backup_root, verify_only=True, profile="workstation") is True

