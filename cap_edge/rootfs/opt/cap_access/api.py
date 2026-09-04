"""HTTP client for CAP Edge /api/ha/*."""
from __future__ import annotations

import logging
from typing import Any

import aiohttp

from .const import CONF_BASE_URL, CONF_TOKEN, CONF_VERIFY_TLS

_LOGGER = logging.getLogger(__name__)


class CapEdgeError(Exception):
    """Raised when Edge API calls fail."""


class CapEdgeAuthError(CapEdgeError):
    """Unauthorized / forbidden."""


class CapEdgeClient:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        *,
        base_url: str,
        token: str,
        verify_tls: bool = True,
    ) -> None:
        self._session = session
        self.base_url = (base_url or "").rstrip("/")
        self.token = token or ""
        self.verify_tls = verify_tls

    @classmethod
    def from_config(
        cls, session: aiohttp.ClientSession, data: dict[str, Any]
    ) -> CapEdgeClient:
        return cls(
            session,
            base_url=str(data.get(CONF_BASE_URL) or ""),
            token=str(data.get(CONF_TOKEN) or ""),
            verify_tls=bool(data.get(CONF_VERIFY_TLS, True)),
        )

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def _request(
        self, method: str, path: str, json_body: dict[str, Any] | None = None
    ) -> Any:
        if not path.startswith("/"):
            path = "/" + path
        url = f"{self.base_url}{path}"
        try:
            async with self._session.request(
                method,
                url,
                headers=self._headers(),
                json=json_body,
                ssl=False if not self.verify_tls else None,
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                text = await resp.text()
                if resp.status in (401, 403):
                    raise CapEdgeAuthError(f"HTTP {resp.status}: {text[:200]}")
                if resp.status >= 400:
                    raise CapEdgeError(f"HTTP {resp.status}: {text[:300]}")
                if not text.strip():
                    return {}
                try:
                    return await resp.json(content_type=None)
                except Exception:
                    return {"raw": text[:500]}
        except (CapEdgeError, CapEdgeAuthError):
            raise
        except Exception as err:
            raise CapEdgeError(str(err)) from err

    async def status(self) -> dict[str, Any]:
        data = await self._request("GET", "/api/ha/status")
        if not isinstance(data, dict) or not data.get("ok"):
            raise CapEdgeError(f"Unexpected status payload: {data!r}")
        return data

    async def list_doors(self) -> list[dict[str, Any]]:
        data = await self._request("GET", "/api/ha/doors")
        if not isinstance(data, dict):
            raise CapEdgeError("Invalid doors response")
        doors = data.get("doors") or []
        return [d for d in doors if isinstance(d, dict) and d.get("door_id")]

    async def door_status(self, door_id: str) -> dict[str, Any]:
        data = await self._request("GET", f"/api/ha/doors/{door_id}/status")
        if not isinstance(data, dict):
            raise CapEdgeError("Invalid door status")
        return data

    async def unlock(
        self,
        door_id: str,
        seconds: float | None = None,
        *,
        ha_user_id: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"user_hint": "Home Assistant"}
        if seconds is not None:
            body["seconds"] = seconds
        if ha_user_id:
            body["ha_user_id"] = str(ha_user_id).strip()
        data = await self._request("POST", f"/api/ha/doors/{door_id}/open", body)
        if not isinstance(data, dict):
            raise CapEdgeError("Invalid open response")
        return data

    async def lock(self, door_id: str) -> dict[str, Any]:
        data = await self._request(
            "POST",
            f"/api/ha/doors/{door_id}/control",
            {"user_hint": "Home Assistant", "lock_action": "lock"},
        )
        if not isinstance(data, dict):
            raise CapEdgeError("Invalid lock response")
        return data

    async def control(
        self,
        door_id: str,
        *,
        held_unlocked: bool | None = None,
        deny_all: bool | None = None,
        ha_user_id: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"user_hint": "Home Assistant"}
        if held_unlocked is not None:
            body["held_unlocked"] = bool(held_unlocked)
        if deny_all is not None:
            body["deny_all"] = bool(deny_all)
        if ha_user_id:
            body["ha_user_id"] = str(ha_user_id).strip()
        if "held_unlocked" not in body and "deny_all" not in body:
            raise CapEdgeError("No control fields")
        data = await self._request("POST", f"/api/ha/doors/{door_id}/control", body)
        if not isinstance(data, dict):
            raise CapEdgeError("Invalid control response")
        return data

    async def get_ha_config(self) -> dict[str, Any]:
        data = await self._request("GET", "/api/ha/config")
        if not isinstance(data, dict):
            raise CapEdgeError("Invalid HA config response")
        return data

    async def put_ha_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        data = await self._request("PUT", "/api/ha/config", patch)
        if not isinstance(data, dict):
            raise CapEdgeError("Invalid HA config update response")
        return data
