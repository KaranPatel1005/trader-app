"""ops/install_services.py: templates, tool lookup, repo check, install/uninstall with a fake launchctl.

Nothing here runs launchctl, writes to the real ~/Library/LaunchAgents, needs cloudflared, or reads .env.
"""
import datetime as dt
import functools
import plistlib
import stat
import string
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from backend.settings import Settings
from ops import install_services as inst

BACKEND = "com.traderapp.backend"
TUNNEL = "com.traderapp.tunnel"
UV = "/opt/homebrew/bin/uv"
CF = "/opt/homebrew/bin/cloudflared"
TOOLS = {"UV": UV, "CLOUDFLARED": CF}
SECRET_DB = "postgresql://owner:hunter2-db@db.example.invalid:5432/postgres"
SECRET_KEY = "sb_secret_abcdefghijklmnop"


def values(tmp_path: Path) -> dict:
    return {"REPO": str(tmp_path / "TraderApp"), "UV": UV, "CLOUDFLARED": CF,
            "LOG_DIR": str(tmp_path / "logs"), "HOME": str(tmp_path)}


def fake_settings(log_dir: Path, dev_clock_start=None, feed="groww", **kw):
    fields = {"database_url": SecretStr(SECRET_DB), "test_database_url": SecretStr(SECRET_DB),
              "supabase_url": "https://ref.supabase.invalid", "supabase_secret_key": SecretStr(SECRET_KEY)}
    fields.update(kw)
    ns = SimpleNamespace(log_dir=log_dir, dev_clock_start=dev_clock_start, feed=feed, **fields)
    ns.require = functools.partial(Settings.require, ns)  # the backend's own check, on the fake
    return ns


class FakeLaunchctl:
    """Records launchctl calls and keeps a loaded flag per label."""

    def __init__(self, loaded=(), bootstrap_failures=0, print_fails_after_bootstrap=False,
                 bootout_unloads=True):
        self.calls: list[list[str]] = []
        self.loaded = set(loaded)
        self.bootstrap_failures = bootstrap_failures
        self.print_fails_after_bootstrap = print_fails_after_bootstrap
        self.bootout_unloads = bootout_unloads

    def __call__(self, args):
        self.calls.append(list(args))
        assert args[0] == "launchctl"
        verb = args[1]
        if verb == "bootout":
            label = args[2].rsplit("/", 1)[1]
            if label in self.loaded and self.bootout_unloads:
                self.loaded.discard(label)
                return subprocess.CompletedProcess(args, 0, "", "")
            return subprocess.CompletedProcess(args, 3, "", "No such process")
        if verb == "print":
            label = args[2].rsplit("/", 1)[1]
            if label in self.loaded:
                return subprocess.CompletedProcess(args, 0, f"gui/501/{label} = {{\n\tstate = running\n}}\n", "")
            return subprocess.CompletedProcess(args, 113, "", "Could not find service")
        if verb == "bootstrap":
            if self.bootstrap_failures > 0:
                self.bootstrap_failures -= 1
                return subprocess.CompletedProcess(args, 5, "", "Bootstrap failed: 5: Input/output error")
            label = Path(args[3]).stem
            if not self.print_fails_after_bootstrap:
                self.loaded.add(label)
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(f"unexpected launchctl verb {verb}")

    def verbs(self, verb):
        return [c for c in self.calls if c[1] == verb]


def run_main(tmp_path, argv, run=None, settings=None, tools=TOOLS):
    sleeps = []
    repo = tmp_path / "TraderApp"
    repo.mkdir(exist_ok=True)
    (repo / ".env").touch()  # present (the settings themselves are injected)
    code = inst.main(argv, repo=repo, home=tmp_path, agents_dir=tmp_path / "LaunchAgents", uid=501,
                     run=run if run is not None else FakeLaunchctl(), tools=tools,
                     settings=settings if settings is not None else fake_settings(tmp_path / "logs"),
                     sleep=sleeps.append)
    return code, sleeps


