"""Exercise the shared adapter SPI against in-memory and loopback devices."""

from __future__ import annotations

from contextlib import ExitStack

import pytest
from tests.test_generic_adapters import Moonraker, ScpiPSU, SmartRelay, running

from adapter_spi import (
    ABORT_LATENCY_SLA_MS,
    ActionDriver,
    ActionRequest,
    AdapterConfig,
    SupervisorChannel,
)
from core_types import ApiDialect, HardwareFaultError, MachineLifecycle, UnsupportedCapabilityError
from daemon import AdapterRegistry


@pytest.mark.parametrize("adapter_id", ["in_memory", "scpi_generic", "http_json", "moonraker_http"])
def test_adapter_spi_lifecycle(adapter_id: str, monkeypatch: pytest.MonkeyPatch) -> None:
    with ExitStack() as stack:
        endpoint = None
        options = {}
        request = ActionRequest("instrument.set_voltage", {"voltage_v": 12}, 1, protocol={
            "command": "SOUR:VOLT {voltage_v}", "property": "voltage_v",
        })
        if adapter_id == "scpi_generic":
            host = ScpiPSU()
            stack.enter_context(running(host))
            endpoint = host.endpoint
        elif adapter_id == "http_json":
            relay = SmartRelay("compliance-token")
            stack.enter_context(running(relay))
            monkeypatch.setenv("TEST_RELAY_TOKEN", relay.token)
            endpoint = relay.endpoint + "/api"
            options = {
                "detect_method": "POST", "detect_path": "/identify",
                "firmware_key": "metadata.firmware", "status_path": "/telemetry",
                "auth_header": "X-Device-Token", "auth_env_var": "TEST_RELAY_TOKEN",
                "settled_path": "/settled", "settled_key": "operation.phase",
                "settled_value": "DONE", "reset_path": "/reset", "reset_method": "PUT",
            }
            request = ActionRequest("relay.set_level", {"level": 12}, 1, protocol={
                "path": "/relay/main", "body": {"level": "{level}"},
            })
        elif adapter_id == "moonraker_http":
            printer = Moonraker()
            stack.enter_context(running(printer))
            endpoint = printer.endpoint
            request = ActionRequest(
                "printer.message", {}, 1, protocol={"gcode": "RESPOND MSG=ready"},
            )

        pair = AdapterRegistry().create(adapter_id, AdapterConfig("compliance", endpoint, options))
        if pair.close is not None:
            stack.callback(pair.close)
        supervisor, driver = pair.supervisor, pair.driver
        assert isinstance(supervisor, SupervisorChannel)
        assert isinstance(driver, ActionDriver)
        assert not supervisor.poll_state().detected

        identity = supervisor.detect()
        assert identity.target == "compliance"
        assert identity.api_mode != ApiDialect.UNKNOWN
        assert identity.capabilities == driver.capabilities()
        assert "abort_oob" in identity.capabilities
        assert supervisor.preflight().passed
        assert driver.execute(request).accepted
        assert supervisor.await_settled(1).lifecycle == MachineLifecycle.IDLE

        abort = supervisor.abort_now()
        assert abort.sent and abort.latency_ms < ABORT_LATENCY_SLA_MS
        state = supervisor.poll_state()
        assert state.estop_latched and state.lifecycle == MachineLifecycle.HALTED
        with pytest.raises(HardwareFaultError):
            supervisor.await_settled(1)
        assert not supervisor.reset_estop().estop_latched
        assert supervisor.preflight().passed

        if adapter_id != "in_memory":
            with pytest.raises(UnsupportedCapabilityError):
                driver.execute(ActionRequest("test.unsupported", {}, 1))
