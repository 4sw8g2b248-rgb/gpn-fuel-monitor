import os
import json
import ssl
import time
import http.cookiejar
import urllib.error
import urllib.request
import urllib.parse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from flask import Flask, jsonify, request


app = Flask(__name__)

BASE = "https://gpnbonus.ru"
PAGE = BASE + "/fuel/refuel-map"
STATIONS_API = BASE + "/api/stations/list"

TARGET_NUMBERS = {"62", "65", "66", "111"}
TARGET_CITY_TOKEN = "каменск"

TRACKED_FUELS = {
    "12": "АИ-95",
    "421": "G-95",
    "100032": "G-100",
}

REQUEST_TIMEOUT = 10
MAX_ATTEMPTS = 3
CHECK_DEADLINE_SECONDS = 75
SCAN_DEADLINE_SECONDS = 180
SCAN_WORKERS = 12

MAX_API_BASE = "https://platform-api2.max.ru"
MAX_BOT_TOKEN = os.environ.get("MAX_BOT_TOKEN", "").strip()
MAX_CHAT_ID = os.environ.get("MAX_CHAT_ID", "").strip()
MAX_STATE_FILE = "/tmp/gpn_max_state.json"

LOCAL_TZ = ZoneInfo("Asia/Yekaterinburg")

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/152.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
    "X-Requested-With": "XMLHttpRequest",
}

# Дополнительный резервный фильтр по городам/населённым пунктам.
# Основной фильтр ищет слово "свердлов" во всех полях карточки АЗС.
SVERDLOVSK_CITY_TOKENS = {
    "екатеринбург",
    "каменск-уральский",
    "нижний тагил",
    "первоуральск",
    "свободный",
    "среднеуральск",
    "верхняя пышма",
    "березовский",
    "берёзовский",
    "арамиль",
    "сысерть",
    "полевской",
    "ревда",
    "дегтярск",
    "красноуфимск",
    "арти",
    "ачит",
    "бисерть",
    "михайловск",
    "нижние серги",
    "верхние серги",
    "шаля",
    "староуткинск",
    "сухой лог",
    "богданович",
    "асбест",
    "заречный",
    "рефтинский",
    "белоярский",
    "камышлов",
    "талица",
    "пышма",
    "тугулым",
    "реж",
    "артемовский",
    "артёмовский",
    "ирбит",
    "туринск",
    "таВДА".lower(),
    "байкалово",
    "табoры".replace("o", "о"),
    "табoры".lower().replace("o", "о"),
    "табoры".replace("o", "о"),
    "таборы",
    "туринская слобода",
    "невьянск",
    "кировград",
    "верхний тагил",
    "кушва",
    "верхняя тура",
    "нижняя тура",
    "качканар",
    "красноуральск",
    "верхняя салда",
    "нижняя салда",
    "новоуральск",
    "лесной",
    "североуральск",
    "краснотурьинск",
    "карпинск",
    "волчанск",
    "серов",
    "верхотурье",
    "новая ляля",
    "ивдель",
    "пелым",
    "алапаевск",
    "махнёво",
    "махнево",
    "малышева",
}


def normalize_station_number(value):
    raw = str(value or "").strip()
    normalized = raw.lstrip("0")
    return normalized or "0"


def make_opener():
    cookies = http.cookiejar.CookieJar()
    return urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(cookies)
    )


def sleep_before_retry(attempt):
    if attempt < MAX_ATTEMPTS:
        time.sleep(min(1.5 * attempt, 3))


def safe_error_text(error):
    message = str(error)
    if hasattr(error, "reason") and error.reason:
        message = f"{message}; reason={error.reason}"
    return message[:500]