def test_render_backend_plist_valid_and_complete(tmp_path):
    v = values(tmp_path)
    data = inst.render(BACKEND, v)
    assert b"$" not in data
    p = plistlib.loads(data)
    assert p["Label"] == BACKEND
    assert p["ProgramArguments"] == [UV, "run", "--frozen", "python", "-m", "backend.main"]
    assert p["WorkingDirectory"] == v["REPO"]
    assert p["RunAtLoad"] is True
    assert p["KeepAlive"] is True
    assert p["ThrottleInterval"] == 30
    assert p["ProcessType"] == "Interactive"
    assert p["ExitTimeOut"] == 20 and isinstance(p["ExitTimeOut"], int)
    assert p["EnvironmentVariables"] == {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin",
                                         "PYTHONUNBUFFERED": "1"}
    assert p["StandardOutPath"] == p["StandardErrorPath"] == f"{v['LOG_DIR']}/launchd-backend.log"


def test_exit_timeout_covers_the_backend_shutdown_waits():
    from backend import main as backend_main
    p = plistlib.loads(inst.render(BACKEND, {"REPO": "/r", "UV": UV, "CLOUDFLARED": CF,
                                             "LOG_DIR": "/l", "HOME": "/h"}))
    assert p["ExitTimeOut"] > backend_main.SHUTDOWN_WAIT + backend_main.FEED_SHUTDOWN_WAIT


def test_render_tunnel_plist_metrics_and_url(tmp_path):
    v = values(tmp_path)
    p = plistlib.loads(inst.render(TUNNEL, v))
    assert p["Label"] == TUNNEL
    assert p["ProgramArguments"] == [CF, "tunnel", "--no-autoupdate", "--metrics", "127.0.0.1:20241",
                                     "--url", "http://127.0.0.1:8000"]
    assert p["RunAtLoad"] is True and p["KeepAlive"] is True and p["ThrottleInterval"] == 30
    assert p["StandardOutPath"] == p["StandardErrorPath"] == f"{v['LOG_DIR']}/tunnel.log"


def test_render_escapes_xml_and_refuses_leftover_dollar(tmp_path):
    v = values(tmp_path) | {"REPO": "/Users/a&b/TraderApp"}
    assert plistlib.loads(inst.render(BACKEND, v))["WorkingDirectory"] == "/Users/a&b/TraderApp"
    with pytest.raises(ValueError):
        inst.render(BACKEND, values(tmp_path) | {"REPO": "/Users/$x/TraderApp"})
    with pytest.raises(KeyError):
        inst.render(BACKEND, {"UV": UV})


def test_templates_use_only_the_allowed_placeholders():
    for label in (BACKEND, TUNNEL):
        text = inst.template_path(label).read_text()
        assert set(string.Template(text).get_identifiers()) <= {"REPO", "UV", "CLOUDFLARED", "LOG_DIR", "HOME"}


def test_templates_hold_no_secret_or_env_values():
    for label in (BACKEND, TUNNEL):
        text = inst.template_path(label).read_text().lower()
        for bad in ("sb_secret", "postgres", "totp", "database_url", "supabase", "groww"):
            assert bad not in text, (label, bad)


