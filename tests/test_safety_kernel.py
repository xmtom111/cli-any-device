"""Unit tests for the device-agnostic safety kernel (R0-R4, default deny, completion, fail-safe)."""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from adapter_spi import (
    ABORT_LATENCY_SLA_MS,
    AdapterConfig,
    AdapterPair,
    InMemoryFakeAdapter,
)
from compiler.ingestor import draft_bundle
from compiler.loader import load_bundle
from core_types import (
    ApiDialect,
    CanonicalMachineState,
    ConfirmMode,
    ErrorCode,
    ExecutionMode,
    ExitCode,
    MachineLifecycle,
    RiskClass,
)
from daemon.registry import AdapterRegistry
from daemon.service import DeviceDaemon
from safety_kernel.domains import DomainExtension, PreconditionContext, register_domains
from safety_kernel.engine import SafetyKernel
from safety_kernel.predicates import evaluate_confirm_if

REPO_ROOT = Path(__file__).resolve().parent.parent
SCPI_BUNDLE_DIR = REPO_ROOT / "bundles" / "scpi_psu"
RADIO_FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "open_radio"


def _supply_kernel(
    *, target: str = "in_memory", **options: Any,
) -> tuple[SafetyKernel, InMemoryFakeAdapter]:
    bundle = load_bundle(SCPI_BUNDLE_DIR)
    profile = bundle.device.targets[target]
    fake = InMemoryFakeAdapter(
        target=target,
        capabilities=profile.capabilities,
        is_real_hardware=profile.is_real_hardware,
        **(bundle.device.targets["in_memory"].adapter_options | options),
    )
    return SafetyKernel(
        bundle=bundle, target_name=target, supervisor=fake, driver=fake,
    ), fake


def test_supply_workflow_across_risks() -> None:
    kernel, fake = _supply_kernel()
    denied = kernel.invoke("instrument.set_voltage", args={"voltage_v": 12})
    assert denied.exit_code == ExitCode.SAFETY_DENIED
    assert denied.error and denied.error.code == ErrorCode.E_NOT_DETECTED
    assert fake.executed_requests == []

    assert kernel.invoke("sys.detect").ok
    assert kernel.invoke("sys.preflight").ok
    probe = kernel.invoke("instrument.read_probe", args={"channel": 2})
    assert probe.ok and probe.data["telemetry"]["value"] == 23.5
    configured = kernel.invoke("instrument.set_voltage", args={"voltage_v": 12})
    assert configured.ok and configured.state["properties"]["voltage_v"] == 12.0

    preview = kernel.invoke("instrument.enable_output", dry_run=True)
    assert preview.ok and preview.mode == ExecutionMode.DRY_RUN
    assert preview.data["plan"]["requires_confirm_when_live"]
    assert preview.state == configured.state
    assert len(fake.executed_requests) == 2
    assert kernel.invoke("instrument.enable_output").exit_code == ExitCode.CONFIRM_REQUIRED
    enabled = kernel.invoke("instrument.enable_output", confirm=True)
    assert enabled.ok and enabled.state["properties"]["output_enabled"] is True
    disabled = kernel.invoke("instrument.disable_output")
    assert disabled.ok and disabled.state["properties"]["output_enabled"] is False

    raw = {"command": "*IDN?"}
    assert kernel.invoke("expert.send_raw_scpi", args=raw).exit_code == ExitCode.CONFIRM_REQUIRED
    assert kernel.invoke("expert.send_raw_scpi", args=raw, confirm=True).ok


@pytest.mark.parametrize(("service", "args", "error"), [
    ("instrument.read_probe", {"channel": 0}, ErrorCode.E_OUT_OF_BOUNDS),
    ("instrument.read_probe", {"channel": 5}, ErrorCode.E_OUT_OF_BOUNDS),
    ("instrument.read_probe", {"channel": 2.5}, ErrorCode.E_INVALID_ARGS),
    ("instrument.set_voltage", {"voltage_v": -1}, ErrorCode.E_OUT_OF_BOUNDS),
    ("instrument.set_voltage", {"voltage_v": 31}, ErrorCode.E_OUT_OF_BOUNDS),
    ("instrument.set_voltage", {"voltage_v": "nan"}, ErrorCode.E_INVALID_ARGS),
])
def test_bad_arguments_never_reach_the_driver(
    service: str, args: dict[str, Any], error: ErrorCode,
) -> None:
    kernel, fake = _supply_kernel()
    assert kernel.invoke("sys.detect").ok
    for dry_run in (False, True):
        result = kernel.invoke(service, args=args, dry_run=dry_run)
        assert not result.ok
        assert result.error and result.error.code == error
    assert fake.executed_requests == []


