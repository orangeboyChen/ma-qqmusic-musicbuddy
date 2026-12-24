"""Public city coordinates and current weather for the original location panel."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from aiohttp import ClientError, ClientTimeout

from .client import MusicBuddyError

if TYPE_CHECKING:
    from aiohttp import ClientSession

CITY_NAMES = {
    "CN-BJ": "北京",
    "CN-TJ": "天津",
    "CN-SH": "上海",
    "CN-CQ": "重庆",
    "CN-HK": "香港",
    "CN-MO": "澳门",
}
CONDITIONS = {
    0: "晴",
    1: "少云",
    2: "多云",
    3: "阴",
    45: "雾",
    48: "雾",
    51: "小毛毛雨",
    53: "毛毛雨",
    55: "毛毛雨",
    56: "冻毛毛雨",
    57: "冻毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    66: "冻雨",
    67: "冻雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    77: "雪粒",
    80: "阵雨",
    81: "阵雨",
    82: "强阵雨",
    85: "阵雪",
    86: "强阵雪",
    95: "雷雨",
    96: "雷雨伴冰雹",
    99: "雷雨伴冰雹",
}


async def _get(http: ClientSession, url: str, params: dict[str, str]) -> Any:
    async with http.get(
        url,
        params=params,
        headers={
            "User-Agent": "MA MusicBuddy weather (https://github.com/orangeboyChen/ma-qqmusic-musicbuddy)"
        },
        timeout=ClientTimeout(total=8),
        allow_redirects=False,
    ) as response:
        response.raise_for_status()
        return await response.json()


async def _forecast(http: ClientSession, location: dict[str, str]) -> dict[str, Any]:
    data = await _get(
        http,
        "https://api.open-meteo.com/v1/forecast",
        {"current": "temperature_2m,weather_code", **location},
    )
    current = data["current"]
    return {
        "Phenomena": CONDITIONS.get(current["weather_code"], "天气未知"),
        "Temperature": f"{current['temperature_2m']:.0f}",
    }


async def city_weather(http: ClientSession, city: str) -> dict[str, str]:
    """Look up the public coordinates of a city chosen in the weather panel."""
    try:
        data = await _get(
            http,
            "https://geocoding-api.open-meteo.com/v1/search",
            {"name": city, "count": "1", "language": "zh", "countryCode": "CN"},
        )
        match = data["results"][0]
        forecast = await _forecast(
            http, {"latitude": str(match["latitude"]), "longitude": str(match["longitude"])}
        )
        return {"AreaName": city, **forecast}
    except (ClientError, TimeoutError, ValueError, KeyError, IndexError, TypeError) as err:
        raise MusicBuddyError("暂时无法查询这个城市的天气。") from err


async def location_weather(
    http: ClientSession, latitude: float, longitude: float
) -> dict[str, str]:
    """Use approximate coordinates from the device that opened MusicBuddy."""
    location = {"latitude": f"{latitude:.2f}", "longitude": f"{longitude:.2f}"}
    try:
        place, forecast = await asyncio.gather(
            _get(
                http,
                "https://nominatim.openstreetmap.org/reverse",
                {
                    "lat": location["latitude"],
                    "lon": location["longitude"],
                    "zoom": "8",
                    "format": "jsonv2",
                    "accept-language": "zh-CN",
                },
            ),
            _forecast(http, location),
        )
        address = place["address"]
        municipality = CITY_NAMES.get(address.get("ISO3166-2-lvl4", "")) or CITY_NAMES.get(
            address.get("ISO3166-2-lvl3", "")
        )
        city = municipality or address.get("city") or address.get("municipality") or place["name"]
        return {"AreaName": city, **forecast}
    except (ClientError, TimeoutError, ValueError, KeyError, TypeError) as err:
        raise MusicBuddyError("暂时无法定位城市。请手动选择。") from err
