<p align="center">
  <img src="docs/assets/hero-banner.png" alt="CLI-Any-Device — Let AI drive all your devices" width="100%" />
</p>

<h1 align="center">CLI-Any-Device</h1>
<p align="center"><strong>Let AI drive all your devices</strong></p>

<p align="center">
  <a href="https://github.com/xmtom111/cli-any-device/actions/workflows/ci.yml"><img src="https://github.com/xmtom111/cli-any-device/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="MIT license" /></a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB" alt="Python 3.11+" />
</p>

CLI-Any-Device is a general framework that lets AI agents operate physical devices through a structured CLI, compact agent skills, and MCP. Use it with bench instruments, electrical equipment, relays, vehicle and EV computers, or any hardware with a connectable interface and a manual, schematic, or host API. Define the commands in a device bundle, connect directly over a cable or documented network interface, and run commands as soon as the target is configured.

<p align="center">
  <img src="docs/assets/demo-terminal.gif" alt="Recorded terminal session with the OpenPSU-305 in-memory target" width="92%" />
</p>

## Disclaimer

CLI-Any-Device sends real commands to physical equipment, including vehicles, EV systems and computers, electrical equipment, and any other hardware you connect. **You are solely responsible for equipment damage, personal injury, property damage, and any other loss arising from your use.** The authors and contributors disclaim liability for those outcomes.

CLI-Any-Device wraps documented or open interfaces that you connect yourself. You are responsible for lawful, authorized use, compliance with safety regulations, checking wiring and limits, and keeping a physical emergency stop or power disconnect within reach. Read the full [DISCLAIMER.md](DISCLAIMER.md).

## How to Use

1. **Install**

   Requires Python 3.11 or later. Choose either tool installer.

   ```bash
   uv tool install 'git+https://github.com/xmtom111/cli-any-device.git'
   pipx install 'git+https://github.com/xmtom111/cli-any-device.git'
   ```

   For development, run these commands from the checkout.

   ```bash
   uv venv .venv
   source .venv/bin/activate
   uv pip install -e '.[dev]'
   ```

2. **Pick or draft a device bundle**

   Start with the SCPI power supply example, or run `cli-device bundle draft` with `--manual` or `--host-api` to draft a bundle from documentation or a Python host API. You can also write the YAML directly with `scpi_generic`, `http_json`, `moonraker_http`, or a custom SPI adapter. See the [example bundle](bundles/scpi_psu/) and [adapter guide](adapters/README.md).

   Review `device.yaml` and `catalog.yaml`, then run `cli-device bundle build <bundle>` to validate the bundle and generate a compact `SKILL.md`, a `HOOKUP.md`, and `cli_schema.json`.

3. **Hook up and connect**

   Follow `HOOKUP.md` to connect the cable or interface. Set the target's `default_endpoint` in `device.yaml`, then run `cli-device use <bundle> --target <target>`. The next device command starts the managed daemon as needed.

   To set the endpoint when starting the daemon manually, run `cli-device-d --bundle <bundle> --endpoint <target>=<endpoint>`. Pass `--socket /tmp/cli-device-d.sock` to `cli-device` to connect to that daemon.

4. **Drive the device through the CLI, an agent skill, or MCP**

   Run this sequence from the checkout with the SCPI bundle's `in_memory` target.

   ```bash
   cli-device use ./bundles/scpi_psu --target in_memory
   cli-device sys detect
   cli-device instrument set-voltage --voltage-v 12.0
   cli-device --dry-run instrument enable-output
   cli-device sys abort
   cli-device down
   ```

   Setting the voltage runs immediately after detection. The dry run prints the plan for enabling output and shows that live execution requires confirmation. The lock-free `sys abort` command disables the supply output.

   To run the same sequence on a compatible SCPI power supply, set the `hardware_real` endpoint to your device's address and select `--target hardware_real` in the `use` command. The rest of the workflow is identical.

### Built-in safety

Ordinary commands run as soon as their checks pass. The safety kernel enforces argument bounds, `safety_limits`, capability checks, and preconditions. Completion barriers wait for the adapter to report that an action has finished. The kernel checks postconditions and applies the configured `fail_safe` on execution faults. `sys abort` bypasses the action lock and latches the software emergency stop.

Explicit human confirmation applies to actions marked dangerous or irreversible by the bundle. Use `--confirm` in an interactive terminal to review and approve an action. In an agent workflow, run `--dry-run`, have a human run `cli-device approve <plan_id>` in an interactive terminal, then repeat the action with `--plan-id <plan_id>`. For repeated actions, a human can use `cli-device lease grant` to grant approval for a target, time limit, and maximum risk, with optional service restrictions.

### Agent integration

- `cli-device skill install <bundle>` installs a compact `SKILL.md` with commands and operating rules, so agents can work without rereading the control code. Run `cli-device skill install --meta` to install the device onboarding skill. Both default to `.claude/skills/` and `.agents/skills/` in the current project.
- `cli-device mcp serve` runs a pure-stdlib stdio MCP server for the selected bundle and target. It exposes catalog services through the daemon, supports dry runs and approved plan IDs, and automatically excludes `R4_EXPERT` services and the `expert` group.

## Architecture

<p align="center">
  <img src="docs/assets/architecture.png" alt="Build-time and runtime architecture" width="100%" />
</p>

## Repository Layout

| Path | Role |
| --- | --- |
| `core_types/`, `adapter_spi/` | Shared contracts and the in-memory adapter |
| `compiler/` | Bundle drafting, validation, and artifact generation |
| `safety_kernel/` | Risk gates, approval checks, completion, and fail-safe policies |
| `daemon/`, `cli/` | IPC, adapter discovery, and user and agent commands |
| `adapters/` | Three built-in protocol plugins |
| `bundles/scpi_psu/`, `docs/generated/scpi_psu/` | OpenPSU-305 example bundle and its generated files |
| `skills/` | Agent onboarding skill |
| `tests/` | Runtime, adapter, and architecture tests and fixtures |
| `docs/assets/` | Banner, architecture diagram, and terminal recording |
| `DISCLAIMER.md` | Physical equipment use and operator responsibility |

## Verification

Run from the checkout with the development environment active.

```bash
pytest -v
mypy
ruff check
cli-device bundle build scpi_psu --check
```
