"""Run the complete unittest suite and CI reference checks with external sockets blocked.

Run from the repository root: python tests/run_offline.py
Only numeric loopback and localhost connections are permitted. Browser/container
smokes are separate processes and must be run separately with their dependencies.
"""

import io
import ipaddress
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]


def block_external_network(event, args):
    if event not in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
        return
    address = args[1] if event == "socket.connect" else args[-1] if event == "socket.sendto" else args[0]
    host = address[0] if isinstance(address, tuple) else address
    if host in (None, "localhost"):
        return
    try:
        if ipaddress.ip_address(host).is_loopback:
            return
    except ValueError:
        pass
    raise AssertionError("Offline checks forbid external network access.")


def main():
    sys.addaudithook(block_external_network)
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    if not result.wasSuccessful():
        return 1

    from examples.mock_llm_demo import demo
    from jch.cli import main as cli

    def captured(function, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            code = function(*args)
        if code != 0:
            raise AssertionError("Offline CLI check failed.")
        return out.getvalue()

    captured(demo)
    trace = captured(cli, ["trace", "--seed", "7", "--policy", "voi"])
    assert trace == (ROOT / "docs/TRACE_DEMO.md").read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory() as tmp:
        captured(cli, ["eval", "--suite", str(ROOT / "evals/onboarding_v1.json"), "--out", tmp])
        for name in ("report.json", "report.md"):
            assert (Path(tmp) / name).read_bytes() == (ROOT / "evals/reference" / name).read_bytes(), name
    for flags, reference in (([], "MOCK_SUPPORT_PILOT.json"), (["--plan"], "PILOT_PLAN.json")):
        output = captured(cli, ["support-pilot", *flags])
        assert json.loads(output) == json.loads((ROOT / "docs" / reference).read_text(encoding="utf-8"))
    print("Offline checks passed: unittest suite, HTTP demo, trace, eval reports, support fixtures and plan.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