def prime_session(opener, deadline):
    last_error = None

    for attempt in range(1, MAX_ATTEMPTS + 1):
        if time.monotonic() >= deadline:
            raise TimeoutError(
                "Общий лимит времени проверки исчерпан "
                "до установления сессии с GPN"
            )

        req = urllib.request.Request(
            PAGE,
            headers={
                **DEFAULT_HEADERS,
                "Accept": (
                    "text/html,application/xhtml+xml,"
                    "application/xml;q=0.9,*/*;q=0.8"
                ),
            },
            method="GET",
        )

        try:
            remaining = max(
                1,
                min(
                    REQUEST_TIMEOUT,
                    int(deadline - time.monotonic()),
                ),
            )
            with opener.open(req, timeout=remaining) as response:
                response.read(200000)
            return {"ok": True, "attempts": attempt}
        except Exception as error:
            last_error = error
            sleep_before_retry(attempt)

    raise RuntimeError(
        "Не удалось открыть страницу GPN после "
        f"{MAX_ATTEMPTS} попыток: {safe_error_text(last_error)}"
    )


def post_json(opener, url, payload, deadline):
    last_error = None

    for attempt in range(1, MAX_ATTEMPTS + 1):
        if time.monotonic() >= deadline:
            raise TimeoutError("Общий лимит времени проверки исчерпан")

        body = json.dumps(payload or {}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                **DEFAULT_HEADERS,
                "Content-Type": "application/json",
                "Referer": PAGE,
                "Origin": BASE,
            },
            method="POST",
        )

        try:
            remaining = max(
                1,
                min(
                    REQUEST_TIMEOUT,
                    int(deadline - time.monotonic()),
                ),
            )
            with opener.open(req, timeout=remaining) as response:
                raw = response.read().decode("utf-8", errors="replace")
            return {
                "ok": True,
                "attempts": attempt,
                "data": json.loads(raw),
            }
        except Exception as error:
            last_error = error
            sleep_before_retry(attempt)

    return {
        "ok": False,
        "attempts": MAX_ATTEMPTS,
        "error": type(last_error).__name__,
        "message": safe_error_text(last_error),
        "data": None,
    }


def iter_fuel_records(node):
    if isinstance(node, dict):
        product = node.get("product")
        rest = node.get("rest")

        if isinstance(product, dict) and isinstance(rest, dict):
            yield node

        for value in node.values():
            yield from iter_fuel_records(value)

    elif isinstance(node, list):
        for item in node:
            yield from iter_fuel_records(item)


def fuel_record_id(record):
    product = record.get("product") or {}
    candidates = [
        record.get("id"),
        record.get("oilProductId"),
        record.get("oil_product_id"),
        product.get("emisId"),
        product.get("id"),
        product.get("productId"),
    ]

    for value in candidates:
        if value is not None:
            return str(value)
    return ""


def fuel_display_name(record):
    product = record.get("product") or {}
    for key in (
        "name",
        "title",
        "productName",
        "shortName",
        "displayName",
    ):
        value = product.get(key)
        if value:
            return str(value)

    record_id = fuel_record_id(record)
    return TRACKED_FUELS.get(record_id, f"ID {record_id or '?'}")