def test_install_bootstraps_and_uninstall_boots_out(tmp_path, capsys):
    run = FakeLaunchctl(loaded={BACKEND})  # an old backend agent is loaded; the tunnel is not
    code, sleeps = run_main(tmp_path, [], run=run)
    assert code == 0
    agents = tmp_path / "LaunchAgents"
    for label in (BACKEND, TUNNEL):
        f = agents / f"{label}.plist"
        assert stat.S_IMODE(f.stat().st_mode) == 0o644
        assert plistlib.loads(f.read_bytes())["Label"] == label
        assert ["launchctl", "bootout", f"gui/501/{label}"] in run.calls
        assert ["launchctl", "bootstrap", "gui/501", str(f)] in run.calls
    assert run.loaded == {BACKEND, TUNNEL}
    logs = tmp_path / "logs"
    assert logs.is_dir() and stat.S_IMODE(logs.stat().st_mode) == 0o700
    # bootout comes before bootstrap for each label
    for label in (BACKEND, TUNNEL):
        i_out = run.calls.index(["launchctl", "bootout", f"gui/501/{label}"])
        i_in = next(i for i, c in enumerate(run.calls) if c[1] == "bootstrap" and label in c[3])
        assert i_out < i_in
    out = capsys.readouterr().out
    assert "state = running" in out

    run2 = FakeLaunchctl(loaded={BACKEND, TUNNEL})
    code, _ = run_main(tmp_path, ["--uninstall"], run=run2)
    assert code == 0
    assert run2.loaded == set()
    assert not (agents / f"{BACKEND}.plist").exists() and not (agents / f"{TUNNEL}.plist").exists()
    assert run2.verbs("bootstrap") == []


def test_install_waits_until_the_old_agent_is_unloaded(tmp_path):
    class SlowUnload(FakeLaunchctl):
        def __init__(self):
            super().__init__(loaded={BACKEND})
            self.prints_left = 3

        def __call__(self, args):
            if args[1] == "bootout":
                self.calls.append(list(args))
                return subprocess.CompletedProcess(args, 0, "", "")
            if args[1] == "print" and BACKEND in args[2] and BACKEND in self.loaded:
                self.prints_left -= 1
                if self.prints_left == 0:
                    self.loaded.discard(BACKEND)
            return super().__call__(args)

    run = SlowUnload()
    code, sleeps = run_main(tmp_path, [], run=run)
    assert code == 0
    assert sleeps.count(1) >= 2


def test_install_fails_when_the_old_agent_never_unloads(tmp_path, capsys):
    run = FakeLaunchctl(loaded={BACKEND}, bootout_unloads=False)
    code, sleeps = run_main(tmp_path, [], run=run)
    assert code != 0
    assert sum(s for s in sleeps if s == 1) >= 30
    assert run.verbs("bootstrap") == []
    assert BACKEND in capsys.readouterr().err


def test_dry_run_runs_nothing(tmp_path, capsys):
    run = FakeLaunchctl()
    code, sleeps = run_main(tmp_path, ["--dry-run"], run=run)
    assert code == 0
    assert run.calls == []
    assert sleeps == []
    assert not (tmp_path / "LaunchAgents").exists()
    assert not (tmp_path / "logs").exists()
    out = capsys.readouterr().out
    assert out.count("<plist") == 2
    assert BACKEND in out and TUNNEL in out


def test_output_never_shows_secrets(tmp_path, capsys):
    run_main(tmp_path, ["--dry-run"])
    run_main(tmp_path, [])
    run_main(tmp_path, ["--uninstall"], run=FakeLaunchctl(loaded={BACKEND, TUNNEL}))
    captured = capsys.readouterr()
    for text in (captured.out, captured.err):
        assert "hunter2" not in text and SECRET_KEY not in text and "postgresql" not in text


