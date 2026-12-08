"""Install the launchd agents for the backend and the Cloudflare quick tunnel.

    uv run python ops/install_services.py [--dry-run] [--uninstall] [--allow-fake]

Run it from the deploy checkout (~/TraderApp), never from ~/Desktop, ~/Documents or ~/Downloads:
macOS privacy protection blocks launchd agents from those folders (see backend/README.md).

It refuses a missing .env, a .env without DATABASE_URL, SUPABASE_URL or SUPABASE_SECRET_KEY (named, never
shown), DEV_CLOCK_START, a relative LOG_DIR, and FEED other than groww unless --allow-fake is given.

The only setting printed is LOG_DIR. Secrets stay in .env and the Keychain; the plists hold none.
"""
from __future__ import annotations

import argparse
import os
import plistlib
import shutil
import string
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from xml.sax.saxutils import escape

REPO = Path(__file__).resolve().parents[1]
TEMPLATES = Path(__file__).resolve().parent / "launchd"
BACKEND = "com.traderapp.backend"
TUNNEL = "com.traderapp.tunnel"
LABELS = (BACKEND, TUNNEL)
PLACEHOLDERS = frozenset({"REPO", "UV", "CLOUDFLARED", "LOG_DIR", "HOME"})
PROTECTED = ("Desktop", "Documents", "Downloads")
HOMEBREW = Path("/opt/homebrew/bin")
UNLOAD_WAIT = 30  # seconds to wait for an old agent to unload, polled every second
BOOTSTRAP_RETRIES = 3  # retries after a failed bootstrap
BOOTSTRAP_PAUSE = 2  # seconds between bootstrap attempts
RUNBOOK = "backend/README.md, section 'Deploy checkout'"
REQUIRED = ("database_url", "supabase_url", "supabase_secret_key")

Run = Callable[[list[str]], subprocess.CompletedProcess]


def fail(message: str) -> None:
    print(message, file=sys.stderr)
    raise SystemExit(1)


def template_path(label: str) -> Path:
    return TEMPLATES / f"{label}.plist.in"


def render(name: str, values: dict) -> bytes:
    """Fill the template's placeholders, check the result parses as a plist and holds no '$'."""
    template = string.Template(template_path(name).read_text())
    unknown = set(template.get_identifiers()) - PLACEHOLDERS
    if unknown:
        raise ValueError(f"{name}: unexpected placeholder(s) {sorted(unknown)}")
    text = template.substitute({k: escape(str(v)) for k, v in values.items()})
    if "$" in text:
        raise ValueError(f"{name}: '$' left over after rendering")
    data = text.encode()
    plistlib.loads(data)  # raises on an invalid plist
    return data


def find_tools(which: Callable[[str], str | None] = shutil.which, homebrew: Path = HOMEBREW) -> dict:
    """Absolute paths of uv and cloudflared: PATH first, then Homebrew's bin."""
    tools = {}
    for key, name in (("UV", "uv"), ("CLOUDFLARED", "cloudflared")):
        found = which(name)
        if not found:
            candidate = homebrew / name
            if candidate.is_file() and os.access(candidate, os.X_OK):
                found = str(candidate)
        if not found:
            fail(f"{name} not found on PATH or in {homebrew}. Install it with: brew install {name}")
        tools[key] = found
    return tools


def check_repo(repo: Path, home: Path) -> None:
    """Refuse a checkout under ~/Desktop, ~/Documents or ~/Downloads (Decision 15)."""
    repo = repo.resolve()
    for folder in PROTECTED:
        if repo.is_relative_to((home / folder).resolve()):
            fail(f"Refusing to install from {repo}: macOS privacy protection blocks launchd agents "
                 f"in ~/{folder}. Install from the deploy checkout ~/TraderApp instead; see {RUNBOOK}.")


def load_settings(repo: Path):
    """The backend's Settings, from the repo's .env. Errors name the setting, never its value."""
    sys.path.insert(0, str(repo))
    from pydantic import ValidationError

    from backend.settings import Settings
    try:
        return Settings(_env_file=repo / ".env")
    except ValidationError as e:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']).upper() or 'settings'}: {err['msg']}"
            for err in e.errors(include_input=False, include_url=False))
        fail(f"The settings in {repo / '.env'} do not load: {problems}")


def label_target(uid: int, label: str) -> str:
    return f"gui/{uid}/{label}"


def is_loaded(run: Run, uid: int, label: str) -> bool:
    return run(["launchctl", "print", label_target(uid, label)]).returncode == 0


def unload(run: Run, uid: int, label: str, sleep: Callable[[float], None]) -> bool:
    """Boot the agent out (a failure is fine: it may not be loaded) and wait until it is gone."""
    run(["launchctl", "bootout", label_target(uid, label)])
    for _ in range(UNLOAD_WAIT):
        if not is_loaded(run, uid, label):
            return True
        sleep(1)
    return not is_loaded(run, uid, label)


