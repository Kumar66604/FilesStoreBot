"""VPLINK configuration and per-user verification state."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from secrets import token_urlsafe
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class ShortenerService:
    def __init__(self, database, settings) -> None:
        self._app_settings = database.app_settings
        self._challenges = database.shortener_challenges
        self._subscriptions = database.subscriptions
        self._settings = settings

    async def get_config(self) -> dict:
        document = await self._app_settings.find_one({"_id": "shortener"})
        return {
            "enabled": document.get("enabled", False) if document else False,
            "hours": max(1, int(document.get("hours", 6))) if document else 6,
            "api_key": document.get("api_key", "") if document else "",
            "help_url": document.get("help_url", "") if document else "",
        }

    async def set_enabled(self, enabled: bool) -> None:
        await self._app_settings.update_one(
            {"_id": "shortener"}, {"$set": {"enabled": enabled}}, upsert=True
        )

    async def set_api_key(self, api_key: str) -> None:
        await self._app_settings.update_one(
            {"_id": "shortener"}, {"$set": {"api_key": api_key}}, upsert=True
        )

    async def set_hours(self, hours: int) -> None:
        if hours <= 0 or hours > 8760:
            raise ValueError("Verification hours must be between 1 and 8760.")
        await self._app_settings.update_one(
            {"_id": "shortener"}, {"$set": {"hours": hours}}, upsert=True
        )

    async def set_help_url(self, help_url: str) -> None:
        parsed = urlparse(help_url)
        if parsed.scheme != "https" or not parsed.netloc:
            raise ValueError("Help link must be a complete HTTPS URL.")
        await self._app_settings.update_one(
            {"_id": "shortener"}, {"$set": {"help_url": help_url}}, upsert=True
        )

    async def has_valid_verification(self, user_id: int) -> bool:
        document = await self._subscriptions.find_one(
            {"_id": user_id}, {"shortener_verified_until": 1}
        )
        expiry = _as_utc(document.get("shortener_verified_until")) if document else None
        return bool(expiry and expiry > _utc_now())

    async def is_exempt(self, user_id: int, admin_ids: list[int]) -> bool:
        if user_id in admin_ids:
            return True
        document = await self._subscriptions.find_one(
            {"_id": user_id}, {"subscription_until": 1}
        )
        expiry = _as_utc(document.get("subscription_until")) if document else None
        return bool(expiry and expiry > _utc_now())

    async def create_short_verification(self, user_id: int, bot_username: str) -> str:
        config = await self.get_config()
        if not config["api_key"]:
            raise RuntimeError("VPLINK API key is not configured.")
        token = token_urlsafe(18).replace("-", "_")
        await self._challenges.insert_one({
            "_id": token,
            "user_id": user_id,
            "expires_at": _utc_now() + timedelta(hours=1),
            "used": False,
        })
        callback = f"https://t.me/{bot_username}?start=sv_{token}"
        try:
            shortened = await asyncio.to_thread(self._shorten, config["api_key"], callback)
        except Exception:
            await self._challenges.delete_one({"_id": token})
            raise
        return shortened

    @staticmethod
    def _shorten(api_key: str, destination: str) -> str:
        query = urlencode({"api": api_key, "url": destination})
        request = Request(f"https://vplink.in/api?{query}", headers={"User-Agent": "FilesStoreBot/1.0"})
        with urlopen(request, timeout=15) as response:
            body = response.read().decode("utf-8")
        try:
            result = json.loads(body)
        except json.JSONDecodeError as error:
            raise RuntimeError("VPLINK returned an invalid response.") from error
        if result.get("status") != "success" or not result.get("shortenedUrl"):
            raise RuntimeError(result.get("message", "VPLINK could not shorten the verification link."))
        return result["shortenedUrl"]

    async def consume_challenge(self, user_id: int, token: str) -> bool:
        now = _utc_now()
        challenge = await self._challenges.find_one_and_update(
            {"_id": token, "user_id": user_id, "used": False, "expires_at": {"$gt": now}},
            {"$set": {"used": True}},
        )
        if not challenge:
            return False
        config = await self.get_config()
        await self._subscriptions.update_one(
            {"_id": user_id},
            {"$set": {"shortener_verified_until": now + timedelta(hours=config["hours"])}},
            upsert=True,
        )
        return True
