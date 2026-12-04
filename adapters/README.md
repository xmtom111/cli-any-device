# Adapters

CLI-Any-Device registers three config-driven plugins under the `cli_any_device.adapters` entry point group. Set the target's `adapter_id`, endpoint, capabilities, and `adapter_options` in `device.yaml`. Define service mappings under `protocol` in `catalog.yaml`.

| Adapter | Interface | Target options | Service protocol |
| --- | --- | --- | --- |
| `scpi_generic` | TCP or serial SCPI | `detect_cmd`, `settled_cmd`, `poll_queries`, `abort_cmd` | `command` or `query`, with optional `parse`, `property`, and write `value` |
| `http_json` | HTTP JSON API | `status_path`, `status_map`, `settled_key`, `abort_path` | `path`, `method`, `query`, `body`, `response_map` |
| `moonraker_http` | Moonraker HTTP API | `safe_z_mm`, `axis_limits`, `auth_header`, `auth_env_var` | `gcode` for catalog-defined commands |

The built-in `in_memory` adapter runs without a device connection. It uses service arguments or explicit `protocol.property` and `protocol.value` entries to update simulated state. Configure `initial_properties`, `abort_properties`, `reset_properties`, and `fail_safe_properties` on the target. A query may supply a `protocol.simulated_value` for the offline response.

See the [OpenPSU-305 example bundle](../bundles/scpi_psu/) for in-memory, loopback SCPI, and hardware target configurations.

For a different interface, implement `ActionDriver` and `SupervisorChannel` from the [adapter SPI](../adapter_spi/protocols.py). Publish a factory that accepts `AdapterConfig` and returns an `AdapterPair` under your plugin's `cli_any_device.adapters` entry point. Use that entry point name as the target's `adapter_id`.
