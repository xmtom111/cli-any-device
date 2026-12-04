"""Verify independent SCPI abort from a second CLI process during a blocked query."""

from __future__ import annotations

import json
import subprocess
import sys
from contextlib import closing

import pytest
from tests.test_generic_adapters import SCPI_BUNDLE, ScpiPSU, running

from adapter_spi import ABORT_LATENCY_SLA_MS
from compiler import load_bundle
from core_types import ErrorCode, ExitCode
from daemon import DaemonTCPServer, DeviceDaemon


def test_second_cli_process_aborts_a_blocked_scpi_query(monkeypatch: pytest.MonkeyPatch) -> None:
    host = ScpiPSU()
    target = "scpi_sim"
    token = "compliance-ipc-token"
    monkeypatch.setenv("CLI_DEVICE_IPC_TOKEN", token)
    with running(host), closing(DeviceDaemon(
        bundle=load_bundle(SCPI_BUNDLE), endpoint_overrides={target: host.endpoint},
    )) as daemon:
        server = DaemonTCPServer(listen="tcp://127.0.0.1:0", daemon=daemon, auth_token=token)
        with running(server):
            cli = [
                sys.executable, "-m", "cli.main", "--json", "--bundle", str(SCPI_BUNDLE),
                "--target", target, "--listen", server.listen_uri,
            ]
            detected = subprocess.run(
                [*cli, "sys", "detect"], capture_output=True, text=True, timeout=5, check=True,
            )
            assert json.loads(detected.stdout)["ok"]
            with subprocess.Popen(
                [*cli, "instrument", "read-probe", "--channel", "4"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            ) as probe:
                try:
                    assert host.probe_blocked.wait(1)
                    aborted = subprocess.run(
                        [*cli, "sys", "abort"], capture_output=True, text=True,
                        timeout=5, check=True,
                    )
                    reply = json.loads(aborted.stdout)
                    assert reply["data"]["abort"]["latency_ms"] < ABORT_LATENCY_SLA_MS
                    assert reply["state"]["estop_latched"]
                    assert host.stopped.wait(1)
                    assert host.commands[-2][0] == "MEAS:TEMP? CH4"
                    assert host.commands[-1][0] == "OUTP OFF"
                    assert host.commands[-1][1] != host.commands[-2][1]
                    assert probe.poll() is None
                finally:
                    host.release_probe.set()
                stdout, stderr = probe.communicate(timeout=5)
                assert probe.returncode == ExitCode.EXECUTION_ERROR, stderr
                assert json.loads(stdout)["error"]["code"] == ErrorCode.E_HARDWARE_FAULT
