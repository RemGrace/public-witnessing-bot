"""Прогноз погоди для годин стенду (Open-Meteo: безкоштовно, без ключа).

Бот лише показує прогноз і не просить шукати людей на годину, коли за прогнозом дощ чи спека.
Виходити чи ні - кожен вирішує сам. Перевірка: python weather.py
"""
import json
import logging
import time
import urllib.parse
import urllib.request

RAIN_MM = 0.5      # опади за годину, мм
RAIN_PROB = 60     # імовірність опадів, %
HEAT_C = 33        # температура «як відчувається», °C

log = logging.getLogger("weather")
_cache = {"at": 0.0, "hours": {}}


def fetch(where: str, tz: str) -> dict:
    """"lat,lon" -> {"2026-12-06T15:00": (мм, %, °C)} на 3 дні; кеш 30 хв, при збої - останній відомий."""
    if not where:
        return {}
    if time.time() - _cache["at"] < 1800:
        return _cache["hours"]
    lat, lon = where.split(",")
    url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(dict(
        latitude=lat.strip(), longitude=lon.strip(), timezone=tz, forecast_days=3,
        hourly="precipitation,precipitation_probability,apparent_temperature"))
    try:
        # ponytail: синхронний запит у циклі бота, раз на 30 хв до 5 с; у потік, якщо заважатиме
        with urllib.request.urlopen(url, timeout=5) as r:
            h = json.load(r)["hourly"]
    except Exception as e:   # мережа чи формат - без прогнозу, бот працює як раніше
        log.info("Прогноз недоступний: %s", e)
        _cache["at"] = time.time() - 1500   # спробувати ще раз за 5 хв
        return _cache["hours"]
    _cache.update(at=time.time(), hours={t: v for t, *v in zip(
        h["time"], h["precipitation"], h["precipitation_probability"], h["apparent_temperature"])})
    return _cache["hours"]


def kind(hours: dict, d, start: str, end: str) -> str:
    """"rain", "heat" або "" для дати й години «14:00»-«15:00» за прогнозом."""
    h0, h1 = int(start[:2]), int(end[:2]) + (end[3:] != "00")
    found = ""
    for h in range(h0, h1):
        mm, prob, temp = hours.get(f"{d:%Y-%m-%d}T{h:02d}:00") or (None, None, None)
        if (mm or 0) >= RAIN_MM or (prob or 0) >= RAIN_PROB:
            return "rain"
        if (temp or 0) >= HEAT_C:
            found = "heat"
    return found


if __name__ == "__main__":
    from datetime import date
    d = date(2026, 12, 6)
    hrs = {"2026-12-06T14:00": (0.0, 10, 5.0), "2026-12-06T15:00": (1.2, 40, 5.0),
           "2026-12-06T16:00": (0.0, 70, 5.0), "2026-12-06T17:00": (None, None, 35.0)}
    assert kind(hrs, d, "14:00", "15:00") == ""
    assert kind(hrs, d, "15:00", "16:00") == "rain"          # опади
    assert kind(hrs, d, "16:00", "17:00") == "rain"          # імовірність
    assert kind(hrs, d, "17:00", "18:00") == "heat"
    assert kind(hrs, d, "14:00", "16:00") == "rain"          # година з двох
    assert kind(hrs, d, "16:30", "17:30") == "rain"          # неповні години
    assert kind({}, d, "14:00", "15:00") == ""               # без прогнозу
    print("ok")