def state_line(output: str) -> str:
    for line in output.splitlines():
        if line.strip().startswith("state ="):
            return line.strip()
    return "state unknown"


def install_one(label: str, plist: Path, uid: int, run: Run, sleep: Callable[[float], None]) -> bool:
    if not unload(run, uid, label, sleep):
        print(f"{label}: the old agent is still loaded after {UNLOAD_WAIT} s; not installing.",
              file=sys.stderr)
        return False
    for attempt in range(1 + BOOTSTRAP_RETRIES):
        if attempt:
            sleep(BOOTSTRAP_PAUSE)
        result = run(["launchctl", "bootstrap", f"gui/{uid}", str(plist)])
        if result.returncode == 0:
            break
    else:
        print(f"{label}: launchctl bootstrap failed {1 + BOOTSTRAP_RETRIES} times "
              f"(exit {result.returncode}).", file=sys.stderr)
        return False
    printed = run(["launchctl", "print", label_target(uid, label)])
    if printed.returncode != 0:
        print(f"{label}: not loaded after bootstrap.", file=sys.stderr)
        return False
    print(f"{label}: {state_line(printed.stdout)}")
    return True


def main(argv: list[str] | None = None, *, repo: Path = REPO, home: Path | None = None,
         agents_dir: Path | None = None, uid: int | None = None, run: Run | None = None,
         tools: dict | None = None, settings=None, sleep: Callable[[float], None] = time.sleep) -> int:
    parser = argparse.ArgumentParser(description="Install the TraderApp launchd agents.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="print the rendered plists, run nothing")
    mode.add_argument("--uninstall", action="store_true", help="boot out both agents and remove them")
    parser.add_argument("--allow-fake", action="store_true",
                        help="install even though FEED is not groww (the service then serves fake prices)")
    args = parser.parse_args(argv)

    home = Path.home() if home is None else home
    agents_dir = home / "Library" / "LaunchAgents" if agents_dir is None else agents_dir
    uid = os.getuid() if uid is None else uid
    if run is None:
        def run(cmd: list[str]) -> subprocess.CompletedProcess:
            return subprocess.run(cmd, capture_output=True, text=True)

    if args.uninstall:
        ok = True
        for label in reversed(LABELS):
            if unload(run, uid, label, sleep):
                (agents_dir / f"{label}.plist").unlink(missing_ok=True)
                print(f"{label}: removed")
            else:
                print(f"{label}: still loaded after {UNLOAD_WAIT} s; plist kept.", file=sys.stderr)
                ok = False
        return 0 if ok else 1

    check_repo(repo, home)
    env_file = repo / ".env"
    if not env_file.is_file():
        fail(f"No .env in {repo}. Copy it across yourself first; see {RUNBOOK}.")
    tools = find_tools() if tools is None else tools
    settings = load_settings(repo) if settings is None else settings
    if settings.dev_clock_start is not None:
        fail("DEV_CLOCK_START is set in .env. The installed services run on the real clock: "
             "remove it and run again.")
    try:
        settings.require(*REQUIRED)
    except RuntimeError as e:  # its message names the fields only, never a value
        fail(f"{e} ({env_file}). The backend would not start without them.")
    if settings.feed != "groww":
        if not args.allow_fake:
            fail(f"FEED is {settings.feed!r}, not groww: the installed service would serve fake prices to "
                 "learners. Set FEED=groww in .env (backend/README.md section 7), or pass --allow-fake.")
        print(f"Warning: FEED={settings.feed}: the installed service serves fake prices (--allow-fake).",
              file=sys.stderr)
    log_dir = Path(settings.log_dir)
    if not log_dir.is_absolute():
        fail(f"LOG_DIR must be an absolute path, not {log_dir}: launchd does not resolve relative paths.")
    values = {"REPO": str(repo.resolve()), "UV": tools["UV"], "CLOUDFLARED": tools["CLOUDFLARED"],
              "LOG_DIR": str(log_dir), "HOME": str(home)}
    rendered = {label: render(label, values) for label in LABELS}

    print(f"LOG_DIR: {log_dir}")
    if args.dry_run:
        for label, data in rendered.items():
            print(f"--- {agents_dir / f'{label}.plist'}")
            print(data.decode())
        print("Dry run: nothing written, nothing run.")
        return 0

    log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    log_dir.chmod(0o700)
    agents_dir.mkdir(parents=True, exist_ok=True)
    for label, data in rendered.items():
        plist = agents_dir / f"{label}.plist"
        plist.write_bytes(data)
        plist.chmod(0o644)
        if not install_one(label, plist, uid, run, sleep):
            return 1  # stop at the first agent that does not load
    return 0


if __name__ == "__main__":
    sys.exit(main())
