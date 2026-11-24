"""Weather by city, from Open-Meteo (free, no API key). The city is looked up
with Open-Meteo's geocoding search, then its current weather and the next few
days are fetched. "Paris, Texas" picks among places that share a name; without
a region the best-known one is used and the others are listed."""
from datetime import datetime

import httpx

from app import toolkit

GEOCODE = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST = "https://api.open-meteo.com/v1/forecast"
TIMEOUT = 10
DAYS = 4          # today and the next three, unless asked otherwise
MAX_DAYS = 7
CANDIDATES = 20   # places fetched per name, to find the region asked for

# WMO weather codes, as Open-Meteo reports them
CONDITIONS = {
    0: "clear sky", 1: "mostly clear", 2: "partly cloudy", 3: "overcast",
    45: "fog", 48: "freezing fog",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle",
    56: "light freezing drizzle", 57: "freezing drizzle",
    61: "light rain", 63: "rain", 65: "heavy rain",
    66: "light freezing rain", 67: "freezing rain",
    71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
    80: "light rain showers", 81: "rain showers", 82: "violent rain showers",
    85: "light snow showers", 86: "heavy snow showers",
    95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with heavy hail",
}
COMPASS = ("north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest")
COUNTRY_CODES = {  # what people say -> the code the search returns
    "usa": "us", "u.s.": "us", "u.s.a.": "us", "america": "us", "united states of america": "us",
    "uk": "gb", "u.k.": "gb", "britain": "gb", "great britain": "gb",
}


def _get(url, params) -> dict:
    reply = httpx.get(url, params=params, timeout=TIMEOUT)
    reply.raise_for_status()
    return reply.json()


def _search(name) -> list:
    found = _get(GEOCODE, {"name": name, "count": CANDIDATES, "language": "en", "format": "json"})
    return found.get("results") or []


def _label(place) -> str:
    parts = [place.get("name"), place.get("admin1"), place.get("country")]
    kept = []
    for part in parts:
        if part and part not in kept:  # "Singapore, Singapore" says nothing twice
            kept.append(part)
    return ", ".join(kept)


def _in_region(place, region) -> bool:
    """Is this place in the state, province or country the user named?"""
    want = [COUNTRY_CODES.get(word, word) for word in (w.strip().lower() for w in region.split(",")) if word]
    code = (place.get("country_code") or "").lower()
    names = [(place.get(k) or "").lower() for k in ("admin1", "admin2", "admin3", "country")]
    return all(word == code or any(word == n or (len(word) > 2 and word in n) for n in names) for word in want)


def _find(text):
    """(places matching, places with the name anywhere, the name, the region asked for)."""
    name, _, region = (part.strip() for part in text.partition(","))
    places = _search(name) if name else []
    if not places and not region:
        # "Paris Texas", said without a comma: try the last words as the region
        words = text.split()
        for cut in range(len(words) - 1, max(len(words) - 3, 0), -1):
            name, region = " ".join(words[:cut]), " ".join(words[cut:])
            places = _search(name)
            if any(_in_region(p, region) for p in places):
                break
        else:
            return [], [], text, ""
    matching = [p for p in places if _in_region(p, region)] if region else places
    return matching, places, name, region


def _temp(fahrenheit) -> str:
    return f"{round(fahrenheit)} F ({round((fahrenheit - 32) * 5 / 9)} C)"


def _speed(mph) -> str:
    return f"{round(mph)} mph ({round(mph * 1.609344)} km/h)"


def _sky(code) -> str:
    return CONDITIONS.get(code, "unknown conditions")


