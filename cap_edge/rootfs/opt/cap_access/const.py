"""Constants for the CAP Access Home Assistant integration."""

DOMAIN = "cap_access"
CONF_BASE_URL = "base_url"
CONF_TOKEN = "token"
CONF_VERIFY_TLS = "verify_tls"

# Options / setup step — CAP Edge → HA events (LLAT lives on Edge)
CONF_HA_ENABLED = "ha_enabled"
CONF_HA_BASE_URL = "ha_base_url"
CONF_HA_TOKEN = "ha_token"
CONF_HA_EMIT_EVENTS = "ha_emit_events"
CONF_HA_TOKEN_SET = "ha_token_set"
CONF_HA_CLEAR_TOKEN = "ha_clear_token"

DEFAULT_NAME = "CAP Access"
# Fallback poll; contact/lock pushes via Edge `cap_door_status` when LLAT is configured.
DEFAULT_SCAN_INTERVAL = 2  # seconds

ATTR_DOOR_ID = "door_id"
EVENT_DOOR_STATUS = "cap_door_status"
EVENT_ACCESS = "cap_access"
