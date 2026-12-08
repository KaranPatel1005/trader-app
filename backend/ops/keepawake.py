"""KeepAwake: `/usr/bin/caffeinate -i -w <backend pid>` while wanted (Decision 10).

`-i` stops idle sleep; `-w` ends caffeinate if the backend dies, so it never outlives it. DailyJobs says
when it is wanted. Failures are logged as a type name only.
"""
import logging
import os
import subprocess
from datetime import time

log = logging.getLogger(__name__)

CAFFEINATE = "/usr/bin/caffeinate"
STOP_WAIT = 5  # seconds for caffeinate to exit after terminate(), then kill()


class KeepAwake:
    WINDOW = (time(8, 25), time(16, 0))
    LATEST = time(16, 30)

    def __init__(self, spawn=lambda args: subprocess.Popen(args), pid=os.getpid) -> None:
        self._spawn = spawn
        self._pid = pid
        self._proc = None

    def _alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def set(self, wanted: bool) -> None:
        if wanted:
            if not self._alive():
                self._proc = None
                try:
                    self._proc = self._spawn([CAFFEINATE, "-i", "-w", str(self._pid())])
                except Exception as e:
                    log.warning("keep-awake: start failed: %s", type(e).__name__)
            return
        if self._proc is None:
            return
        proc, self._proc = self._proc, None
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
            try:
                proc.wait(STOP_WAIT)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(STOP_WAIT)
        except Exception as e:
            log.warning("keep-awake: stop failed: %s", type(e).__name__)

    def close(self) -> None:
        self.set(False)
