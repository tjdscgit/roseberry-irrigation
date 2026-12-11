import logging
from pathlib import Path

import pytest

from bridge import config, log

ROOT = Path(__file__).resolve().parent.parent


def test_example_config_loads_with_safe_defaults():
    cfg = config.load(ROOT / "config.example.toml")
    assert cfg.bridge.dry_run is True
    assert cfg.rainbird.mock and cfg.linktap.mock and cfg.ecowitt.mock
    assert cfg.safety.max_run_minutes == 120
    assert cfg.safety.command_expiry_seconds == 120


def test_empty_config_falls_back_to_safe_defaults():
    cfg = config.parse({})
    assert cfg.bridge.dry_run and cfg.rainbird.mock and cfg.linktap.mock and cfg.ecowitt.mock
    assert cfg.safety.max_run_minutes == 120


def test_misspelt_setting_is_an_error_not_ignored():
    with pytest.raises(config.ConfigError, match="max_run_minute"):
        config.parse({"safety": {"max_run_minute": 600}})


def test_unknown_section_is_an_error():
    with pytest.raises(config.ConfigError, match="saftey"):
        config.parse({"saftey": {}})


def test_wrong_type_is_an_error():
    with pytest.raises(config.ConfigError, match="dry_run"):
        config.parse({"bridge": {"dry_run": "no"}})


@pytest.mark.parametrize("minutes", [0, 241, 1000])
def test_run_cap_must_be_sensible(minutes):
    with pytest.raises(config.ConfigError, match="max_run_minutes"):
        config.parse({"safety": {"max_run_minutes": minutes}})


def test_rainbird_cannot_be_polled_too_fast():
    with pytest.raises(config.ConfigError, match="poll_seconds"):
        config.parse({"rainbird": {"poll_seconds": 5}})


def test_missing_file_explains_what_to_do(tmp_path):
    with pytest.raises(config.ConfigError, match="config.example.toml"):
        config.load(tmp_path / "config.toml")


def test_secrets_stay_out_of_repr_and_are_listed():
    cfg = config.parse({"rainbird": {"password": "hunter22"}, "supabase": {"service_key": "sb_secret_abc"}})
    assert "hunter22" not in repr(cfg)
    assert "sb_secret_abc" not in repr(cfg)
    assert set(cfg.secrets()) == {"hunter22", "sb_secret_abc"}


def test_warns_when_real_devices_have_no_password():
    cfg = config.parse({"rainbird": {"mock": False}})
    assert any("rainbird.password" in w for w in cfg.warnings())
    assert not any("rainbird.password" in w for w in config.parse({}).warnings())


def test_log_redacts_secrets(tmp_path):
    path = log.setup(tmp_path, ["hunter22"])
    logging.getLogger("test").warning("login failed with password %s", "hunter22")
    for h in logging.getLogger().handlers:
        h.flush()
    text = path.read_text(encoding="utf-8")
    assert "hunter22" not in text
    assert "***" in text
    for h in list(logging.getLogger().handlers):
        h.close()
        logging.getLogger().removeHandler(h)
