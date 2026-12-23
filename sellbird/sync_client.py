"""HTTP client for the HP sync endpoints, used by sms_gate.SmsGate. PREPARED, NOT CONNECTED.

- Only Tailscale addresses (100.64.0.0/10) are accepted. Anything else is
  refused when the client is built, so a public or LAN address cannot be used.
- Every request carries the sync token (separate from the EZ Texting HMAC secret).
- Every failure is raised as SyncError, which SmsGate turns into a blocked SMS.
- Uses httpx with a short timeout. It never retries a send; it only reads and acks.
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlparse

import httpx

from sellbird.sms_gate import SyncError

TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")
TIMEOUT_SECONDS = 5.0
PENDING_LIMIT = 50


class HpSyncClient:
    def __init__(self, base_url: str, token: str, *, transport: httpx.BaseTransport | None = None):
        parsed = urlparse(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("base_url must be an http(s) URL with a host")
        try:
            address = ipaddress.ip_address(parsed.hostname)
        except ValueError:
            raise ValueError("base_url must use the HP's Tailscale IP address, not a name")
        if address not in TAILSCALE_NET:
            raise ValueError("refusing a non-Tailscale address for HP sync")
        if len(token or "") < 32:
            raise ValueError("sync token must be at least 32 characters")
        self._base = base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {token}"}
        self._client = httpx.Client(timeout=TIMEOUT_SECONDS, transport=transport)

    def close(self) -> None:
        self._client.close()

    def pending(self) -> list[dict]:
        try:
            response = self._client.get(f"{self._base}/sync/pending",
                                        params={"limit": PENDING_LIMIT}, headers=self._headers)
        except httpx.HTTPError as e:
            raise SyncError(f"could not reach the HP ({type(e).__name__})")
        if response.status_code == 401:
            raise SyncError("the HP refused the sync token (401)")
        if response.status_code != 200:
            raise SyncError(f"the HP answered {response.status_code}")
        try:
            data = response.json()
        except ValueError:
            raise SyncError("the HP answered something that is not JSON")
        if not isinstance(data, list):
            raise SyncError("the HP answered something that is not a list")
        return data

    def ack(self, ids: list[int]) -> None:
        if not ids:
            return
        try:
            response = self._client.post(f"{self._base}/sync/ack", json={"ids": [int(i) for i in ids]},
                                         headers=self._headers)
        except httpx.HTTPError as e:
            raise SyncError(f"could not reach the HP to ack ({type(e).__name__})")
        if response.status_code == 401:
            raise SyncError("the HP refused the sync token on ack (401)")
        if response.status_code != 200:
            raise SyncError(f"the HP answered {response.status_code} to the ack")
