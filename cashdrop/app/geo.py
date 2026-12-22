"""Turning a place name into real coordinates, and measuring distance."""
import asyncio
import math
import time

import httpx

from . import config


def miles_between(lat1, lng1, lat2, lng2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin((p2 - p1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2
    )
    return 3958.8 * 2 * math.asin(min(1, math.sqrt(a)))


async def find_place(query: str) -> list[dict]:
    """Up to 5 matches as {name, address, lat, lng}."""
    if config.GOOGLE_MAPS_API_KEY:
        return await _google(query)
    return await _nominatim(query)


async def _google(query: str) -> list[dict]:
    async with httpx.AsyncClient(timeout=8) as http:
        r = await http.post(
            "https://places.googleapis.com/v1/places:searchText",
            json={"textQuery": query, "pageSize": 5},
            headers={
                "X-Goog-Api-Key": config.GOOGLE_MAPS_API_KEY,
                "X-Goog-FieldMask": "places.displayName,places.formattedAddress,places.location",
            },
        )
        r.raise_for_status()
    return [
        {
            "name": p.get("displayName", {}).get("text", ""),
            "address": p.get("formattedAddress", ""),
            "lat": p["location"]["latitude"],
            "lng": p["location"]["longitude"],
        }
        for p in r.json().get("places", [])
        if "location" in p
    ]


_nominatim_lock = asyncio.Lock()
_nominatim_last = 0.0


async def _nominatim(query: str) -> list[dict]:
    # OpenStreetMap's free service allows at most one request per second.
    global _nominatim_last
    async with _nominatim_lock:
        await asyncio.sleep(max(0, _nominatim_last + 1.1 - time.monotonic()))
        try:
            async with httpx.AsyncClient(timeout=8) as http:
                r = await http.get(
                    "https://nominatim.openstreetmap.org/search",
                    params={"q": query, "format": "jsonv2", "limit": 5},
                    headers={"User-Agent": "CashDrop/1.0"},
                )
                r.raise_for_status()
        finally:
            _nominatim_last = time.monotonic()
    return [
        {
            "name": p.get("name") or p["display_name"].split(",")[0],
            "address": p["display_name"],
            "lat": float(p["lat"]),
            "lng": float(p["lon"]),
        }
        for p in r.json()
    ]