def _report(place, days) -> str:
    data = _get(FORECAST, {
        "latitude": place["latitude"], "longitude": place["longitude"],
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,"
                   "wind_speed_10m,wind_direction_10m,wind_gusts_10m",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                 "precipitation_probability_max,wind_speed_10m_max",
        "temperature_unit": "fahrenheit", "wind_speed_unit": "mph",
        "timezone": "auto", "forecast_days": days,
    })
    now, daily = data["current"], data["daily"]
    local = datetime.fromisoformat(now["time"])
    wind = f"Wind {_speed(now['wind_speed_10m'])}"
    if now["wind_speed_10m"] >= 1:
        wind += f" from the {COMPASS[round(now['wind_direction_10m'] / 45) % 8]}"
    if (now.get("wind_gusts_10m") or 0) >= now["wind_speed_10m"] + 10:
        wind += f", gusting to {_speed(now['wind_gusts_10m'])}"
    lines = [
        f"Weather for {_label(place)} (local time there: {local.strftime('%A %I:%M %p').replace(' 0', ' ')})",
        f"Now: {_temp(now['temperature_2m'])}, feels like {_temp(now['apparent_temperature'])}, "
        f"{_sky(now['weather_code'])}. {wind}. Humidity {round(now['relative_humidity_2m'])}%.",
    ]
    for i, day in enumerate(daily["time"]):
        name = {0: "Today", 1: "Tomorrow"}.get(i) or datetime.fromisoformat(day).strftime("%A")
        line = (
            f"{name}: {_sky(daily['weather_code'][i])}, high {_temp(daily['temperature_2m_max'][i])}, "
            f"low {_temp(daily['temperature_2m_min'][i])}"
        )
        chance = daily["precipitation_probability_max"][i]
        if chance is not None:
            line += f", {round(chance)}% chance of rain or snow"
        lines.append(f"{line}, wind up to {_speed(daily['wind_speed_10m_max'][i])}.")
    return "\n".join(lines)


@toolkit.tool(
    "get_weather",
    "Look up the weather in a city: what it is like right now (temperature, "
    "conditions, wind) and the forecast for the next few days.",
    {
        "city": ("string", "The city, with its state, province or country after a comma when the user gave one or the name is a common one: 'Austin', 'Paris, Texas', 'Springfield, Illinois', 'Cambridge, United Kingdom'. Spell the region out rather than abbreviating it"),
        "days": ("integer", f"Optional. Days of forecast including today, 1 to {MAX_DAYS}. {DAYS} by default"),
    },
    required=["city"],
    approval="safe",
    keywords=["weather", "forecast", "raining", "snowing"],
    guide="When the user asks about the weather, the temperature or the forecast "
    "in a place, look it up with get_weather instead of guessing. Give the gist "
    "in a sentence or two: how it is now, and what is coming if they asked or it "
    "is worth a warning. Round the numbers and use one unit, Fahrenheit and mph "
    "unless they use Celsius; never read out the whole report. Say which place "
    "you looked up when its region is in doubt, and when the tool says the city "
    "was not found, tell them so and ask which place they mean.",
)
def get_weather(args, ctx):
    text = " ".join(str(args.get("city") or "").split())
    if not text:
        return "Error: give the name of a city."
    try:
        days = min(max(int(args.get("days") or DAYS), 1), MAX_DAYS)
    except (TypeError, ValueError):
        days = DAYS
    try:
        matching, places, name, region = _find(text)
        if not places:
            return (
                f"No city called '{text}' was found. Check the spelling, or give the "
                "city name with its state or country after a comma."
            )
        if not matching:
            seen = "; ".join(dict.fromkeys(_label(p) for p in places[:6]))
            return (
                f"No city called '{name}' was found in '{region}'. Places with that name: "
                f"{seen}. Ask the user which one they mean."
            )
        place = matching[0]
        report = _report(place, days)
    except httpx.HTTPError as e:
        return f"Error: the weather service could not be reached ({type(e).__name__}). Nothing was looked up."
    others = list(dict.fromkeys(_label(p) for p in matching[1:]))
    others = [o for o in others if o != _label(place)][:4]
    if others and not region:
        report += (
            f"\nOther places called {place.get('name')}: {'; '.join(others)}. "
            "This report is for the first one; name the region to get another."
        )
    return report
