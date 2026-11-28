"""Unit and integration tests for tracker orchestrator."""

import os
import tempfile
from unittest.mock import MagicMock, patch

import yaml
from typer.testing import CliRunner

from src.draytek_client import FirmwareInfo
from src.tracker import app, load_config, run_tracker

runner = CliRunner()


def test_load_config():
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
        yaml.dump(
            {
                "models": [
                    {"id": "m1", "name": "Model 1", "url": "https://test/m1/", "enabled": True},
                    {"id": "m2", "name": "Model 2", "url": "https://test/m2/", "enabled": False},
                ]
            },
            f,
        )
        temp_path = f.name

    try:
        models = load_config(temp_path)
        assert len(models) == 1
        assert models[0].id == "m1"
    finally:
        os.remove(temp_path)


@patch("src.tracker.TelegramNotifier")
@patch("src.tracker.DrayTekClient")
def test_run_tracker_new_version_flow(mock_client_cls, mock_notifier_cls):
    mock_client = MagicMock()
    mock_notifier = MagicMock()
    mock_client_cls.return_value = mock_client
    mock_notifier_cls.return_value = mock_notifier

    mock_client.get_latest_firmware.return_value = FirmwareInfo(
        model_id="vigor2926",
        model_name="Vigor 2926",
        version="3.9.9.13",
        version_dir_url="https://fw.draytek.com.tw/Vigor2926/Firmware/v3.9.9.13/",
        firmware_zip_name="Vigor2926_v3.9.9.13.zip",
        firmware_zip_url="https://fw.draytek.com.tw/Vigor2926/Firmware/v3.9.9.13/Vigor2926_v3.9.9.13.zip",
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        config_file = os.path.join(tmpdir, "models.yaml")
        state_file = os.path.join(tmpdir, "state.json")

        with open(config_file, "w") as f:
            yaml.dump(
                {
                    "models": [
                        {
                            "id": "vigor2926",
                            "name": "Vigor 2926",
                            "url": "https://fw.draytek.com.tw/Vigor2926/Firmware/",
                            "enabled": True,
                        }
                    ]
                },
                f,
            )

        # First run with notify_on_init=True
        exit_code = run_tracker(
            config_path=config_file,
            state_path=state_file,
            dry_run=False,
            notify_on_init=True,
        )
        assert exit_code == 0
        mock_notifier.send_firmware_alert.assert_called_once()

        # Second run with same version -> No notification
        mock_notifier.reset_mock()
        exit_code = run_tracker(
            config_path=config_file,
            state_path=state_file,
            dry_run=False,
            notify_on_init=True,
        )
        assert exit_code == 0
        mock_notifier.send_firmware_alert.assert_not_called()


@patch("src.tracker.TelegramNotifier")
@patch("src.tracker.HikvisionClient")
def test_run_tracker_hikvision_model(mock_hik_client_cls, mock_notifier_cls):
    mock_hik_client = MagicMock()
    mock_notifier = MagicMock()
    mock_hik_client_cls.return_value = mock_hik_client
    mock_notifier_cls.return_value = mock_notifier

    mock_hik_client.get_latest_firmware.return_value = FirmwareInfo(
        model_id="7208hqhi-m1-e",
        model_name="IDS-7208HQHI-M1/E",
        version="4.84.011",
        version_dir_url="https://www.hikvision.com/en/products/Turbo-HD-Products/DVR/Value-Series/ids-7208hqhi-m1-e/",
        firmware_zip_name="Firmware_Asia_V4.84.011_251217_S3000693361.zip",
        firmware_zip_url="https://assets.hikvision.com/file.zip",
        brand="hikvision",
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        config_file = os.path.join(tmpdir, "models.yaml")
        state_file = os.path.join(tmpdir, "state.json")

        with open(config_file, "w") as f:
            yaml.dump(
                {
                    "models": [
                        {
                            "id": "7208hqhi-m1-e",
                            "brand": "hikvision",
                            "name": "Hikvision iDS-7208HQHI-M1/E",
                            "enabled": True,
                        }
                    ]
                },
                f,
            )

        exit_code = run_tracker(
            config_path=config_file,
            state_path=state_file,
            dry_run=False,
            notify_on_init=True,
        )
        assert exit_code == 0
        mock_hik_client.get_latest_firmware.assert_called_once()
        mock_notifier.send_firmware_alert.assert_called_once()


@patch("src.tracker.TelegramNotifier")
@patch("src.tracker.HikvisionClient")
def test_run_tracker_groups_shared_hikvision_firmware(mock_hik_client_cls, mock_notifier_cls):
    mock_hik_client = MagicMock()
    mock_notifier = MagicMock()
    mock_hik_client_cls.return_value = mock_hik_client
    mock_notifier_cls.return_value = mock_notifier

    shared_zip = "https://assets.hikvision.com/prd/normal/all/files/202609/Firmware__V5.8.42_260827_S3000751723.zip"
    mock_hik_client.get_latest_firmware.side_effect = [
        FirmwareInfo(
            model_id="ds-2cd1043g2-liuf",
            model_name="DS-2CD1043G2-LIU(F)",
            version="5.8.42",
            version_dir_url="https://www.hikvision.com/en/products/.../ds-2cd1043g2-liu-f-/",
            firmware_zip_name="Firmware__V5.8.42_260827_S3000751723.zip",
            firmware_zip_url=shared_zip,
            firmware_size="23.8M",
            brand="hikvision",
        ),
        FirmwareInfo(
            model_id="ds-2cd1343g2-liuf",
            model_name="DS-2CD1343G2-LIU(F)(/AB)",
            version="5.8.42",
            version_dir_url="https://www.hikvision.com/en/products/.../ds-2cd1343g2-liu-f---ab-/",
            firmware_zip_name="Firmware__V5.8.42_260827_S3000751723.zip",
            firmware_zip_url=shared_zip,
            firmware_size="23.8M",
            brand="hikvision",
        ),
    ]

    with tempfile.TemporaryDirectory() as tmpdir:
        config_file = os.path.join(tmpdir, "models.yaml")
        state_file = os.path.join(tmpdir, "state.json")

        with open(config_file, "w") as f:
            yaml.dump(
                {
                    "hikvision": [
                        {"id": "ds-2cd1043g2-liuf", "name": "Hikvision DS-2CD1043G2-LIUF", "enabled": True},
                        {"id": "ds-2cd1343g2-liuf", "name": "Hikvision DS-2CD1343G2-LIUF", "enabled": True},
                    ]
                },
                f,
            )

        exit_code = run_tracker(
            config_path=config_file,
            state_path=state_file,
            dry_run=False,
            notify_on_init=True,
        )
        assert exit_code == 0
        assert mock_hik_client.get_latest_firmware.call_count == 2
        mock_notifier.send_firmware_alert.assert_not_called()
        mock_notifier.send_firmware_alerts.assert_called_once()
        grouped_arg = mock_notifier.send_firmware_alerts.call_args[0][0]
        assert [item.model_id for item in grouped_arg] == ["ds-2cd1043g2-liuf", "ds-2cd1343g2-liuf"]


@patch("src.tracker.run_tracker")
def test_cli_check_command(mock_run_tracker):
    mock_run_tracker.return_value = 0
    result = runner.invoke(app, ["check", "--dry-run", "--model", "vigor2926"])
    assert result.exit_code == 0
    mock_run_tracker.assert_called_once_with(
        config_path="config/models.yaml",
        state_path="data/state.json",
        dry_run=True,
        force_notify=False,
        notify_on_init=True,
        target_model="vigor2926",
        target_brand="",
    )


@patch("src.tracker.TelegramNotifier")
def test_cli_test_telegram_command(mock_notifier_cls):
    mock_notifier = MagicMock()
    mock_notifier_cls.return_value = mock_notifier
    mock_notifier.is_configured.return_value = True
    mock_notifier.send_test_message.return_value = True

    result = runner.invoke(app, ["test-telegram"])
    assert result.exit_code == 0
    mock_notifier.send_test_message.assert_called_once()


@patch("src.tracker.TelegramNotifier")
@patch("src.tracker.HikvisionClient")
def test_run_tracker_reports_failures_once_and_recovery(mock_hik_client_cls, mock_notifier_cls):
    import json

    mock_hik_client = MagicMock()
    mock_notifier = MagicMock()
    mock_hik_client_cls.return_value = mock_hik_client
    mock_notifier_cls.return_value = mock_notifier

    mock_hik_client.get_latest_firmware.return_value = None
    mock_hik_client.last_error = "Hikvision trả về trang chống bot (TencentEdgeOne)"

    with tempfile.TemporaryDirectory() as tmpdir:
        config_file = os.path.join(tmpdir, "models.yaml")
        state_file = os.path.join(tmpdir, "state.json")
        with open(config_file, "w") as f:
            yaml.dump(
                {"models": [{"id": "ds-3e1505p-ei-m", "brand": "hikvision", "name": "DS-3E1505P-EI/M"}]},
                f,
            )

        # First failing run: alert sent, non-zero exit, health recorded in state.
        assert run_tracker(config_path=config_file, state_path=state_file) == 1
        mock_notifier.send_check_failures.assert_called_once()
        payload = mock_notifier.send_check_failures.call_args.args[0]
        assert payload[0]["is_new"] is True
        assert "chống bot" in payload[0]["reason"]
        with open(state_file) as f:
            assert "ds-3e1505p-ei-m" in json.load(f)["_health"]

        # Still failing: no repeated Telegram alert, but still a failing exit code.
        mock_notifier.reset_mock()
        assert run_tracker(config_path=config_file, state_path=state_file) == 1
        mock_notifier.send_check_failures.assert_not_called()

        # Recovered: recovery alert, health cleared.
        mock_notifier.reset_mock()
        mock_hik_client.get_latest_firmware.return_value = FirmwareInfo(
            model_id="ds-3e1505p-ei-m",
            model_name="DS-3E1505P-EI/M",
            version="1.0.0",
            version_dir_url="https://www.hikvision.com/",
            brand="hikvision",
        )
        assert run_tracker(config_path=config_file, state_path=state_file) == 0
        mock_notifier.send_check_recovered.assert_called_once_with(["DS-3E1505P-EI/M"])
        with open(state_file) as f:
            assert "_health" not in json.load(f)


@patch("src.tracker.TelegramNotifier")
@patch("src.tracker.HikvisionClient")
def test_run_tracker_dry_run_failure_sends_nothing(mock_hik_client_cls, mock_notifier_cls):
    mock_hik_client = MagicMock()
    mock_notifier = MagicMock()
    mock_hik_client_cls.return_value = mock_hik_client
    mock_notifier_cls.return_value = mock_notifier
    mock_hik_client.get_latest_firmware.return_value = None
    mock_hik_client.last_error = None

    with tempfile.TemporaryDirectory() as tmpdir:
        config_file = os.path.join(tmpdir, "models.yaml")
        state_file = os.path.join(tmpdir, "state.json")
        with open(config_file, "w") as f:
            yaml.dump({"models": [{"id": "m1", "brand": "hikvision", "name": "M1"}]}, f)

        assert run_tracker(config_path=config_file, state_path=state_file, dry_run=True) == 1
        mock_notifier.send_check_failures.assert_not_called()
        assert not os.path.exists(state_file)