def delivery_is_positive(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0

    text = str(value or "").strip().lower()
    negative_values = {
        "",
        "0",
        "no",
        "false",
        "none",
        "null",
        "off",
        "нет",
        "n",
    }
    return text not in negative_values


def build_fuel_status(record):
    if record is None:
        return {
            "status": "НЕ ПРОДАЁТСЯ / НЕТ ДАННЫХ",
            "available": False,
            "in_transit": False,
            "delivery_raw": None,
            "since": None,
            "price": None,
            "currency": None,
        }

    rest = record.get("rest") or {}
    price_block = record.get("price") or {}

    available = bool(rest.get("avail"))
    delivery_raw = rest.get("delivery")
    in_transit = delivery_is_positive(delivery_raw)

    if available:
        status = "ЕСТЬ"
    elif in_transit:
        status = "В ПУТИ"
    else:
        status = "НЕТ"

    return {
        "status": status,
        "available": available,
        "in_transit": in_transit,
        "delivery_raw": delivery_raw,
        "since": rest.get("since"),
        "price": price_block.get("price"),
        "currency": price_block.get("currency"),
    }


def find_target_stations(stations):
    result = []

    for station in stations:
        number = normalize_station_number(station.get("PNPONumber"))
        city = str(station.get("city") or "")
        address = str(station.get("address") or "")
        name = str(station.get("name") or "")
        haystack = f"{city} {address} {name}".lower()

        if number in TARGET_NUMBERS and TARGET_CITY_TOKEN in haystack:
            result.append(station)

    return result


def blank_fuels(status):
    return {
        fuel_name: {
            "status": status,
            "available": False,
            "in_transit": False,
            "delivery_raw": None,
            "since": None,
            "price": None,
            "currency": None,
        }
        for fuel_name in TRACKED_FUELS.values()
    }


def check_station(opener, station, deadline):
    number = normalize_station_number(station.get("PNPONumber"))
    gpnazsid = station.get("GPNAZSID")

    result = {
        "number": number.zfill(3),
        "gpnazsid": gpnazsid,
        "name": station.get("name"),
        "city": station.get("city"),
        "address": station.get("address"),
        "open": station.get("open"),
        "fuels": {},
    }

    if not gpnazsid:
        result["error"] = "У АЗС отсутствует GPNAZSID"
        result["fuels"] = blank_fuels("ОШИБКА")
        return result

    response = post_json(
        opener,
        f"{BASE}/api/stations/{gpnazsid}",
        {},
        deadline,
    )
    result["api_attempts"] = response["attempts"]

    if not response["ok"]:
        result["error"] = f'{response["error"]}: {response["message"]}'
        result["fuels"] = blank_fuels("ОШИБКА")
        return result

    records = {}
    for record in iter_fuel_records(response["data"]):
        record_id = fuel_record_id(record)
        if record_id and record_id not in records:
            records[record_id] = record

    for fuel_id, fuel_name in TRACKED_FUELS.items():
        result["fuels"][fuel_name] = build_fuel_status(records.get(fuel_id))

    return result


def run_check():
    started = time.monotonic()
    deadline = started + CHECK_DEADLINE_SECONDS
    opener = make_opener()
    prime_info = prime_session(opener, deadline)

    station_list_response = post_json(
        opener,
        STATIONS_API,
        {},
        deadline,
    )

    if not station_list_response["ok"]:
        return {
            "ok": False,
            "stage": "stations_list",
            "error": station_list_response["error"],
            "message": station_list_response["message"],
            "attempts": station_list_response["attempts"],
            "elapsed_seconds": round(time.monotonic() - started, 2),
        }

    all_stations = station_list_response["data"].get("stations", [])
    targets = find_target_stations(all_stations)
    checked = []

    with ThreadPoolExecutor(max_workers=4) as executor:
        future_map = {
            executor.submit(check_station, opener, station, deadline): station
            for station in targets
        }

        for future in as_completed(future_map):
            try:
                checked.append(future.result())
            except Exception as error:
                station = future_map[future]
                number = normalize_station_number(station.get("PNPONumber"))
                checked.append(
                    {
                        "number": number.zfill(3),
                        "gpnazsid": station.get("GPNAZSID"),
                        "name": station.get("name"),
                        "city": station.get("city"),
                        "address": station.get("address"),
                        "open": station.get("open"),
                        "error": f"{type(error).__name__}: {error}",
                        "fuels": blank_fuels("ОШИБКА"),
                    }
                )

    checked.sort(key=lambda item: item["number"])
    alerts = []

    for station in checked:
        for fuel_name, fuel in station["fuels"].items():
            if fuel.get("status") == "В ПУТИ":
                alerts.append(
                    {
                        "station": station["number"],
                        "address": station.get("address"),
                        "fuel": fuel_name,
                        "status": "В ПУТИ",
                        "delivery_raw": fuel.get("delivery_raw"),
                        "since": fuel.get("since"),
                    }
                )

    found_numbers = {
        item["number"].lstrip("0") or "0"
        for item in checked
    }
    missing = sorted(
        TARGET_NUMBERS - found_numbers,
        key=lambda x: int(x),
    )

    return {
        "ok": True,
        "checked_at_utc": datetime.now(timezone.utc).isoformat(),
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "request_timeout_seconds": REQUEST_TIMEOUT,
        "max_attempts": MAX_ATTEMPTS,
        "session_attempts": prime_info["attempts"],
        "stations_list_attempts": station_list_response["attempts"],
        "total_stations_received": len(all_stations),
        "target_stations_found": len(checked),
        "missing_target_numbers": [number.zfill(3) for number in missing],
        "alerts": alerts,
        "stations": checked,
    }


# -----------------------
# Диагностика Свердловской области
# -----------------------

def collect_text_values(node):
    values = []
    if isinstance(node, dict):
        for value in node.values():
            values.extend(collect_text_values(value))
    elif isinstance(node, list):
        for item in node:
            values.extend(collect_text_values(item))
    elif isinstance(node, str):
        values.append(node)
    return values


def normalize_region_id(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def find_sverdlovsk_region_ids(stations_data):
    """Find Sverdlovsk Oblast IDs only in the API's regions directory."""
    regions = stations_data.get("regions") or []
    matches = []
    ids = set()

    if not isinstance(regions, list):
        regions = []

    for region in regions:
        if not isinstance(region, dict):
            continue

        text = " ".join(collect_text_values(region)).lower()
        if "свердлов" not in text:
            continue

        region_id = None
        for key in (
            "id",
            "region_id",
            "regionId",
            "value",
        ):
            candidate = region.get(key)
            if candidate is not None and not isinstance(candidate, (dict, list)):
                region_id = normalize_region_id(candidate)
                if region_id:
                    break

        matches.append(
            {
                "region_id": region_id,
                "raw": region,
            }
        )

        if region_id:
            ids.add(region_id)

    return ids, matches, len(regions)


def exact_city_fallback(station):
    """Emergency fallback only if the API regions directory cannot be parsed."""
    city = str(station.get("city") or "").strip().lower()
    return city in SVERDLOVSK_CITY_TOKENS


def scan_station_delivery(opener, station, deadline):
    number = normalize_station_number(station.get("PNPONumber")).zfill(3)
    gpnazsid = station.get("GPNAZSID")

    base_result = {
        "number": number,
        "gpnazsid": gpnazsid,
        "station_id": station.get("id"),
        "region_id": station.get("region_id"),
        "name": station.get("name"),
        "city": station.get("city"),
        "address": station.get("address"),
        "latitude": station.get("latitude"),
        "longitude": station.get("longitude"),
        "open": station.get("open"),
        "fuel_records": 0,
        "delivery_key_present": 0,
        "delivery_values": {},
        "positive_delivery": [],
        "effective_in_transit": [],
    }

    if not gpnazsid:
        base_result["error"] = "У АЗС отсутствует GPNAZSID"
        return base_result

    response = post_json(
        opener,
        f"{BASE}/api/stations/{gpnazsid}",
        {},
        deadline,
    )
    base_result["api_attempts"] = response["attempts"]

    if not response["ok"]:
        base_result["error"] = f'{response["error"]}: {response["message"]}'
        return base_result

    seen = set()
    delivery_values = Counter()

    for record in iter_fuel_records(response["data"]):
        record_id = fuel_record_id(record)
        dedupe_key = (
            record_id,
            json.dumps(record.get("rest") or {}, sort_keys=True, ensure_ascii=False),
        )
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)

        base_result["fuel_records"] += 1
        rest = record.get("rest") or {}
        available = bool(rest.get("avail"))

        if "delivery" in rest:
            base_result["delivery_key_present"] += 1
            raw = rest.get("delivery")
            delivery_values[repr(raw)] += 1
        else:
            raw = None
            delivery_values["<KEY_ABSENT>"] += 1

        positive = delivery_is_positive(raw)
        effective = (not available) and positive

        if positive:
            item = {
                "fuel_id": record_id,
                "fuel": fuel_display_name(record),
                "available": available,
                "delivery_raw": raw,
                "since": rest.get("since"),
                "tracked_by_bot": record_id in TRACKED_FUELS,
            }
            base_result["positive_delivery"].append(item)

            if effective:
                base_result["effective_in_transit"].append(item)

    base_result["delivery_values"] = dict(delivery_values)
    return base_result


def run_sverdlovsk_scan():
    started = time.monotonic()
    deadline = started + SCAN_DEADLINE_SECONDS
    opener = make_opener()
    prime_info = prime_session(opener, deadline)

    station_list_response = post_json(
        opener,
        STATIONS_API,
        {},
        deadline,
    )

    if not station_list_response["ok"]:
        return {
            "ok": False,
            "stage": "stations_list",
            "error": station_list_response["error"],
            "message": station_list_response["message"],
        }

    stations_data = station_list_response["data"]
    all_stations = stations_data.get("stations", [])

    region_ids, region_matches, regions_received = find_sverdlovsk_region_ids(
        stations_data
    )

    candidates = []
    candidate_strategy = "region_id"

    if region_ids:
        for station in all_stations:
            station_region_id = normalize_region_id(station.get("region_id"))
            if station_region_id in region_ids:
                item = dict(station)
                item["_sverdlovsk_filter_method"] = "region_id"
                candidates.append(item)
    else:
        # Аварийный резерв: точное совпадение поля city, без поиска подстрок
        # по всей карточке АЗС. В итоговом JSON будет явно указано, что
        # сработал fallback, чтобы такой результат не принять за окончательный.
        candidate_strategy = "exact_city_fallback"
        for station in all_stations:
            if exact_city_fallback(station):
                item = dict(station)
                item["_sverdlovsk_filter_method"] = "exact_city_fallback"
                candidates.append(item)

    # Защита от случайных дублей в списке API.
    unique = {}
    for station in candidates:
        key = (
            station.get("id"),
            station.get("GPNAZSID"),
            str(station.get("PNPONumber") or "").strip(),
        )
        unique[key] = station
    candidates = list(unique.values())

    filter_methods = Counter(
        item.get("_sverdlovsk_filter_method")
        for item in candidates
    )

    selected_stations = sorted(
        [
            {
                "station_id": station.get("id"),
                "gpnazsid": station.get("GPNAZSID"),
                "number": normalize_station_number(
                    station.get("PNPONumber")
                ).zfill(3),
                "region_id": station.get("region_id"),
                "city": station.get("city"),
                "address": station.get("address"),
                "latitude": station.get("latitude"),
                "longitude": station.get("longitude"),
                "open": station.get("open"),
            }
            for station in candidates
        ],
        key=lambda item: (
            str(item.get("city") or ""),
            str(item.get("number") or ""),
        ),
    )

    checked = []
    timed_out = False

    with ThreadPoolExecutor(max_workers=SCAN_WORKERS) as executor:
        future_map = {
            executor.submit(
                scan_station_delivery,
                opener,
                station,
                deadline,
            ): station
            for station in candidates
        }

        try:
            for future in as_completed(
                future_map,
                timeout=max(1, int(deadline - time.monotonic())),
            ):
                station = future_map[future]
                try:
                    result = future.result()
                except Exception as error:
                    result = {
                        "number": normalize_station_number(
                            station.get("PNPONumber")
                        ).zfill(3),
                        "gpnazsid": station.get("GPNAZSID"),
                        "station_id": station.get("id"),
                        "region_id": station.get("region_id"),
                        "name": station.get("name"),
                        "city": station.get("city"),
                        "address": station.get("address"),
                        "latitude": station.get("latitude"),
                        "longitude": station.get("longitude"),
                        "error": f"{type(error).__name__}: {error}",
                        "fuel_records": 0,
                        "delivery_key_present": 0,
                        "delivery_values": {},
                        "positive_delivery": [],
                        "effective_in_transit": [],
                    }

                result["region_filter"] = station.get(
                    "_sverdlovsk_filter_method"
                )
                checked.append(result)
        except TimeoutError:
            timed_out = True

    checked.sort(
        key=lambda item: (
            str(item.get("city") or ""),
            str(item.get("number") or ""),
        )
    )

    total_fuel_records = sum(item.get("fuel_records", 0) for item in checked)
    delivery_key_present = sum(
        item.get("delivery_key_present", 0)
        for item in checked
    )

    delivery_values = Counter()
    positive_records = []
    effective_records = []
    tracked_effective_records = []
    errors = []

    for station in checked:
        for key, count in (station.get("delivery_values") or {}).items():
            delivery_values[key] += count

        if station.get("error"):
            errors.append(
                {
                    "number": station.get("number"),
                    "city": station.get("city"),
                    "address": station.get("address"),
                    "error": station.get("error"),
                }
            )

        for fuel in station.get("positive_delivery") or []:
            positive_records.append(
                {
                    "station": station.get("number"),
                    "city": station.get("city"),
                    "address": station.get("address"),
                    **fuel,
                }
            )

        for fuel in station.get("effective_in_transit") or []:
            item = {
                "station": station.get("number"),
                "city": station.get("city"),
                "address": station.get("address"),
                **fuel,
            }
            effective_records.append(item)
            if fuel.get("tracked_by_bot"):
                tracked_effective_records.append(item)

    if candidate_strategy != "region_id":
        conclusion = (
            "Справочник regions не позволил определить region_id Свердловской области. "
            "Проверка выполнена по резервному точному списку городов и не должна "
            "считаться окончательной до выяснения структуры regions."
        )
    elif not candidates:
        conclusion = (
            "region_id Свердловской области найден, но АЗС с этим region_id не найдено. "
            "Нужно проверить изменение структуры списка stations."
        )
    elif effective_records:
        conclusion = (
            "Статус В ПУТИ в API Газпромнефти существует: найдены записи, где "
            "топливо отсутствует, но delivery имеет положительное значение."
        )
    elif positive_records:
        conclusion = (
            "Положительные значения delivery найдены, но не в сочетании, которое "
            "текущий бот считает статусом В ПУТИ. Нужно сравнить новую логику сайта "
            "с логикой бота."
        )
    elif delivery_key_present == 0 and total_fuel_records > 0:
        conclusion = (
            "Ключ delivery не найден ни в одной проверенной записи топлива. "
            "Это сильный признак, что API сайта изменили и текущая логика бота устарела."
        )
    else:
        conclusion = (
            "Все АЗС, отобранные по точному region_id Свердловской области, проверены. "
            "Ключ delivery в API присутствует, но положительных значений сейчас не найдено. "
            "Это не доказывает удаление статуса В ПУТИ, однако подтверждает, что в момент "
            "этого среза ни одна проверенная АЗС области не отдавала delivery как В ПУТИ."
        )

    cities = sorted(
        {
            str(item.get("city") or "").strip()
            for item in checked
            if str(item.get("city") or "").strip()
        }
    )

    return {
        "ok": True,
        "scan": "sverdlovsk_oblast_delivery_status_v2",
        "checked_at": datetime.now(LOCAL_TZ).strftime("%d.%m.%Y %H:%M:%S"),
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "timed_out": timed_out,
        "total_stations_received_from_gpn": len(all_stations),
        "regions_received_from_gpn": regions_received,
        "sverdlovsk_region_ids": sorted(region_ids),
        "sverdlovsk_region_matches": region_matches,
        "candidate_strategy": candidate_strategy,
        "sverdlovsk_candidates": len(candidates),
        "stations_checked": len(checked),
        "filter_methods": dict(filter_methods),
        "cities_checked": cities,
        "stations_selected": selected_stations,
        "fuel_records_checked": total_fuel_records,
        "delivery_key_present_records": delivery_key_present,
        "delivery_value_counts": dict(delivery_values),
        "positive_delivery_count": len(positive_records),
        "effective_in_transit_count": len(effective_records),
        "tracked_fuels_in_transit_count": len(tracked_effective_records),
        "positive_delivery_records": positive_records,
        "effective_in_transit_records": effective_records,
        "tracked_fuels_in_transit_records": tracked_effective_records,
        "errors_count": len(errors),
        "errors": errors[:100],
        "session_attempts": prime_info["attempts"],
        "conclusion": conclusion,
        "note": (
            "Диагностический маршрут ничего не отправляет в MAX и не меняет "
            "обычный мониторинг АЗС 062, 065, 066 и 111. Основной фильтр этой "
            "версии — точное совпадение station.region_id со Свердловской областью "
            "из справочника regions самого API GPN."
        ),
    }


# -----------------------
# MAX
# -----------------------

def max_is_configured():
    return bool(MAX_BOT_TOKEN and MAX_CHAT_ID)


def max_ssl_context():
    # Сохраняем ту же логику, которая уже работала в Yandex Cloud.
    return ssl._create_unverified_context()


def max_send_message(message):
    if not max_is_configured():
        return {
            "ok": False,
            "skipped": True,
            "reason": "MAX не настроен. Нужны MAX_BOT_TOKEN и MAX_CHAT_ID.",
        }

    query = urllib.parse.urlencode({"chat_id": MAX_CHAT_ID})
    url = MAX_API_BASE + "/messages?" + query
    body = json.dumps(
        {"text": message, "notify": True},
        ensure_ascii=False,
    ).encode("utf-8")

    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Authorization": MAX_BOT_TOKEN,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "gpn-fuel-monitor/2.0",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(
            req,
            timeout=15,
            context=max_ssl_context(),
        ) as response:
            raw = response.read().decode("utf-8", errors="replace")
            status_code = getattr(response, "status", 200)

        try:
            data = json.loads(raw)
        except Exception:
            data = {"raw": raw[:1000]}

        return {
            "ok": 200 <= status_code < 300,
            "status_code": status_code,
            "max_response": data,
        }

    except urllib.error.HTTPError as error:
        try:
            raw = error.read().decode("utf-8", errors="replace")
        except Exception:
            raw = ""
        return {
            "ok": False,
            "error": "HTTPError",
            "status_code": error.code,
            "message": str(error)[:500],
            "response_body": raw[:1000],
        }
    except Exception as error:
        return {
            "ok": False,
            "error": type(error).__name__,
            "message": str(error)[:500],
        }


