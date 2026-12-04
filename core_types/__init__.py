"""Pure domain types for CLI-Any-Device (zero I/O, zero third-party deps)."""

from core_types.bundle import (
    ArgSpec,
    AxisLimit,
    CatalogSpec,
    DeviceBundle,
    DeviceSpec,
    HookupSection,
    HookupSpec,
    NumericLimit,
    ServiceSpec,
    TargetProfile,
)
from core_types.envelope import CommandEnvelope, ExecutionMode
from core_types.errors import (
    AdapterTimeoutError,
    AdapterTransportError,
    CliAnyDeviceError,
    ErrorCode,
    ErrorDetail,
    ExitCode,
    HardwareFaultError,
    UnsupportedCapabilityError,
)
from core_types.risk import ConfirmMode, RiskClass
from core_types.state import (
    ApiDialect,
    CanonicalMachineState,
    Identity,
    MachineLifecycle,
    Position,
)

__all__ = [
    "AdapterTimeoutError",
    "AdapterTransportError",
    "ApiDialect",
    "ArgSpec",
    "AxisLimit",
    "CanonicalMachineState",
    "CatalogSpec",
    "CliAnyDeviceError",
    "CommandEnvelope",
    "ConfirmMode",
    "DeviceBundle",
    "DeviceSpec",
    "ErrorCode",
    "ErrorDetail",
    "ExecutionMode",
    "ExitCode",
    "HardwareFaultError",
    "HookupSection",
    "HookupSpec",
    "Identity",
    "MachineLifecycle",
    "NumericLimit",
    "Position",
    "RiskClass",
    "ServiceSpec",
    "TargetProfile",
    "UnsupportedCapabilityError",
]
