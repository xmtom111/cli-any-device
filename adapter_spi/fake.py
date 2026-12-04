"""Property-driven in-memory implementation of both adapter channels."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from adapter_spi.protocols import (
    AbortResult,
    ActionRequest,
    ActionTelemetry,
    AdapterConfig,
    AdapterPair,
    PreflightReport,
)
from core_types import (
    AdapterTimeoutError,
    AdapterTransportError,
    ApiDialect,
    CanonicalMachineState,
    HardwareFaultError,
    Identity,
    MachineLifecycle,
    UnsupportedCapabilityError,
)

CustomHandler = Callable[[ActionRequest, dict[str, Any]], dict[str, Any]]


class InMemoryFakeAdapter:
    """Simulate actions using protocol metadata, arguments, or injected handlers."""

    def __init__(
        self,
        *,
        target: str = "in_memory",
        endpoint: str = "memory://device-fake",
        capabilities: frozenset[str] = frozenset({"abort_oob"}),
        is_real_hardware: bool = False,
        api_mode: ApiDialect = ApiDialect.IN_MEMORY_FAKE,
        firmware: str = "InMemoryFake 1.0",
        detect_fails: bool = False,
        action_delay_s: float = 0.0,
        settle_delay_s: float = 0.0,
        initial_properties: dict[str, Any] | None = None,
        abort_properties: dict[str, Any] | None = None,
        reset_properties: dict[str, Any] | None = None,
        fail_safe_properties: dict[str, dict[str, Any]] | None = None,
        fail_postcondition_on_service: str | None = None,
        deadlock_event: threading.Event | None = None,
        action_started_event: threading.Event | None = None,
        hookup_verified: bool = True,
        custom_handlers: dict[str, CustomHandler] | None = None,
    ) -> None:
        self.target = target
        self.endpoint = endpoint
        self._capabilities = capabilities
        self._is_real_hardware = is_real_hardware
        self._api_mode = api_mode
        self._firmware = firmware
        self.detect_fails = detect_fails
        self.action_delay_s = action_delay_s
        self.settle_delay_s = settle_delay_s
        self.fail_postcondition_on_service = fail_postcondition_on_service
        self.deadlock_event = deadlock_event
        self.action_started_event = action_started_event
        self._hookup_verified = hookup_verified
        self._custom_handlers = dict(custom_handlers or {})
        self._abort_properties = dict(abort_properties or {})
        self._reset_properties = dict(reset_properties or {})
        self._fail_safe_properties = dict(fail_safe_properties or {})

        self._action_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._stop: object | None = None
        self._cleared_stop: object | None = None
        self._settled_event = threading.Event()
        self._settled_event.set()

        self.executed_requests: list[ActionRequest] = []
        self.fail_safe_calls: list[tuple[str, str]] = []
        self.abort_count = 0
        self._state = CanonicalMachineState(
            capabilities=capabilities,
            state_seq=0,
            properties=dict(initial_properties or {}),
        )

    def capabilities(self) -> frozenset[str]:
        return self._capabilities

    def _update_state(self, **changes: Any) -> CanonicalMachineState:
        self._state = replace(self._state, state_seq=(self._state.state_seq or 0) + 1, **changes)
        return self._state

    def detect(self) -> Identity:
        if self.detect_fails:
            raise AdapterTransportError(
                f"Cannot reach {self.endpoint} (simulated disconnect).",
                step="sys.detect",
                hookup_ref="HOOKUP.md#sec-troubleshooting",
            )
        identity = Identity(
            target=self.target,
            endpoint=self.endpoint,
            api_mode=self._api_mode,
            firmware=self._firmware,
            board="InMemoryFakeBoard",
            capabilities=self._capabilities,
            is_real_hardware=self._is_real_hardware,
            hookup_verified=self._hookup_verified,
            details={"completion_barrier": "settled+idle"},
        )
        with self._state_lock:
            self._update_state(detected=True, identity=identity, lifecycle=MachineLifecycle.IDLE)
        self.poll_state()
        return identity

    def poll_state(self) -> CanonicalMachineState:
        with self._state_lock:
            state = self._state
            if self._halted and (
                not state.estop_latched or state.lifecycle != MachineLifecycle.HALTED
            ):
                state = self._update_state(
                    lifecycle=MachineLifecycle.HALTED,
                    estop_latched=True,
                    properties=state.properties | self._abort_properties,
                    verified_flags=frozenset(),
                    homed=frozenset(),
                )
            return state

    def preflight(self) -> PreflightReport:
        state = self.poll_state()
        checks = {
            "detected": state.detected,
            "not_estop_latched": not state.estop_latched,
            "lifecycle_ready": state.lifecycle in (MachineLifecycle.IDLE, MachineLifecycle.UNKNOWN),
            "physical_estop_required": True,
        }
        blocking = []
        if not state.detected:
            blocking.append("Device not detected yet. Run sys.detect first.")
        if state.estop_latched:
            blocking.append("Emergency stop is latched. Inspect the device before resetting.")
        return PreflightReport(
            passed=not blocking and checks["lifecycle_ready"],
            checks=checks,
            blocking_reasons=tuple(blocking),
            warnings=("Verify the physical emergency stop.",) if self._is_real_hardware else (),
            details={
                "target": self.target,
                "api_mode": self._api_mode.value,
                "capabilities": sorted(self._capabilities),
            },
        )

    @property
    def _halted(self) -> bool:
        return self._stop is not self._cleared_stop

    def _check_running(self, step: str) -> None:
        if self._halted:
            raise HardwareFaultError("Device halted by out-of-band emergency stop.", step=step)

    def await_settled(self, timeout_s: float) -> CanonicalMachineState:
        deadline = time.monotonic() + timeout_s
        settled = self._settled_event
        while not settled.is_set():
            self._check_running("await_settled")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AdapterTimeoutError(f"Device did not settle within {timeout_s:.2f}s.")
            settled.wait(min(0.01, remaining))
        self._check_running("await_settled")
        state = self.poll_state()
        if state.lifecycle in (MachineLifecycle.HALTED, MachineLifecycle.FAULT):
            raise HardwareFaultError(f"Device entered {state.lifecycle.value} while settling.")
        return state

    def abort_now(self) -> AbortResult:
        start = time.perf_counter()
        self._stop = object()
        self.abort_count += 1
        self._settled_event.set()
        if self.deadlock_event is not None:
            self.deadlock_event.set()
        return AbortResult(
            sent=True,
            latency_ms=(time.perf_counter() - start) * 1000,
            channel="in_memory_oob_abort",
            note="In-memory emergency stop latched.",
        )

    def reset_estop(self) -> CanonicalMachineState:
        with self._action_lock, self._state_lock:
            stop = self._stop
            properties = self._state.properties
            if stop is not self._cleared_stop:
                properties = properties | self._abort_properties
            self._cleared_stop = stop
            return self._update_state(
                lifecycle=(
                    MachineLifecycle.IDLE if self._state.detected else MachineLifecycle.UNKNOWN
                ),
                estop_latched=False,
                properties=properties | self._reset_properties,
                verified_flags=frozenset(),
                homed=frozenset(),
            )

    def execute(self, request: ActionRequest) -> ActionTelemetry:
        with self._action_lock:
            self._check_running(request.service)
            settled = threading.Event()
            self._settled_event = settled
            try:
                self._check_running(request.service)
                self.executed_requests.append(request)
                if self.action_started_event is not None:
                    self.action_started_event.set()
                if self.deadlock_event is not None and not self.deadlock_event.wait(
                    request.timeout_s
                ):
                    raise AdapterTimeoutError("Simulated action timed out.", step=request.service)
                settled.wait(self.action_delay_s)
                self._check_running(request.service)
                with self._state_lock:
                    properties = dict(self._state.properties)
                raw = self._apply_action(request, properties)
                with self._state_lock:
                    self._check_running(request.service)
                    self._update_state(lifecycle=MachineLifecycle.IDLE, properties=properties)
                if self.settle_delay_s > 0:
                    timer = threading.Timer(self.settle_delay_s, settled.set)
                    timer.daemon = True
                    timer.start()
                else:
                    settled.set()
            except Exception:
                settled.set()
                raise
            return ActionTelemetry(service=request.service, accepted=True, raw=raw)

    def _apply_action(self, request: ActionRequest, properties: dict[str, Any]) -> dict[str, Any]:
        if request.service == self.fail_postcondition_on_service:
            return {"simulated_postcondition_mismatch": True}
        handler = self._custom_handlers.get(request.service)
        if handler is not None:
            return handler(request, properties)

        protocol = request.protocol
        name = protocol.get("property")
        if "query" in protocol:
            current = properties.get(name) if isinstance(name, str) else None
            value = protocol.get("simulated_value", current)
            if isinstance(name, str):
                properties[name] = value
            return {"value": value}
        if isinstance(name, str):
            properties[name] = protocol.get("value", request.args.get(name))
        else:
            properties.update(request.args)
        properties["last_service"] = request.service
        return {"applied_args": dict(request.args), "properties": dict(properties)}

    def apply_fail_safe(self, policy: str, reason: str) -> str:
        self.fail_safe_calls.append((policy, reason))
        if policy == "none":
            return policy
        if policy == "adapter_abort":
            self.abort_now()
        elif policy in self._fail_safe_properties:
            with self._state_lock:
                self._update_state(
                    properties=self._state.properties | self._fail_safe_properties[policy]
                )
        else:
            raise UnsupportedCapabilityError(f"In-memory fail-safe '{policy}' is not configured.")
        return f"{policy} applied ({reason})"


def create_in_memory_adapter(config: AdapterConfig) -> AdapterPair:
    """Create an in-memory adapter with the target's properties and capabilities."""
    adapter = InMemoryFakeAdapter(
        target=config.target,
        endpoint=config.endpoint or f"memory://{config.target}",
        capabilities=frozenset(config.options.get("capabilities", ("abort_oob",))),
        is_real_hardware=bool(config.options.get("is_real_hardware", False)),
        detect_fails=bool(config.options.get("detect_fails", False)),
        initial_properties=config.options.get("initial_properties"),
        abort_properties=config.options.get("abort_properties"),
        reset_properties=config.options.get("reset_properties"),
        fail_safe_properties=config.options.get("fail_safe_properties"),
    )
    return AdapterPair(target=config.target, supervisor=adapter, driver=adapter)