def max_delete_subscription(webhook_url):
    """Remove the temporary MAX webhook subscription used to discover channel_id."""
    if not MAX_BOT_TOKEN:
        return {"ok": False, "reason": "MAX_BOT_TOKEN не задан"}

    query = urllib.parse.urlencode({"url": webhook_url})
    url = MAX_API_BASE + "/subscriptions?" + query
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": MAX_BOT_TOKEN,
            "Accept": "application/json",
            "User-Agent": "gpn-fuel-monitor/2.1",
        },
        method="DELETE",
    )

    try:
        with urllib.request.urlopen(
            req,
            timeout=15,
            context=max_ssl_context(),
        ) as response:
            raw = response.read().decode("utf-8", errors="replace")
            status_code = getattr(response, "status", 200)

        try:
            data = json.loads(raw)
        except Exception:
            data = {"raw": raw[:1000]}

        success = bool(data.get("success")) if isinstance(data, dict) else False
        return {
            "ok": 200 <= status_code < 300 and success,
            "status_code": status_code,
            "webhook_url": webhook_url,
            "max_response": data,
        }

    except urllib.error.HTTPError as error:
        try:
            raw = error.read().decode("utf-8", errors="replace")
        except Exception:
            raw = ""
        return {
            "ok": False,
            "error": "HTTPError",
            "status_code": error.code,
            "message": str(error)[:500],
            "response_body": raw[:1000],
            "webhook_url": webhook_url,
        }
    except Exception as error:
        return {
            "ok": False,
            "error": type(error).__name__,
            "message": str(error)[:500],
            "webhook_url": webhook_url,
        }


