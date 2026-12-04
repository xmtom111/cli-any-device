"""End-to-end closed-loop tests: daemon (IPC) + schema-driven CLI for OpenPSU-305 and OpenRadio."""

from __future__ import annotations

import json
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from click.testing import CliRunner

from adapter_spi import AdapterConfig, AdapterPair, InMemoryFakeAdapter
from cli.main import build_cli_app
from compiler.loader import load_bundle
from core_types import ExitCode
from daemon.ipc import DaemonIPCClient, DaemonIPCServer
from daemon.registry import AdapterRegistry
from daemon.service import DeviceDaemon

REPO_ROOT = Path(__file__).resolve().parent.parent
SCPI_BUNDLE_DIR = REPO_ROOT / "bundles" / "scpi_psu"
RADIO_FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "open_radio"


def _run_cli(args: list[str]) -> tuple[int, dict[str, object]]:
    runner = CliRunner()
    app = build_cli_app()
    result = runner.invoke(app, args, catch_exceptions=False)
    payload = json.loads(result.output)
    return result.exit_code, payload


def test_daemon_ipc_and_cli_closed_loop_scpi_psu_workflow(tmp_path: Path) -> None:
    socket_path = tmp_path / "scpi_psu.sock"
    bundle = load_bundle(SCPI_BUNDLE_DIR)
    daemon = DeviceDaemon(bundle=bundle)
    server = DaemonIPCServer(socket_path=socket_path, daemon=daemon)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    base = [
        "--bundle",
        str(SCPI_BUNDLE_DIR),
        "--target",
        "in_memory",
        "--socket",
        str(socket_path),
        "--json",
    ]
    try:
        code, payload = _run_cli([*base, "sys", "detect"])
        assert code == ExitCode.OK
        assert payload["ok"] is True

        code, payload = _run_cli([*base, "sys", "preflight"])
        assert code == ExitCode.OK

        code, configured = _run_cli([*base, "instrument", "set-voltage", "--voltage-v", "12"])
        assert code == ExitCode.OK
        assert configured["state"]["properties"]["voltage_v"] == 12.0

        enable = ["instrument", "enable-output"]
        code, preview = _run_cli([*base, "--dry-run", *enable])
        assert code == ExitCode.OK
        assert preview["mode"] == "dry_run"
        assert preview["data"]["plan"]["requires_confirm_when_live"]
        assert preview["state"] == configured["state"]

        assert _run_cli([*base, *enable])[0] == ExitCode.CONFIRM_REQUIRED
        code, enabled = _run_cli([*base, "--confirm", *enable])
        assert code == ExitCode.OK
        assert enabled["state"]["properties"]["output_enabled"] is True
        code, disabled = _run_cli([*base, "instrument", "disable-output"])
        assert code == ExitCode.OK
        assert disabled["state"]["properties"]["output_enabled"] is False
    finally:
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=1.0)


