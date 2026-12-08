"""KeepAwake: caffeinate tied to the backend pid. A fake spawn stands in; no real process is started."""
import subprocess
from datetime import time

from backend.ops.keepawake import KeepAwake


class FakeProc:
    def __init__(self, args, hang: bool = False):
        self.args = args
        self.alive = True
        self.terminated = 0
        self.killed = 0
        self.waits: list[float] = []
        self.hang = hang

    def poll(self):
        return None if self.alive else 0

    def terminate(self):
        self.terminated += 1
        if not self.hang:
            self.alive = False

    def kill(self):
        self.killed += 1
        self.alive = False

    def wait(self, timeout=None):
        self.waits.append(timeout)
        if self.alive:
            raise subprocess.TimeoutExpired("caffeinate", timeout)
        return 0


class Spawner:
    def __init__(self, hang: bool = False, fail: Exception | None = None):
        self.procs: list[FakeProc] = []
        self.hang = hang
        self.fail = fail

    def __call__(self, args):
        if self.fail is not None:
            raise self.fail
        p = FakeProc(args, self.hang)
        self.procs.append(p)
        return p


def test_window_constants():
    assert KeepAwake.WINDOW == (time(8, 25), time(16, 0))
    assert KeepAwake.LATEST == time(16, 30)


def test_keepawake_starts_caffeinate_with_backend_pid_and_stops():
    spawn = Spawner()
    awake = KeepAwake(spawn=spawn, pid=lambda: 4242)
    awake.set(True)
    awake.set(True)  # already running: no second process
    assert [p.args for p in spawn.procs] == [["/usr/bin/caffeinate", "-i", "-w", "4242"]]
    awake.set(False)
    assert spawn.procs[0].terminated == 1 and spawn.procs[0].waits == [5]
    awake.set(False)  # nothing running: nothing to do
    assert spawn.procs[0].terminated == 1
    awake.set(True)
    assert len(spawn.procs) == 2
    spawn.procs[1].alive = False  # crashed
    awake.set(True)
    assert len(spawn.procs) == 3
    awake.close()
    assert spawn.procs[2].terminated == 1


def test_stuck_process_is_killed_and_spawn_failure_is_logged(caplog):
    spawn = Spawner(hang=True)
    awake = KeepAwake(spawn=spawn, pid=lambda: 1)
    awake.set(True)
    awake.close()
    assert spawn.procs[0].killed == 1
    bad = KeepAwake(spawn=Spawner(fail=FileNotFoundError("/usr/bin/caffeinate secret")), pid=lambda: 1)
    bad.set(True)  # logged, not raised
    assert "FileNotFoundError" in caplog.text and "secret" not in caplog.text
