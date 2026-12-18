"""Constantes da integração SMS PowerView."""

from __future__ import annotations

from typing import Final

from homeassistant.const import Platform

DOMAIN: Final = "sms_powerview"
PLATFORMS: Final = [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.SENSOR]

# Chaves guardadas na entrada de configuração (além de url, username e password).
CONF_DEVICE_ID: Final = "iddevice"
CONF_CODE: Final = "code"
CONF_FINGERPRINT: Final = "certificate_fingerprint"

DEFAULT_SCAN_INTERVAL: Final = 30
MIN_SCAN_INTERVAL: Final = 10
MAX_SCAN_INTERVAL: Final = 3600

MANUFACTURER: Final = "SMS (Legrand)"
DEFAULT_TITLE: Final = "Nobreak SMS"
