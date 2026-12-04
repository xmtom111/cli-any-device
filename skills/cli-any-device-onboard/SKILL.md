---
name: cli-any-device-onboard
description: Create a CLI-Any-Device bundle from a device manual, schematic, or host API.
---

# Onboard a device

1. Read the interface documentation. Identify commands, units, operating limits, completion signals, and emergency-stop behavior.
2. Run `cli-device bundle draft` with `--manual` or `--host-api`, or write `device.yaml` and `catalog.yaml` directly. Set the target endpoint and `adapter_options` in `device.yaml` and map each service under `protocol` in `catalog.yaml`. Choose `scpi_generic`, `http_json`, `moonraker_http`, or a custom `SupervisorChannel` / `ActionDriver` SPI adapter.
3. Declare capabilities, risk classes (`R0_READ` through `R4_EXPERT`), argument bounds, `safety_limits`, preconditions, postconditions, and `fail_safe` for `SafetyKernel` to enforce. Set `requires_confirm: true` for dangerous or irreversible actions and use `confirm_if` for state-dependent approval.
4. Run `cli-device bundle validate <bundle>`, then `cli-device bundle build <bundle>` to generate `SKILL.md`, `HOOKUP.md`, and `cli_schema.json`. Verify them with `cli-device bundle build <bundle> --check`. For a custom adapter, add a compliance test and run `pytest tests/adapter_compliance`.