def test_device_limits_apply_without_catalog_argument_bounds() -> None:
    bundle = load_bundle(SCPI_BUNDLE_DIR)
    service = bundle.catalog.services["instrument.set_voltage"]
    arg = replace(service.args[0], min_value=None, max_value=None)
    bundle.catalog.services[service.name] = replace(service, args=(arg,))
    fake = InMemoryFakeAdapter(capabilities=bundle.device.targets["in_memory"].capabilities)
    kernel = SafetyKernel(bundle=bundle, target_name="in_memory", supervisor=fake, driver=fake)
    assert kernel.invoke("sys.detect").ok
    rejected = kernel.invoke(service.name, args={"voltage_v": 30.1})
    assert rejected.exit_code == ExitCode.SAFETY_DENIED
    assert rejected.error and rejected.error.code == ErrorCode.E_OUT_OF_BOUNDS
    assert fake.executed_requests == []
    assert kernel.invoke(service.name, args={"voltage_v": 30}).ok


def test_missing_capability_denies_expert_service_before_dispatch() -> None:
    kernel, fake = _supply_kernel(target="scpi_sim")
    assert kernel.invoke("sys.detect").ok
    result = kernel.invoke("expert.send_raw_scpi", args={"command": "*IDN?"}, confirm=True)
    assert result.exit_code == ExitCode.INVALID_USAGE
    assert result.error and result.error.code == ErrorCode.E_UNSUPPORTED_CAPABILITY
    assert fake.executed_requests == []


def test_postcondition_failure_triggers_fail_safe() -> None:
    kernel, fake = _supply_kernel(fail_postcondition_on_service="instrument.enable_output")
    assert kernel.invoke("sys.detect").ok
    result = kernel.invoke("instrument.enable_output", confirm=True)
    assert result.exit_code == ExitCode.EXECUTION_ERROR
    assert result.error and result.error.code == ErrorCode.E_POSTCONDITION_FAILED
    assert result.error.fail_safe_applied.startswith("disable_output applied")
    assert fake.fail_safe_calls[0][0] == "disable_output"
    assert fake.poll_state().properties["output_enabled"] is False


def test_out_of_band_abort_latches_estop_and_requires_confirmed_reset() -> None:
    started = threading.Event()
    kernel, fake = _supply_kernel(
        deadlock_event=threading.Event(), action_started_event=started,
        initial_properties={"output_enabled": True},
    )
    assert kernel.invoke("sys.detect").ok
    results = []

    def set_voltage() -> None:
        results.append(kernel.invoke("instrument.set_voltage", args={"voltage_v": 12}))

    worker = threading.Thread(
        target=set_voltage,
        daemon=True,
    )
    worker.start()
    assert started.wait(timeout=1)

    start = time.perf_counter()
    aborted = kernel.invoke("sys.abort")
    assert (time.perf_counter() - start) * 1000 < ABORT_LATENCY_SLA_MS
    assert aborted.ok and aborted.state["properties"]["output_enabled"] is False
    worker.join(timeout=1)
    assert not worker.is_alive()
    assert results[0].error and results[0].error.code == ErrorCode.E_HARDWARE_FAULT

    blocked = kernel.invoke("instrument.set_voltage", args={"voltage_v": 12})
    assert blocked.exit_code == ExitCode.ESTOP_LATCHED
    assert blocked.error and blocked.error.code == ErrorCode.E_ESTOP_LATCHED
    assert kernel.invoke("sys.reset_estop").exit_code == ExitCode.CONFIRM_REQUIRED
    reset = kernel.invoke("sys.reset_estop", confirm=True)
    assert reset.ok and not reset.state["estop_latched"]
    assert fake.poll_state().properties["output_enabled"] is False
    assert kernel.invoke("instrument.set_voltage", args={"voltage_v": 12}).ok


@pytest.fixture
def radio_bundle_dir(tmp_path: Path) -> Path:
    bundle_dir = tmp_path / "open_radio"
    draft_bundle(
        device_id="open_radio",
        display_name="OpenRadio-100",
        device_kind="radio",
        interface_type="usb_serial",
        endpoint="serial:///dev/ttyUSB0",
        manual_paths=[RADIO_FIXTURE_DIR / "manual.md"],
        host_api_paths=[RADIO_FIXTURE_DIR / "radio_host.py"],
        output_dir=bundle_dir,
    )
    return bundle_dir