def load_max_state():
    try:
        with open(MAX_STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {"sent": {}}


def save_max_state(state):
    try:
        with open(MAX_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def alert_fingerprint(alert):
    return "|".join(
        [
            str(alert.get("station") or ""),
            str(alert.get("fuel") or ""),
            str(alert.get("since") or ""),
            str(alert.get("delivery_raw") or ""),
        ]
    )


def format_alert_message(alert):
    station = alert.get("station") or "?"
    address = alert.get("address") or "адрес не указан"
    fuel = alert.get("fuel") or "топливо"
    since = alert.get("since")

    lines = [
        "⛽ Топливо в пути",
        f"АЗС №{station} — {address}",
        f"{fuel} — В ПУТИ",
    ]
    if since:
        lines.append(f"Статус с: {since}")
    lines.append(
        "Проверено: " + datetime.now(LOCAL_TZ).strftime("%d.%m.%Y %H:%M")
    )
    return "\n".join(lines)


def send_new_max_alerts(check_result):
    alerts = check_result.get("alerts") or []

    if not max_is_configured():
        return {
            "configured": False,
            "sent_count": 0,
            "results": [],
            "reason": "MAX_BOT_TOKEN или MAX_CHAT_ID не заданы",
        }

    state = load_max_state()
    sent = state.get("sent") or {}
    active_fingerprints = set()
    results = []

    for alert in alerts:
        fingerprint = alert_fingerprint(alert)
        active_fingerprints.add(fingerprint)

        if fingerprint in sent:
            results.append(
                {
                    "fingerprint": fingerprint,
                    "sent": False,
                    "reason": "already_sent",
                }
            )
            continue

        response = max_send_message(format_alert_message(alert))

        if response.get("ok"):
            sent[fingerprint] = {
                "sent_at": datetime.now(timezone.utc).isoformat(),
                "alert": alert,
            }

        results.append(
            {
                "fingerprint": fingerprint,
                "sent": bool(response.get("ok")),
                "response": response,
            }
        )

    sent = {
        key: value
        for key, value in sent.items()
        if key in active_fingerprints
    }
    save_max_state({"sent": sent})

    return {
        "configured": True,
        "sent_count": sum(1 for item in results if item.get("sent")),
        "results": results,
        "note": (
            "Антидубликаты хранятся локально в /tmp. "
            "После холодного перезапуска контейнера возможен повтор одного уведомления."
        ),
    }


def run_check_and_notify():
    result = run_check()
    if result.get("ok"):
        result["max"] = send_new_max_alerts(result)
    return result


# -----------------------
# Flask routes
# -----------------------
@app.route("/", methods=["GET", "POST"])
def home():
    if request.method == "POST":
        try:
            return jsonify(run_check_and_notify())
        except Exception as error:
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": type(error).__name__,
                        "message": str(error),
                    }
                ),
                500,
            )

    return jsonify(
        {
            "ok": True,
            "service": "gpn-fuel-monitor",
            "mode": "direct-gpn-api-retry-max",
            "tracked_stations": ["062", "065", "066", "111"],
            "tracked_fuels": list(TRACKED_FUELS.values()),
            "request_timeout_seconds": REQUEST_TIMEOUT,
            "max_attempts": MAX_ATTEMPTS,
            "endpoints": [
                "/",
                "/check",
                "/probe",
                "/max-test",
                "/max-unsubscribe",
                "/scan-sverdlovsk",
            ],
            "timer_ready": True,
            "max_configured": max_is_configured(),
        }
    )