def test_concurrent_ipc_abort_unblocks_deadlocked_action(tmp_path: Path) -> None:
    socket_path = tmp_path / "abort.sock"
    deadlock = threading.Event()
    action_started = threading.Event()
    fake = InMemoryFakeAdapter(
        target="in_memory",
        deadlock_event=deadlock,
        action_started_event=action_started,
    )

    registry = AdapterRegistry(load_entry_points=False)
    registry.register(
        "in_memory",
        lambda cfg: AdapterPair(target=cfg.target, supervisor=fake, driver=fake),
    )
    bundle = load_bundle(SCPI_BUNDLE_DIR)
    daemon = DeviceDaemon(bundle=bundle, registry=registry)
    server = DaemonIPCServer(socket_path=socket_path, daemon=daemon)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    base = [
        "--bundle",
        str(SCPI_BUNDLE_DIR),
        "--target",
        "in_memory",
        "--socket",
        str(socket_path),
        "--json",
    ]
    action_proc: subprocess.Popen[str] | None = None
    try:
        assert _run_cli([*base, "sys", "detect"])[0] == 0

        # Real two-process CLI invocation avoids Click CliRunner global stdout contention.
        action_proc = subprocess.Popen(
            [
                sys.executable, "-m", "cli.main", *base,
                "instrument", "set-voltage", "--voltage-v", "12",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert action_started.wait(timeout=5.0), "set-voltage process did not enter ActionDriver"

        abort_proc = subprocess.run(
            [sys.executable, "-m", "cli.main", *base, "sys", "abort"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        assert abort_proc.returncode == ExitCode.OK, abort_proc.stdout + abort_proc.stderr
        abort_payload = json.loads(abort_proc.stdout)
        assert abort_payload["ok"] is True
        assert abort_payload["state"]["estop_latched"] is True

        action_out, action_err = action_proc.communicate(timeout=5.0)
        assert action_proc.returncode == ExitCode.EXECUTION_ERROR, action_out + action_err
        action_payload = json.loads(action_out)
        assert action_payload["ok"] is False
    finally:
        if action_proc is not None and action_proc.poll() is None:
            action_proc.kill()
            action_proc.communicate(timeout=5.0)
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2.0)


def test_generic_toolchain_end_to_end_on_open_radio(tmp_path: Path) -> None:
    """Full generic pipeline: bundle draft -> bundle build -> daemon + dynamic CLI on OpenRadio."""
    bundle_dir = tmp_path / "open_radio"
    gen_dir = tmp_path / "generated" / "open_radio"
    socket_path = tmp_path / "radio.sock"

    runner = CliRunner()
    app = build_cli_app()

    # 1. Draft bundle from interface + manual + host API via CLI
    draft_res = runner.invoke(
        app,
        [
            "bundle",
            "draft",
            "--name",
            "open_radio",
            "--display-name",
            "OpenRadio-100",
            "--kind",
            "radio",
            "--interface",
            "usb_serial",
            "--endpoint",
            "serial:///dev/ttyUSB0",
            "--manual",
            str(RADIO_FIXTURE_DIR / "manual.md"),
            "--host-api",
            str(RADIO_FIXTURE_DIR / "radio_host.py"),
            "--output",
            str(bundle_dir),
        ],
        catch_exceptions=False,
    )
    assert draft_res.exit_code == 0

    # 2. Validate, build, and verify generated artifacts via CLI
    validated = runner.invoke(app, ["bundle", "validate", str(bundle_dir)], catch_exceptions=False)
    assert validated.exit_code == ExitCode.OK
    build_res = runner.invoke(
        app,
        ["bundle", "build", str(bundle_dir), "--output-dir", str(gen_dir)],
        catch_exceptions=False,
    )
    assert build_res.exit_code == 0
    check_res = runner.invoke(
        app,
        ["bundle", "build", str(bundle_dir), "--output-dir", str(gen_dir), "--check"],
        catch_exceptions=False,
    )
    assert check_res.exit_code == 0

    # 3. Boot generic daemon with drafted OpenRadio bundle & run dynamic CLI commands
    bundle = load_bundle(bundle_dir)
    registry = AdapterRegistry()

    def _radio_factory(cfg: AdapterConfig) -> AdapterPair:
        fake = InMemoryFakeAdapter(
            target=cfg.target,
            endpoint=cfg.endpoint or "serial:///dev/ttyUSB0",
            capabilities=bundle.device.targets["in_memory"].capabilities,
        )
        return AdapterPair(target=cfg.target, supervisor=fake, driver=fake)

    registry.register("in_memory", _radio_factory)
    daemon = DeviceDaemon(bundle=bundle, registry=registry)
    server = DaemonIPCServer(socket_path=socket_path, daemon=daemon)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    base = [
        "--bundle",
        str(bundle_dir),
        "--target",
        "in_memory",
        "--socket",
        str(socket_path),
        "--json",
    ]
    try:
        assert _run_cli([*base, "sys", "detect"])[0] == ExitCode.OK
        code, payload = _run_cli([*base, "radio", "tune", "--frequency-mhz", "101.5"])
        assert code == ExitCode.OK
        assert payload["ok"] is True

        # Expert raw AT command rejected without --confirm
        code, _ = _run_cli([*base, "expert", "send-raw-at", "--command", "AT+VER"])
        assert code == ExitCode.CONFIRM_REQUIRED
    finally:
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=1.0)


def test_help_surfaces_exact_product_slogan() -> None:
    from daemon.main import main as daemon_main

    runner = CliRunner()
    cli_help = runner.invoke(build_cli_app(), ["--help"], catch_exceptions=False)
    daemon_help = runner.invoke(daemon_main, ["--help"], catch_exceptions=False)
    assert cli_help.exit_code == 0
    assert daemon_help.exit_code == 0
    assert "Let AI drive all your devices" in " ".join(cli_help.output.split())
    assert "Let AI drive all your devices" in " ".join(daemon_help.output.split())
    assert "physical power-cut emergency stop" in " ".join(cli_help.output.split())
    assert "physical power-cut emergency stop" in " ".join(daemon_help.output.split())

    # Missing --bundle gives actionable guidance instead of bare 'No such command'
    missing_bundle = runner.invoke(build_cli_app(), ["sys", "detect"], catch_exceptions=False)
    assert missing_bundle.exit_code == int(ExitCode.INVALID_USAGE)
    assert "--bundle" in missing_bundle.output

    # Bad --bundle on cli-device-d fails cleanly with exit 2 (no traceback)
    bad_daemon = runner.invoke(
        daemon_main, ["--bundle", "nonexistent_bundle"], catch_exceptions=False
    )
    assert bad_daemon.exit_code == int(ExitCode.INVALID_USAGE)
    assert "Error:" in bad_daemon.output
    assert "Traceback" not in bad_daemon.output

    # Active --bundle separates Device Commands from Toolkit Commands
    psu_help = runner.invoke(
        build_cli_app(), ["--bundle", "scpi_psu", "--help"], catch_exceptions=False
    )
    assert psu_help.exit_code == 0
    assert "Device Commands (scpi_psu):" in psu_help.output
    assert "Toolkit Commands:" in psu_help.output


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_cli_device_d_exits_cleanly_and_unlinks_socket_on_signal(
    tmp_path: Path, sig: signal.Signals
) -> None:
    """Real subprocess regression test: SIGTERM/SIGINT must stop cli-device-d within ~1s."""
    socket_path = tmp_path / f"daemon-{sig.name.lower()}.sock"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "daemon.main",
            "--bundle",
            str(SCPI_BUNDLE_DIR),
            "--socket",
            str(socket_path),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        # Wait until the Unix socket is created AND actually serving IPC requests.
        deadline = time.monotonic() + 5.0
        ready = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                out, err = proc.communicate(timeout=2.0)
                raise AssertionError(f"cli-device-d exited early ({proc.returncode}): {out}{err}")
            if socket_path.exists():
                resp = DaemonIPCClient(socket_path, timeout_s=1.0).call(
                    target="in_memory", service="sys.status"
                )
                if resp.get("ok") is True:
                    ready = True
                    break
            time.sleep(0.02)
        assert ready, "cli-device-d did not become ready on socket within 5s"

        t0 = time.monotonic()
        proc.send_signal(sig)
        rc = proc.wait(timeout=1.5)
        elapsed = time.monotonic() - t0

        assert rc == 0, f"Expected clean exit 0 on {sig.name}, got {rc}"
        assert elapsed < 1.0, f"Shutdown on {sig.name} took {elapsed:.3f}s (expected < 1.0s)"
        assert not socket_path.exists(), f"Stale socket not removed: {socket_path}"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2.0)
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()
