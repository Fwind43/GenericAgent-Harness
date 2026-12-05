"""Current conditions and forecast from Open-Meteo, using a user-supplied place."""
import json
from urllib.parse import urlencode
from urllib.request import urlopen


SCHEMA = {"type": "function", "function": {
    "name": "manager_weather",
    "description": "Look up current weather and a daily forecast for a city with Open-Meteo. Ask for the city if missing. Results use local time, Celsius, precipitation probability (%) and WMO weather codes.",
    "parameters": {"type": "object", "properties": {
        "city": {"type": "string", "description": "City name alone in the user's language, e.g. 上海 or London"},
        "country_code": {"type": "string", "description": "Optional two-letter ISO country code when known"},
        "days": {"type": "integer", "minimum": 1, "maximum": 16, "description": "Days including today, default 3"},
    }, "required": ["city"]},
}}


def get_json(endpoint, params):
    with urlopen(endpoint + "?" + urlencode(params), timeout=10) as response:
        return json.load(response)


def lookup(city, country_code="", days=3):
    city = city.strip()
    if not city or len(city) > 160:
        raise ValueError("Please supply a city name")
    if type(days) is not int or not 1 <= days <= 16:
        raise ValueError("Choose a forecast length from 1 to 16 days")
    params = {"name": city, "count": 1, "language": "zh" if any('\u4e00' <= c <= '\u9fff' for c in city) else "en"}
    if country_code:
        params["countryCode"] = country_code.strip().upper()
    geocoder = "https://geocoding-api.open-meteo.com/v1/search"
    places = get_json(geocoder, params).get("results")
    if not places and city.endswith("市") and len(city) > 1:
        places = get_json(geocoder, {**params, "name": city[:-1]}).get("results")
    if not places:
        return {"error": "Place not found. Ask for the nearest city or another spelling."}
    place = places[0]
    forecast = get_json("https://api.open-meteo.com/v1/forecast", {
        "latitude": place["latitude"], "longitude": place["longitude"], "timezone": "auto", "forecast_days": days,
        "current": "temperature_2m,apparent_temperature,weather_code",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
    })
    return {"place": {k: place.get(k) for k in ("name", "admin1", "country")}, "source": "https://open-meteo.com/",
            "timezone": forecast["timezone"], "current": forecast["current"], "daily": forecast["daily"]}
