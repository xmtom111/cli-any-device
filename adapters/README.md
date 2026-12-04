# Adapters

Choose an adapter for the device's documented interface. Set the target's `adapter_id`, `default_endpoint`, capabilities, and `adapter_options` in `device.yaml`. Map each service under `protocol` in `catalog.yaml`.

| Adapter | Interface | Target options | Service protocol |
| --- | --- | --- | --- |
| `scpi_generic` | TCP or serial SCPI | `detect_cmd`, `settled_cmd`, `poll_queries`, `abort_cmd` | `command` or `query`, with optional `parse`, `property`, and write `value` |
| `http_json` | HTTP JSON API | `status_path`, `status_map`, `settled_key`, `abort_path` | `path`, `method`, `query`, `body`, `response_map` |
| `moonraker_http` | Moonraker HTTP API | `safe_z_mm`, `axis_limits`, `auth_header`, `auth_env_var` | `gcode` for catalog-defined commands |

The `in_memory` adapter lets you exercise a bundle against local state. Configure `initial_properties`, `abort_properties`, `reset_properties`, and `fail_safe_properties` in `adapter_options`. Writes use service arguments or `protocol.property` and `protocol.value`. Set `protocol.simulated_value` for query responses.

See the [OpenPSU-305 example bundle](../bundles/scpi_psu/) for in-memory, loopback SCPI, and hardware target configurations.

For a custom interface, implement `ActionDriver` and `SupervisorChannel`. Register a factory that accepts `AdapterConfig` and returns an `AdapterPair` under the `cli_any_device.adapters` entry point group. Set `adapter_id` to the entry point name. See the [adapter SPI](../adapter_spi/protocols.py).
