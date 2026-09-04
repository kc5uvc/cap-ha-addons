"""Config flow for CAP Access (UI only — no configuration.yaml)."""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import CapEdgeAuthError, CapEdgeClient, CapEdgeError
from .const import (
    CONF_BASE_URL,
    CONF_HA_BASE_URL,
    CONF_HA_CLEAR_TOKEN,
    CONF_HA_EMIT_EVENTS,
    CONF_HA_ENABLED,
    CONF_HA_TOKEN,
    CONF_HA_TOKEN_SET,
    CONF_TOKEN,
    CONF_VERIFY_TLS,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_BASE_URL, default="http://cap-edge:8080"): str,
        vol.Required(CONF_TOKEN): str,
        vol.Optional(CONF_VERIFY_TLS, default=True): bool,
    }
)


def _default_ha_url(hass: HomeAssistant, edge_base_url: str = "") -> str:
    edge = (edge_base_url or "").strip().lower()
    # Edge running as Supervisor add-on should call Core on the HA Docker network.
    if "cap-edge" in edge:
        return "http://homeassistant:8123"
    try:
        from homeassistant.helpers.network import get_url

        return str(get_url(hass, prefer_external=False) or "").rstrip("/")
    except Exception:  # noqa: BLE001
        return "http://homeassistant:8123"


async def _validate_edge(
    hass: HomeAssistant, data: dict[str, Any]
) -> dict[str, Any]:
    session = async_get_clientsession(hass)
    client = CapEdgeClient.from_config(session, data)
    return await client.status()


async def _push_ha_bridge(
    hass: HomeAssistant,
    edge_data: dict[str, Any],
    *,
    enabled: bool,
    ha_base_url: str,
    ha_token: str,
    emit_events: bool,
    clear_token: bool = False,
) -> dict[str, Any]:
    """Push HA outbound settings to Edge. Returns Edge public config."""
    session = async_get_clientsession(hass)
    client = CapEdgeClient.from_config(session, edge_data)
    patch: dict[str, Any] = {
        "enabled": bool(enabled),
        "emit_events": bool(emit_events),
        "base_url": (ha_base_url or "").strip().rstrip("/"),
        "test": True,
    }
    tok = (ha_token or "").strip()
    if clear_token:
        patch["token_clear"] = True
    elif tok:
        patch["token"] = tok
    result = await client.put_ha_config(patch)
    return result if isinstance(result, dict) else {}


class CapAccessConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for CAP Access."""

    VERSION = 1

    def __init__(self) -> None:
        self._edge_data: dict[str, Any] = {}

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        return CapAccessOptionsFlow(config_entry)

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            base = str(user_input.get(CONF_BASE_URL) or "").strip().rstrip("/")
            token = str(user_input.get(CONF_TOKEN) or "").strip()
            user_input[CONF_BASE_URL] = base
            user_input[CONF_TOKEN] = token
            try:
                status = await _validate_edge(self.hass, user_input)
            except CapEdgeAuthError:
                errors["base"] = "invalid_auth"
            except CapEdgeError:
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Unexpected CAP Edge validation error")
                errors["base"] = "unknown"
            else:
                site_id = status.get("site_id")
                unique = f"cap_edge_{site_id}" if site_id is not None else base
                await self.async_set_unique_id(unique)
                self._abort_if_unique_id_configured()
                self._edge_data = dict(user_input)
                self.context["title_placeholders"] = {
                    "site": str(site_id) if site_id is not None else base
                }
                self._pending_title = (
                    f"CAP Access (site {site_id})"
                    if site_id is not None
                    else "CAP Access"
                )
                return await self.async_step_ha_events()

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_DATA_SCHEMA,
            errors=errors,
        )

    async def async_step_ha_events(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Optional: paste HA LLAT so Edge can fire cap_access events."""
        errors: dict[str, str] = {}
        defaults = {
            CONF_HA_ENABLED: True,
            CONF_HA_EMIT_EVENTS: True,
            CONF_HA_BASE_URL: _default_ha_url(
                self.hass, str(self._edge_data.get(CONF_BASE_URL) or "")
            ),
            CONF_HA_TOKEN: "",
        }

        if user_input is not None:
            enabled = bool(user_input.get(CONF_HA_ENABLED, True))
            emit = bool(user_input.get(CONF_HA_EMIT_EVENTS, True))
            ha_url = str(user_input.get(CONF_HA_BASE_URL) or "").strip().rstrip("/")
            ha_tok = str(user_input.get(CONF_HA_TOKEN) or "").strip()

            options: dict[str, Any] = {
                CONF_HA_ENABLED: enabled,
                CONF_HA_EMIT_EVENTS: emit,
                CONF_HA_BASE_URL: ha_url,
                CONF_HA_TOKEN_SET: False,
            }

            if enabled and (ha_tok or ha_url):
                if enabled and not ha_tok:
                    errors["base"] = "ha_token_required"
                elif enabled and not ha_url:
                    errors["base"] = "ha_url_required"
                else:
                    try:
                        pushed = await _push_ha_bridge(
                            self.hass,
                            self._edge_data,
                            enabled=enabled,
                            ha_base_url=ha_url,
                            ha_token=ha_tok,
                            emit_events=emit,
                        )
                        cfg = (pushed.get("config") or {}) if isinstance(pushed, dict) else {}
                        options[CONF_HA_TOKEN_SET] = bool(cfg.get("token_set"))
                        test = pushed.get("test") or {}
                        if isinstance(test, dict) and test.get("ok") is False:
                            errors["base"] = "ha_unreachable"
                    except CapEdgeAuthError:
                        errors["base"] = "invalid_auth"
                    except CapEdgeError:
                        errors["base"] = "cannot_connect"
                    except Exception:  # noqa: BLE001
                        _LOGGER.exception("Failed to push HA bridge config to Edge")
                        errors["base"] = "unknown"

            if not errors:
                title = getattr(self, "_pending_title", None) or "CAP Access"
                return self.async_create_entry(
                    title=title,
                    data=self._edge_data,
                    options=options,
                )

            defaults.update(
                {
                    CONF_HA_ENABLED: enabled,
                    CONF_HA_EMIT_EVENTS: emit,
                    CONF_HA_BASE_URL: ha_url,
                }
            )

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_HA_ENABLED, default=defaults[CONF_HA_ENABLED]
                ): bool,
                vol.Optional(
                    CONF_HA_EMIT_EVENTS, default=defaults[CONF_HA_EMIT_EVENTS]
                ): bool,
                vol.Optional(
                    CONF_HA_BASE_URL, default=defaults[CONF_HA_BASE_URL]
                ): str,
                vol.Optional(CONF_HA_TOKEN, default=""): str,
            }
        )
        return self.async_show_form(
            step_id="ha_events",
            data_schema=schema,
            errors=errors,
        )


