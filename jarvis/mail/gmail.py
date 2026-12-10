"""Read-only Gmail client. It uses the gmail.readonly scope and has no method
that sends, modifies, labels or deletes mail."""

from __future__ import annotations

import base64
import time
from dataclasses import dataclass

import httpx

TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://gmail.googleapis.com/gmail/v1/users/me"
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"


class GmailError(Exception):
    pass


@dataclass
class EmailMeta:
    id: str
    thread_id: str
    sender: str
    subject: str
    date: str
    snippet: str


class GmailClient:
    def __init__(self, client_id: str | None, client_secret: str | None, refresh_token: str | None,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        if not (client_id and client_secret and refresh_token):
            raise GmailError("Gmail is not connected. Run scripts/gmail_auth.py once and set the GMAIL_* secrets.")
        self._creds = {"client_id": client_id, "client_secret": client_secret, "refresh_token": refresh_token,
                       "grant_type": "refresh_token"}
        self._http = httpx.AsyncClient(timeout=30, transport=transport, headers={"User-Agent": "jarvis-email"})
        self._token: str | None = None
        self._expires = 0.0

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _auth(self) -> dict[str, str]:
        if self._token is None or time.time() > self._expires - 60:
            r = await self._http.post(TOKEN_URL, data=self._creds)
            if r.status_code != 200:
                raise GmailError(f"Google sign-in failed ({r.status_code}). Run scripts/gmail_auth.py again.")
            data = r.json()
            self._token, self._expires = data["access_token"], time.time() + int(data.get("expires_in", 3600))
        return {"Authorization": f"Bearer {self._token}"}

    async def _get(self, path: str, params=None) -> dict:
        r = await self._http.get(f"{API}{path}", params=params, headers=await self._auth())
        if r.status_code != 200:
            raise GmailError(f"Gmail answered {r.status_code}")
        return r.json()

    async def list_ids(self, query: str, limit: int) -> list[str]:
        data = await self._get("/messages", {"q": query, "maxResults": limit})
        return [m["id"] for m in data.get("messages", [])]

    async def meta(self, message_id: str) -> EmailMeta:
        params = [("format", "metadata"), ("metadataHeaders", "From"), ("metadataHeaders", "Subject"),
                  ("metadataHeaders", "Date")]
        data = await self._get(f"/messages/{message_id}", params)
        headers = {h["name"].lower(): h["value"] for h in data.get("payload", {}).get("headers", [])}
        return EmailMeta(data["id"], data.get("threadId", ""), headers.get("from", ""), headers.get("subject", ""),
                         headers.get("date", ""), data.get("snippet", ""))

    async def body(self, message_id: str, limit: int = 4000) -> str:
        data = await self._get(f"/messages/{message_id}", {"format": "full"})
        texts: list[str] = []

        def walk(part: dict) -> None:
            if part.get("mimeType") == "text/plain" and part.get("body", {}).get("data"):
                raw = part["body"]["data"]
                texts.append(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8", errors="replace"))
            for child in part.get("parts", []) or []:
                walk(child)

        walk(data.get("payload", {}))
        return ("\n".join(texts) or data.get("snippet", ""))[:limit]
