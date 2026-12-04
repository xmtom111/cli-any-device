"""Unit tests for the generic bundle loader, drafter (ingestor), and compiler."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from compiler.builder import BuildDriftError, build_bundle
from compiler.ingestor import draft_bundle
from compiler.loader import BundleValidationError, load_bundle, validate_bundle

REPO_ROOT = Path(__file__).resolve().parent.parent
SCPI_BUNDLE_DIR = REPO_ROOT / "bundles" / "scpi_psu"
SCPI_GENERATED_DIR = REPO_ROOT / "docs" / "generated" / "scpi_psu"
RADIO_FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "open_radio"


def test_scpi_psu_bundle_loads_and_validates() -> None:
    bundle = load_bundle(SCPI_BUNDLE_DIR)
    validate_bundle(bundle)

    assert bundle.device.device_id == "scpi_psu"
    assert bundle.device.display_name == "OpenPSU-305"
    assert bundle.device.device_kind == "power_supply"
    assert bundle.device.safety_limits["voltage_v"].max_value == 30
    assert bundle.device.safety_limits["channel"].max_value == 4
    profiles = bundle.device.targets
    assert set(profiles) == {"in_memory", "scpi_sim", "hardware_real"}
    assert "expert_raw" in profiles["in_memory"].capabilities
    assert not profiles["scpi_sim"].is_real_hardware
    assert profiles["hardware_real"].is_real_hardware
    assert profiles["scpi_sim"].adapter_options == profiles["hardware_real"].adapter_options
    assert {svc.name for svc in bundle.catalog.default_agent_services()} == {
        "sys.detect", "sys.status", "sys.preflight", "sys.abort", "sys.reset_estop",
        "instrument.read_probe", "instrument.set_voltage", "instrument.enable_output",
        "instrument.disable_output",
    }
    assert {svc.name for svc in bundle.catalog.expert_services()} == {"expert.send_raw_scpi"}


def test_compiler_builds_scpi_psu_artifacts_and_detects_drift(tmp_path: Path) -> None:
    result = build_bundle(SCPI_BUNDLE_DIR, tmp_path)
    assert len(result.written_files) == 3

    skill_path = tmp_path / "SKILL.md"
    skill = skill_path.read_text()
    assert "DO NOT EDIT" in skill
    assert "sys.preflight" in skill
    assert "instrument.enable_output" in skill
    assert "expert.send_raw_scpi" not in skill

    hookup = (tmp_path / "HOOKUP.md").read_text()
    for expected in ("192.168.10.50", "*OPC?", "OUTP OFF", "sec-wiring",
                     "sec-physical-estop", "sec-troubleshooting"):
        assert expected in hookup

    schema = json.loads((tmp_path / "cli_schema.json").read_text())
    assert schema["device_id"] == "scpi_psu"
    services = {service["name"]: service for service in schema["services"]}
    assert services["instrument.enable_output"]["requires_confirm"]
    assert services["expert.send_raw_scpi"]["expert_only"]

    assert build_bundle(SCPI_BUNDLE_DIR, tmp_path, check=True).checked
    skill_path.write_text(skill + "\nhand edited\n")
    with pytest.raises(BuildDriftError):
        build_bundle(SCPI_BUNDLE_DIR, tmp_path, check=True)


def test_checked_in_scpi_psu_generated_docs_match_yaml() -> None:
    assert build_bundle(SCPI_BUNDLE_DIR, SCPI_GENERATED_DIR, check=True).checked


def test_generic_ingestor_drafts_and_compiles_open_radio_from_manual_and_host_api(
    tmp_path: Path,
) -> None:
    """Proves the core product works for ANY open-source machine (non-motion open radio)."""
    bundle_dir = tmp_path / "bundles" / "open_radio"
    gen_dir = tmp_path / "generated" / "open_radio"

    draft_bundle(
        device_id="open_radio",
        display_name="OpenRadio-100 Transceiver",
        device_kind="radio",
        interface_type="usb_serial",
        endpoint="serial:///dev/ttyUSB0",
        manual_paths=[RADIO_FIXTURE_DIR / "manual.md"],
        host_api_paths=[RADIO_FIXTURE_DIR / "radio_host.py"],
        output_dir=bundle_dir,
    )

    bundle = load_bundle(bundle_dir)
    validate_bundle(bundle)
    assert bundle.device.device_id == "open_radio"
    assert bundle.device.device_kind == "radio"
    assert bundle.device.review_status == "draft"
    assert bundle.device.axes == {}  # Non-motion device needs zero fake axes

    svc_names = set(bundle.catalog.services)
    # Universal sys services + AST-extracted host API services
    expected_sys = {"sys.detect", "sys.status", "sys.preflight", "sys.abort", "sys.reset_estop"}
    assert expected_sys <= svc_names
    assert "radio.get_signal" in svc_names
    assert "radio.tune" in svc_names
    assert "radio.set_volume" in svc_names
    assert "radio.enable_tx" in svc_names
    assert "radio.calibrate_frontend" in svc_names
    assert "expert.send_raw_at" in svc_names
    assert bundle.catalog.services["expert.send_raw_at"].expert_only is True

    # Compiles cleanly into SKILL.md, HOOKUP.md, cli_schema.json
    build_bundle(bundle_dir, gen_dir, check=False)
    build_bundle(bundle_dir, gen_dir, check=True)
    skill = (gen_dir / "SKILL.md").read_text(encoding="utf-8")
    hookup = (gen_dir / "HOOKUP.md").read_text(encoding="utf-8")
    assert "OpenRadio-100" in skill
    assert "radio.tune" in skill
    assert "send_raw_at" not in skill  # Expert service omitted from agent SKILL.md
    assert "OpenRadio-100" in hookup


@pytest.mark.parametrize("assignment", [
    "password=sample-secret",
    "password: 'sample secret'",
    "http_password: sample-secret",
    'api_key: "sample-secret"',
    '"bearer_token": sample-secret',
])
def test_loader_rejects_hardcoded_credentials(tmp_path: Path, assignment: str) -> None:
    device_yaml = (SCPI_BUNDLE_DIR / "device.yaml").read_text()
    (tmp_path / "device.yaml").write_text(f"{device_yaml}\n# {assignment}\n")
    (tmp_path / "catalog.yaml").write_bytes((SCPI_BUNDLE_DIR / "catalog.yaml").read_bytes())
    with pytest.raises(BundleValidationError, match="Hardcoded secret"):
        load_bundle(tmp_path)


def test_loader_accepts_environment_credential_reference(tmp_path: Path) -> None:
    device_yaml = (SCPI_BUNDLE_DIR / "device.yaml").read_text()
    (tmp_path / "device.yaml").write_text(device_yaml + '\napi_key: "${DEVICE_API_KEY}"\n')
    (tmp_path / "catalog.yaml").write_bytes((SCPI_BUNDLE_DIR / "catalog.yaml").read_bytes())
    validate_bundle(load_bundle(tmp_path))


def test_loader_reports_missing_nested_fields_as_bundle_validation_error(tmp_path: Path) -> None:
    bad_dir = tmp_path / "missing_hookup_key"
    bad_dir.mkdir()
    (bad_dir / "device.yaml").write_text(
        "device_id: demo\ndisplay_name: Demo\nversion: '1.0'\nhookup:\n  estop_policy: Stop.\n",
        encoding="utf-8",
    )
    (bad_dir / "catalog.yaml").write_text(
        "device_id: demo\nversion: '1.0'\nservices:\n"
        "  - name: sys.detect\n    risk_class: R0_READ\n",
        encoding="utf-8",
    )
    with pytest.raises(BundleValidationError, match="primary_interface"):
        load_bundle(bad_dir)