class CapAccessOptionsFlow(config_entries.OptionsFlow):
    """Configure CAP → HA event bridge (LLAT stored on Edge)."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._config_entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        opts = dict(self._config_entry.options or {})
        edge = dict(self._config_entry.data)

        token_set = bool(opts.get(CONF_HA_TOKEN_SET))
        ha_url = str(opts.get(CONF_HA_BASE_URL) or _default_ha_url(self.hass))
        enabled = bool(opts.get(CONF_HA_ENABLED, True))
        emit = bool(opts.get(CONF_HA_EMIT_EVENTS, True))
        try:
            session = async_get_clientsession(self.hass)
            client = CapEdgeClient.from_config(session, edge)
            remote = await client.get_ha_config()
            cfg = (remote.get("config") or {}) if isinstance(remote, dict) else {}
            if cfg.get("base_url"):
                ha_url = str(cfg.get("base_url")).rstrip("/")
            if "enabled" in cfg:
                enabled = bool(cfg.get("enabled"))
            if "emit_events" in cfg:
                emit = bool(cfg.get("emit_events"))
            token_set = bool(cfg.get("token_set"))
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Could not preload Edge HA config", exc_info=True)

        if user_input is not None:
            enabled = bool(user_input.get(CONF_HA_ENABLED, True))
            emit = bool(user_input.get(CONF_HA_EMIT_EVENTS, True))
            ha_url = str(user_input.get(CONF_HA_BASE_URL) or "").strip().rstrip("/")
            ha_tok = str(user_input.get(CONF_HA_TOKEN) or "").strip()
            clear = bool(user_input.get(CONF_HA_CLEAR_TOKEN, False))

            if enabled and not ha_url:
                errors["base"] = "ha_url_required"
            elif enabled and not ha_tok and not token_set and not clear:
                errors["base"] = "ha_token_required"
            else:
                try:
                    pushed = await _push_ha_bridge(
                        self.hass,
                        edge,
                        enabled=enabled,
                        ha_base_url=ha_url,
                        ha_token=ha_tok,
                        emit_events=emit,
                        clear_token=clear,
                    )
                    cfg = (pushed.get("config") or {}) if isinstance(pushed, dict) else {}
                    test = pushed.get("test") or {}
                    if enabled and isinstance(test, dict) and test.get("ok") is False:
                        errors["base"] = "ha_unreachable"
                    else:
                        return self.async_create_entry(
                            title="",
                            data={
                                CONF_HA_ENABLED: enabled,
                                CONF_HA_EMIT_EVENTS: emit,
                                CONF_HA_BASE_URL: ha_url,
                                CONF_HA_TOKEN_SET: bool(cfg.get("token_set")),
                            },
                        )
                except CapEdgeAuthError:
                    errors["base"] = "invalid_auth"
                except CapEdgeError:
                    errors["base"] = "cannot_connect"
                except Exception:  # noqa: BLE001
                    _LOGGER.exception("Options: failed to push HA bridge to Edge")
                    errors["base"] = "unknown"

        schema = vol.Schema(
            {
                vol.Optional(CONF_HA_ENABLED, default=enabled): bool,
                vol.Optional(CONF_HA_EMIT_EVENTS, default=emit): bool,
                vol.Optional(CONF_HA_BASE_URL, default=ha_url): str,
                vol.Optional(CONF_HA_TOKEN, default=""): str,
                vol.Optional(CONF_HA_CLEAR_TOKEN, default=False): bool,
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=schema,
            errors=errors,
        )