def test_safety_kernel_enforces_rules_on_drafted_open_radio(radio_bundle_dir: Path) -> None:
    bundle = load_bundle(radio_bundle_dir)
    target = "hardware_real"
    profile = bundle.device.targets[target]
    assert bundle.device.review_status == "draft"
    assert profile.require_confirm_for_risks == {RiskClass.R3_PHYSICAL_INIT, RiskClass.R4_EXPERT}
    calibrate = bundle.catalog.services["radio.calibrate_frontend"]
    bundle.catalog.services[calibrate.name] = replace(calibrate, requires_confirm=False)
    fake = InMemoryFakeAdapter(
        target=target,
        endpoint="memory://open_radio",
        api_mode=ApiDialect.SERIAL_TEXT,
        is_real_hardware=True,
        capabilities=profile.capabilities,
    )
    kernel = SafetyKernel(
        bundle=bundle, target_name=target, supervisor=fake, driver=fake,
        confirm_mode=ConfirmMode.TTY,
    )

    assert kernel.invoke("sys.detect").ok is True
    assert kernel.invoke("radio.tune", args={"frequency_mhz": 98.5}).ok is True
    assert fake.poll_state().properties["frequency_mhz"] == 98.5

    for service, args in ((calibrate.name, {}), ("expert.send_raw_at", {"command": "AT+INFO"})):
        preview = kernel.invoke(service, args=args, dry_run=True)
        assert preview.ok and preview.data["plan"]["requires_confirm_when_live"]
        denied = kernel.invoke(service, args=args, confirm=True)
        assert denied.exit_code == ExitCode.CONFIRM_REQUIRED
        assert denied.error is not None and denied.error.code == ErrorCode.E_CONFIRM_REQUIRED
    assert [request.service for request in fake.executed_requests] == ["radio.tune"]


@pytest.mark.parametrize(
    ("temperature", "allowed"),
    [
        (-10.5, True),
        ("10.25", True),
        (25, True),
        (-10.6, False),
        (25.1, False),
        (None, False),
        ("unavailable", False),
        (True, False),
        (float("nan"), False),
    ],
)
def test_generic_properties_and_confirmation(
    radio_bundle_dir: Path, temperature: object, allowed: bool
) -> None:
    bundle = load_bundle(radio_bundle_dir)
    tune = bundle.catalog.services["radio.tune"]
    service = replace(
        tune,
        preconditions=(*tune.preconditions, "prop_range:temperature_c=-10.5..25"),
        confirm_if=("prop.frequency_mhz != null",),
    )
    bundle.catalog.services[service.name] = service
    fake = InMemoryFakeAdapter(
        capabilities=bundle.device.targets["in_memory"].capabilities,
        initial_properties={"temperature_c": temperature} if temperature is not None else {},
    )
    kernel = SafetyKernel(
        bundle=bundle,
        target_name="in_memory",
        supervisor=fake,
        driver=fake,
        domains=DomainExtension(),
    )
    assert kernel.invoke("sys.detect").ok

    args = {"frequency_mhz": 98.5}
    first_plan = kernel.invoke(service.name, args=args, dry_run=True)
    if not allowed:
        assert first_plan.exit_code == ExitCode.SAFETY_DENIED
        assert first_plan.error is not None
        assert first_plan.error.code == ErrorCode.E_PRECONDITION_FAILED
        assert first_plan.error.step == "precondition:prop_range:temperature_c=-10.5..25"
        assert fake.executed_requests == []
        return

    assert first_plan.ok and not first_plan.data["plan"]["requires_confirm_when_live"]
    assert first_plan.data["plan"]["target_coords"] is None
    assert kernel.invoke(service.name, args=args).ok
    next_plan = kernel.invoke(service.name, args=args, dry_run=True)
    assert next_plan.ok and next_plan.data["plan"]["requires_confirm_when_live"]
    assert kernel.invoke(service.name, args=args).exit_code == ExitCode.CONFIRM_REQUIRED
    assert len(fake.executed_requests) == 1
    assert kernel.invoke(service.name, args=args, confirm=True).ok


@pytest.mark.parametrize(
    ("rule", "matches"),
    [
        ("state.safe_z_mm != null", False),
        ("state.lifecycle == IDLE", True),
        ("state.detected == true", True),
        ("state.detected == 1", False),
        ("prop.mode == \"remote standby\"", True),
        ("prop.voltage == 3.3", True),
        ("prop.output != null", True),
        ("prop.missing != null", False),
        ("prop.missing == null", True),
    ],
)
def test_confirmation_expression_literals(rule: str, matches: bool) -> None:
    state = CanonicalMachineState(
        detected=True,
        lifecycle=MachineLifecycle.IDLE,
        properties={"mode": "remote standby", "voltage": 3.3, "output": False},
    )
    assert evaluate_confirm_if(rule, state) is matches


