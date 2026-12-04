"""Verify the canonical supply bundle via the installed registry and safety kernel."""

from __future__ import annotations

from contextlib import ExitStack
from importlib.metadata import entry_points

import pytest
from tests.test_generic_adapters import SCPI_BUNDLE, ScpiPSU, error_is, running

from adapter_spi import ADAPTER_ENTRY_POINT_GROUP
from compiler import load_bundle
from core_types import ErrorCode, ExitCode
from daemon import AdapterRegistry, DeviceDaemon


@pytest.mark.parametrize("target", ["in_memory", "scpi_sim", "hardware_real"])
def test_canonical_supply_targets(target: str) -> None:
    with ExitStack() as stack:
        host = None
        endpoints = {}
        if target != "in_memory":
            host = ScpiPSU()
            stack.enter_context(running(host))
            endpoints[target] = host.endpoint
        daemon = DeviceDaemon(bundle=load_bundle(SCPI_BUNDLE), endpoint_overrides=endpoints)
        stack.callback(daemon.close)

        detected = daemon.dispatch(target=target, service="sys.detect")
        assert detected.ok
        assert detected.data["identity"]["is_real_hardware"] is (target == "hardware_real")
        assert daemon.dispatch(target=target, service="sys.preflight").ok

        configured = daemon.dispatch(
            target=target, service="instrument.set_voltage", args={"voltage_v": 12},
        )
        assert configured.ok and configured.state["properties"]["voltage_v"] == 12.0
        if host is not None:
            assert host.voltage == 12.0

        preview = daemon.dispatch(target=target, service="instrument.enable_output", dry_run=True)
        assert preview.ok and preview.data["plan"]["requires_confirm_when_live"]
        assert preview.state["properties"]["output_enabled"] is False
        denied = daemon.dispatch(target=target, service="instrument.enable_output")
        error_is(denied, ErrorCode.E_CONFIRM_REQUIRED, ExitCode.CONFIRM_REQUIRED)
        plan_id = preview.data["plan"]["plan_id"]
        assert daemon.approve_plan(plan_id).ok
        enabled = daemon.dispatch(
            target=target, service="instrument.enable_output", plan_id=plan_id,
        )
        assert enabled.ok and enabled.state["properties"]["output_enabled"] is True

        disabled = daemon.dispatch(target=target, service="instrument.disable_output")
        assert disabled.ok and disabled.state["properties"]["output_enabled"] is False
        if host is not None:
            assert host.output is False
            raw = daemon.dispatch(
                target=target, service="expert.send_raw_scpi", args={"command": "*IDN?"},
            )
            error_is(raw, ErrorCode.E_UNSUPPORTED_CAPABILITY, ExitCode.INVALID_USAGE)


def test_editable_install_discovers_builtin_adapters() -> None:
    plugins = entry_points(group=ADAPTER_ENTRY_POINT_GROUP)
    assert {plugin.name for plugin in plugins} == {"scpi_generic", "http_json", "moonraker_http"}
    assert all(callable(plugin.load()) for plugin in plugins)
    assert set(AdapterRegistry().available_adapters()) == {
        "in_memory", "scpi_generic", "http_json", "moonraker_http",
    }
