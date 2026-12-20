# SPDX-License-Identifier: AGPL-3.0-or-later
"""Общий разбор дат, часов и поясов калькуляторов. Ошибки ввода — до вызова движка."""
import re
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from cli_errors import InputError, parser
from json_contract import SchemaError, check_header


@parser
def parse_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise InputError("нужна дата ГГГГ-ММ-ДД")
    return date.fromisoformat(value)


@parser
def parse_clock(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{2}:[0-9]{2}", value):
        raise InputError("нужно время ЧЧ:ММ")
    return time.fromisoformat(value)


def parse_offset(value):
    # «+-5» встречается в старых командах с подстановкой +$OFFSET.
    raw = value.upper().removeprefix("UTC").replace("−", "-")
    if raw.startswith("+-"):
        raw = raw[1:]
    if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", raw):
        raise InputError("смещение UTC: нужно число часов, например +3, -5 или +5.5")
    return checked_offset(float(raw))


def checked_offset(off):
    if type(off) not in (int, float) or not -12 <= off <= 14:
        raise InputError("смещение вне диапазона UTC−12…UTC+14")
    return int(off) if int(off) == off else off


def format_offset(off):
    """Запись для CLI и birth_local без потери цифр при :g и без экспоненты."""
    return format(Decimal(str(checked_offset(off))), "+f")


def coordinates(lat, lon):
    if type(lat) not in (int, float) or not -90 < lat < 90:
        raise InputError("широта должна быть строго между −90 и 90")
    if type(lon) not in (int, float) or not -180 <= lon <= 180:
        raise InputError("долгота должна быть от −180 до 180")
    return lat, lon


@parser
def birth_utc(day, clock, args):
    """Момент UTC и исходное смещение для CLI Джйотиш, ДЧ и Генных Ключей."""
    offsets = [a for a in args if a != "--json"]
    if len(offsets) != 1:
        raise InputError("нужно одно смещение UTC и, при необходимости, --json")
    off = parse_offset(offsets[0])
    local = datetime.combine(parse_date(day), parse_clock(clock), timezone(timedelta(hours=off)))
    if not 2 <= local.year <= 3001:
        raise InputError("год рождения вне диапазона эфемерид: 2…3001")
    return local.astimezone(timezone.utc), off


def match_birth(bazi, **cards):
    """Сверить CLI-карты одного человека по настенной минуте и смещению UTC."""
    def inputs(chart, name):
        try:
            check_header(chart, name)
        except SchemaError as exc:
            raise InputError(str(exc)) from exc
        if "error" in chart or not isinstance(chart.get("input"), dict):
            raise InputError(f"{name}: нужна карта с блоком input")
        return chart["input"]

    bi = inputs(bazi, "bazi")
    clock = bi.get("wall_time")
    if "wall_time" not in bi and not bi.get("city") and "solar_date" not in bi:
        clock = bi.get("time")
    try:
        wall = datetime.combine(parse_date(bi.get("date")), parse_clock(clock))
    except (ValueError, InputError) as exc:
        raise InputError("bazi: нужны настенные дата и время (wall_time для города)") from exc
    offset = checked_offset(bi.get("utc_offset"))
    for name, chart in cards.items():
        local = inputs(chart, name).get("birth_local")
        match = re.fullmatch(r"([0-9-]+ [0-9:]+) UTC([+-]?[0-9]+(?:\.[0-9]+)?)", local) if isinstance(local, str) else None
        if not match:
            raise InputError(f"{name}.input.birth_local: нужны настенные дата, время и смещение UTC")
        if match[1] != wall.isoformat(" ", timespec="minutes"):
            raise InputError(f"bazi и {name}: разные настенные дата или время")
        if abs(float(match[2]) - offset) >= 1e-9:
            raise InputError(f"bazi и {name}: разные UTC-смещения")
    return wall, offset