def test_missing_cloudflared_names_brew(monkeypatch, tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        inst.find_tools(which=lambda name: UV if name == "uv" else None, homebrew=tmp_path)
    assert e.value.code not in (0, None)
    assert "brew install cloudflared" in capsys.readouterr().err


def test_missing_uv_names_brew(tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        inst.find_tools(which=lambda name: CF if name == "cloudflared" else None, homebrew=tmp_path)
    assert e.value.code not in (0, None)
    assert "brew install uv" in capsys.readouterr().err


def test_find_tools_falls_back_to_homebrew(tmp_path):
    for name in ("uv", "cloudflared"):
        f = tmp_path / name
        f.write_text("#!/bin/sh\n")
        f.chmod(0o755)
    assert inst.find_tools(which=lambda name: None, homebrew=tmp_path) == {
        "UV": str(tmp_path / "uv"), "CLOUDFLARED": str(tmp_path / "cloudflared")}
    assert inst.find_tools(which=lambda name: f"/x/{name}", homebrew=tmp_path) == {
        "UV": "/x/uv", "CLOUDFLARED": "/x/cloudflared"}


@pytest.mark.parametrize("folder", ["Desktop", "Documents", "Downloads"])
def test_refuses_repo_under_desktop(tmp_path, capsys, folder):
    with pytest.raises(SystemExit) as e:
        inst.check_repo(tmp_path / folder / "x", home=tmp_path)
    assert e.value.code not in (0, None)
    assert "backend/README.md" in capsys.readouterr().err


def test_accepts_deploy_checkout(tmp_path):
    inst.check_repo(tmp_path / "TraderApp", home=tmp_path)  # no exit


def test_main_refuses_desktop_repo_before_anything_else(tmp_path):
    run = FakeLaunchctl()
    repo = tmp_path / "Desktop" / "Trader-App"
    repo.mkdir(parents=True)
    with pytest.raises(SystemExit) as e:
        inst.main(["--dry-run"], repo=repo, home=tmp_path, agents_dir=tmp_path / "LA", uid=501, run=run,
                  tools=TOOLS, settings=fake_settings(tmp_path / "logs"), sleep=lambda s: None)
    assert e.value.code not in (0, None)
    assert run.calls == []


def test_bootstrap_retries_and_fails_loudly(tmp_path, capsys):
    run = FakeLaunchctl(bootstrap_failures=2)
    code, sleeps = run_main(tmp_path, [], run=run)
    assert code == 0
    assert sleeps.count(2) == 2

    run = FakeLaunchctl(bootstrap_failures=100)
    code, sleeps = run_main(tmp_path, [], run=run)
    assert code != 0
    assert len(run.verbs("bootstrap")) == 1 + inst.BOOTSTRAP_RETRIES
    assert "bootstrap" in capsys.readouterr().err

    run = FakeLaunchctl(print_fails_after_bootstrap=True)
    code, _ = run_main(tmp_path, [], run=run)
    assert code != 0
    assert "not loaded" in capsys.readouterr().err


def test_log_dir_from_settings_in_both_plists(tmp_path, capsys):
    log_dir = tmp_path / "custom-logs"
    code, _ = run_main(tmp_path, [], settings=fake_settings(log_dir))
    assert code == 0
    agents = tmp_path / "LaunchAgents"
    b = plistlib.loads((agents / f"{BACKEND}.plist").read_bytes())
    t = plistlib.loads((agents / f"{TUNNEL}.plist").read_bytes())
    assert b["StandardOutPath"] == str(log_dir / "launchd-backend.log")
    assert t["StandardOutPath"] == str(log_dir / "tunnel.log")
    assert log_dir.is_dir()


def test_plain_log_names_match_the_backend():
    from backend import main as backend_main
    names = set()
    for label in (BACKEND, TUNNEL):
        p = plistlib.loads(inst.render(label, {"REPO": "/r", "UV": UV, "CLOUDFLARED": CF,
                                               "LOG_DIR": "/l", "HOME": "/h"}))
        names |= {Path(p["StandardOutPath"]).name, Path(p["StandardErrorPath"]).name}
    assert names == set(backend_main.PLAIN_LOGS)


def test_refuses_dev_clock_start(tmp_path, capsys):
    settings = fake_settings(tmp_path / "logs",
                             dev_clock_start=dt.datetime(2026, 12, 8, 10, tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30))))
    run = FakeLaunchctl()
    with pytest.raises(SystemExit) as e:
        run_main(tmp_path, ["--dry-run"], run=run, settings=settings)
    assert e.value.code not in (0, None)
    assert "DEV_CLOCK_START" in capsys.readouterr().err
    assert run.calls == []


