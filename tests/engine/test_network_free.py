"""Global constraint: the practice exchange imports nothing from the network."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NETWORK = {"urllib", "urllib.request", "urllib.parse", "urllib.error", "http", "http.client",
           "socket", "ssl"}

PROBE = """
import json, sys
before = set(sys.modules)
import {module}
print(json.dumps(sorted(set(sys.modules) - before)))
"""


def _added(module: str) -> set[str]:
    out = subprocess.run([sys.executable, "-c", PROBE.format(module=module)], cwd=ROOT,
                         capture_output=True, text=True, check=True)
    return set(json.loads(out.stdout))


def test_exchange_import_loads_no_network_module():
    added = _added("backend.exchange")
    assert "backend.exchange" in added and "engine.core" in added  # the probe really imported
    assert not added & NETWORK, sorted(added & NETWORK)
    assert "engine.nsecore" not in added


def test_calendar_import_loads_no_network_module():
    added = _added("engine.calendar")
    assert not added & NETWORK, sorted(added & NETWORK)
    assert "engine.nsecore" not in added


def test_nsecore_still_reexports_the_core():
    from engine import core, nsecore
    for name in ("IST", "OPEN", "CLOSE", "PRE_OPEN", "HOLIDAYS_2026", "Bar", "round_up_tick",
                 "round_down_tick", "round_half_tick"):
        assert getattr(nsecore, name) is getattr(core, name)
    # and the probe would notice a network import: nsecore does load one
    assert _added("engine.nsecore") & NETWORK
