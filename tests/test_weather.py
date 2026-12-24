"""Exercise the weather fallback without a device position or an external request."""

from qqmusic_musicbuddy.weather import city_weather, location_weather


class WeatherResponse:
    def __init__(self, payload):
        self.payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    def raise_for_status(self):
        pass

    async def json(self):
        return self.payload


class WeatherHTTP:
    def __init__(self):
        self.requests = {}

    def get(self, url, *, params, **_options):
        method = url.rsplit("/", 1)[-1]
        self.requests[method] = params
        return WeatherResponse(
            {
                "reverse": {"address": {"city": "东城区", "ISO3166-2-lvl4": "CN-BJ"}},
                "search": {"results": [{"latitude": 39.91, "longitude": 116.4}]},
                "forecast": {"current": {"weather_code": 0, "temperature_2m": 18.4}},
            }[method]
        )


async def test_location_rounds_device_coordinates_and_resolves_the_city():
    http = WeatherHTTP()
    assert await location_weather(http, 39.90745, 116.39723) == {
        "AreaName": "北京",
        "Phenomena": "晴",
        "Temperature": "18",
    }
    assert http.requests["reverse"]["lat"] == http.requests["forecast"]["latitude"] == "39.91"
    assert http.requests["reverse"]["lon"] == http.requests["forecast"]["longitude"] == "116.40"


async def test_manual_city_uses_the_chosen_name_and_forecast():
    http = WeatherHTTP()
    assert await city_weather(http, "北京") == {
        "AreaName": "北京",
        "Phenomena": "晴",
        "Temperature": "18",
    }
    assert http.requests["search"]["name"] == "北京"
    assert "reverse" not in http.requests