def test_load_settings_reads_the_repo_env_file(tmp_path, monkeypatch, capsys):
    for name in ("LOG_DIR", "DEV_CLOCK_START", "FEED", "DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    repo = tmp_path / "TraderApp"
    repo.mkdir()
    (repo / ".env").write_text(f"DATABASE_URL={SECRET_DB}\nLOG_DIR={tmp_path / 'envlogs'}\n")
    monkeypatch.chdir(tmp_path)  # not the repo: the file must be found through the repo path
    assert inst.load_settings(repo).log_dir == tmp_path / "envlogs"

    (repo / ".env").write_text(f"DATABASE_URL={SECRET_DB}\nFEED=groww\n"
                               "DEV_CLOCK_START=2026-12-08T10:00:00+05:30\n")
    with pytest.raises(SystemExit) as e:
        inst.load_settings(repo)
    assert e.value.code not in (0, None)
    captured = capsys.readouterr()
    assert "hunter2" not in captured.out + captured.err
    assert "DEV_CLOCK_START" in captured.err


# ---- Final review F5/F7: the installer refuses a missing or incomplete .env, a fake feed and a relative LOG_DIR --


def test_refuses_a_missing_env_file(tmp_path, capsys):
    repo = tmp_path / "TraderApp"
    repo.mkdir()
    run = FakeLaunchctl()
    with pytest.raises(SystemExit) as e:
        inst.main(["--dry-run"], repo=repo, home=tmp_path, agents_dir=tmp_path / "LA", uid=501, run=run,
                  tools=TOOLS, settings=fake_settings(tmp_path / "logs"), sleep=lambda s: None)
    assert e.value.code not in (0, None)
    assert ".env" in capsys.readouterr().err and run.calls == []
    assert not (tmp_path / "LA").exists()


@pytest.mark.parametrize("field", ["database_url", "supabase_url", "supabase_secret_key"])
def test_refuses_missing_required_settings_naming_only_the_field(tmp_path, capsys, field):
    run = FakeLaunchctl()
    with pytest.raises(SystemExit) as e:
        run_main(tmp_path, [], run=run, settings=fake_settings(tmp_path / "logs", **{field: None}))
    assert e.value.code not in (0, None)
    captured = capsys.readouterr()
    assert field.upper() in captured.err
    for secret in ("hunter2", SECRET_KEY, "ref.supabase"):
        assert secret not in captured.out + captured.err
    assert run.calls == []


def test_refuses_the_fake_feed_unless_allowed(tmp_path, capsys):
    run = FakeLaunchctl()
    with pytest.raises(SystemExit) as e:
        run_main(tmp_path, [], run=run, settings=fake_settings(tmp_path / "logs", feed="fake"))
    assert e.value.code not in (0, None)
    err = capsys.readouterr().err
    assert "FEED=groww" in err and "--allow-fake" in err and run.calls == []
    code, _ = run_main(tmp_path, ["--allow-fake"], run=run, settings=fake_settings(tmp_path / "logs", feed="fake"))
    assert code == 0 and run.verbs("bootstrap")
    assert "fake prices" in capsys.readouterr().err  # still warned


def test_refuses_a_relative_log_dir(tmp_path, capsys):
    run = FakeLaunchctl()
    with pytest.raises(SystemExit):
        run_main(tmp_path, ["--dry-run"], run=run, settings=fake_settings(Path("logs")))
    assert "LOG_DIR" in capsys.readouterr().err and run.calls == []


def test_load_settings_expands_or_refuses_log_dir(tmp_path, monkeypatch, capsys):
    for name in ("LOG_DIR", "DEV_CLOCK_START", "FEED", "DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = tmp_path / "TraderApp"
    repo.mkdir()
    (repo / ".env").write_text("LOG_DIR=~/applogs\n")
    assert inst.load_settings(repo).log_dir == tmp_path / "applogs"
    for bad in ("", "relative/logs"):
        (repo / ".env").write_text(f"LOG_DIR={bad}\n")
        with pytest.raises(SystemExit):
            inst.load_settings(repo)
        assert "LOG_DIR" in capsys.readouterr().err