@app.route("/max-test")
def max_test():
    if not max_is_configured():
        return (
            jsonify(
                {
                    "ok": False,
                    "message": (
                        "MAX не настроен. Нужны MAX_BOT_TOKEN и MAX_CHAT_ID."
                    ),
                }
            ),
            400,
        )

    message = (
        "✅ Тест GPN Fuel Monitor\n"
        "MAX-уведомления подключены.\n"
        "АЗС: 062, 065, 066, 111\n"
        "Топливо: АИ-95, G-95, G-100\n"
        "Время: " + datetime.now(LOCAL_TZ).strftime("%d.%m.%Y %H:%M")
    )
    response = max_send_message(message)
    return jsonify({"ok": bool(response.get("ok")), "max": response})


@app.route("/max-unsubscribe")
def max_unsubscribe():
    webhook_url = "https://" + request.host + "/max-webhook"
    response = max_delete_subscription(webhook_url)
    return jsonify(response), (200 if response.get("ok") else 400)


@app.route("/check")
def check():
    try:
        return jsonify(run_check())
    except Exception as error:
        return (
            jsonify(
                {
                    "ok": False,
                    "error": type(error).__name__,
                    "message": str(error),
                }
            ),
            500,
        )


@app.route("/probe")
def probe():
    return check()


@app.route("/scan-sverdlovsk")
def scan_sverdlovsk():
    try:
        return jsonify(run_sverdlovsk_scan())
    except Exception as error:
        return (
            jsonify(
                {
                    "ok": False,
                    "error": type(error).__name__,
                    "message": str(error),
                }
            ),
            500,
        )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    app.run(host="0.0.0.0", port=port)