def test_declarative_protocol_and_adapter_options_reach_adapter(radio_bundle_dir: Path) -> None:
    device_path = radio_bundle_dir / "device.yaml"
    device_data = yaml.safe_load(device_path.read_text())
    del device_data["review_status"]
    profile = device_data["targets"]["in_memory"]
    profile["is_real_hardware"] = True
    profile["adapter_options"] = {"transport": {"baud": 115200}}
    device_path.write_text(yaml.safe_dump(device_data))

    catalog_path = radio_bundle_dir / "catalog.yaml"
    catalog_data = yaml.safe_load(catalog_path.read_text())
    tune = next(svc for svc in catalog_data["services"] if svc["name"] == "radio.tune")
    protocol = {"command": "FREQ {frequency_mhz}", "reply": {"required": False}}
    tune["protocol"] = protocol
    tune["confirm_if"] = ["prop.frequency_mhz != null", "state.lifecycle == IDLE"]
    catalog_path.write_text(yaml.safe_dump(catalog_data))

    bundle = load_bundle(radio_bundle_dir)
    assert bundle.device.review_status == "draft"
    assert bundle.catalog.services["radio.tune"].confirm_if == tuple(tune["confirm_if"])
    assert bundle.catalog.services["radio.tune"].protocol == protocol
    configs: list[AdapterConfig] = []
    fake = InMemoryFakeAdapter(capabilities=bundle.device.targets["in_memory"].capabilities)

    def factory(cfg: AdapterConfig) -> AdapterPair:
        configs.append(cfg)
        return AdapterPair(target=cfg.target, supervisor=fake, driver=fake)

    registry = AdapterRegistry(load_entry_points=False)
    registry.register("in_memory", factory)
    args = {"frequency_mhz": 98.5}

    daemon = DeviceDaemon(bundle=bundle, registry=registry, confirm_mode=ConfirmMode.TOKEN)
    try:
        assert daemon.dispatch(target="in_memory", service="sys.detect").ok
        pending = daemon.dispatch(target="in_memory", service="radio.tune", args=args)
        assert pending.exit_code == ExitCode.CONFIRM_REQUIRED
        forged = daemon.dispatch(target="in_memory", service="radio.tune", args=args, confirm=True)
        assert forged.exit_code == ExitCode.CONFIRM_REQUIRED
        assert fake.executed_requests == []
        preview = daemon.dispatch(target="in_memory", service="radio.tune", args=args, dry_run=True)
        assert preview.ok and preview.data["plan"]["requires_confirm_when_live"]
        plan_id = preview.data["plan"]["plan_id"]
        assert daemon.approve_plan(plan_id).ok
        confirmed = daemon.dispatch(
            target="in_memory", service="radio.tune", args=args, plan_id=plan_id,
        )
        assert confirmed.ok
        assert fake.executed_requests[0].protocol == protocol
        assert configs[-1].options["transport"] == {"baud": 115200}
        assert configs[-1].options["is_real_hardware"] is True
    finally:
        daemon.close()


def test_custom_domain_dispatch(radio_bundle_dir: Path) -> None:
    bundle = load_bundle(radio_bundle_dir)
    tune = bundle.catalog.services["radio.tune"]
    bundle.catalog.services[tune.name] = replace(
        tune, preconditions=("radio_ready",), postconditions=("radio_tuned",)
    )
    fake = InMemoryFakeAdapter(capabilities=bundle.device.targets["in_memory"].capabilities)
    calls: list[str] = []

    def resolve(args: dict[str, Any], state: CanonicalMachineState) -> dict[str, float]:
        assert state.detected
        return {"frequency": args["frequency_mhz"]}

    def ready(ctx: PreconditionContext) -> None:
        assert ctx.target_coords == {"frequency": 98.5}
        calls.append("precondition")

    def tuned(args: dict[str, Any], state: CanonicalMachineState) -> None:
        assert state.properties["frequency_mhz"] == args["frequency_mhz"]
        calls.append("postcondition")

    domains = register_domains(
        DomainExtension(
            preconditions={"radio_ready": ready},
            postconditions={"radio_tuned": tuned},
            coord_resolver={tune.name: resolve},
        )
    )
    kernel = SafetyKernel(
        bundle=bundle, target_name="in_memory", supervisor=fake, driver=fake, domains=domains
    )
    assert kernel.invoke("sys.detect").ok
    assert kernel.invoke(tune.name, args={"frequency_mhz": 98.5}).ok
    assert fake.executed_requests[0].target_coords == {"frequency": 98.5}
    assert calls == ["precondition", "postcondition"]


def test_unverified_hookup_allows_readonly_preflight_but_blocks_actuation() -> None:
    kernel, fake = _supply_kernel(target="hardware_real", hookup_verified=False)

    assert kernel.invoke("sys.detect").ok is True
    assert kernel.invoke("sys.preflight").ok is True

    denied = kernel.invoke("instrument.enable_output", confirm=True)
    assert denied.ok is False
    assert denied.exit_code == ExitCode.SAFETY_DENIED
    assert denied.error is not None and denied.error.code == ErrorCode.E_NOT_DETECTED
    assert fake.executed_requests == []
