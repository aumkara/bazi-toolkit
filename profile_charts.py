#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Шаг 2 профиля: проверка движков и комплект JSON в новой закрытой папке.

profile_charts.py ДАТА ВРЕМЯ ПОЛ ГОРОД --scratch ПАПКА [--offset UTC]
    [--as-of ДАТА] [--dasha-as-of МОМЕНТ] [--span МИНУТЫ] [--years ГОДЫ]
    [--second ДАТА ВРЕМЯ ПОЛ ГОРОД [--second-offset UTC]]

ПАПКА — существующий абсолютный путь. В stdout только путь к готовому комплекту.
Для пары — по три карты с префиксами A_ и B_, без окна и ретро.
"""
import os
import shutil
import sys
import tempfile
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path

import bazi
import cli_errors
import gene_keys
import geo
import hd
import jyotish
import retro_signals
import tibetan
import time_window
import verify_all
from chart_input import birth_meta, checked_offset, format_offset, parse_date, parse_offset, parse_wall, wall_to_utc
from cli_errors import InputError
from json_contract import emit


def _person(fields, offset, *, pair):
    day, clock, gender, city = fields
    wall = parse_wall(day, clock)
    last_year = 3001 if pair else 2999  # для окна нужен запас на краях сетки
    if not 2 <= wall.year <= last_year:
        raise InputError(f"год рождения вне диапазона 2…{last_year}")
    if gender not in bazi.GENDERS:
        raise InputError("укажи пол М или Ж")
    if not city.strip():
        raise InputError("нужен город рождения")
    return wall, bazi.GENDERS[gender], city, parse_offset(offset) if offset is not None else None


@cli_errors.parser
def parse_args(args):
    if len(args) < 4:
        raise InputError("нужны дата, время, пол, город и --scratch ПАПКА")
    options = {}
    i = 4
    while i < len(args):
        key = args[i]
        if key not in ("--offset", "--scratch", "--as-of", "--dasha-as-of", "--span",
                       "--years", "--second", "--second-offset") or key in options:
            raise InputError(f"неизвестный или повторный аргумент: {key}")
        count = 4 if key == "--second" else 1
        values = args[i + 1:i + 1 + count]
        if len(values) != count or any(v.startswith("--") for v in values):
            raise InputError(f"не хватает значений после {key}")
        options[key] = values if count > 1 else values[0]
        i += count + 1

    scratch = Path(options.get("--scratch", ""))
    if not scratch.is_absolute() or not scratch.is_dir() or str(scratch).splitlines() != [str(scratch)]:
        raise InputError("--scratch: нужен абсолютный путь к существующей папке")
    pair = "--second" in options
    if not pair and "--second-offset" in options:
        raise InputError("--second-offset требует --second")
    if pair and ("--span" in options or "--years" in options):
        raise InputError("--span и --years применяются только к одиночному профилю")
    people = [_person(args[:4], options.get("--offset"), pair=pair)]
    if pair:
        people.append(_person(options["--second"], options.get("--second-offset"), pair=True))

    span, years = int(options.get("--span", "120")), int(options.get("--years", "15"))
    if not 10 <= span <= 360 or not 1 <= years <= 100:
        raise InputError("допустимы --span 10…360 и --years 1…100")
    # Как в отдельных CLI: календарь по местной дате машины, даша по точному UTC.
    # Один снимок времени на весь запуск, в том числе для обоих участников пары.
    moment = datetime.now(timezone.utc)
    day = moment.astimezone().date()
    if "--as-of" in options:
        day = parse_date(options["--as-of"])
        if day.year > 3003:
            raise InputError("--as-of: Личунь доступен до 3003 года включительно")
        moment = datetime.combine(day, datetime.min.time(), timezone.utc)
    if "--dasha-as-of" in options:
        try:
            moment = jyotish.parse_as_of(options["--dasha-as-of"])
        except (ValueError, OverflowError) as exc:
            raise InputError("--dasha-as-of: нужна дата или момент ISO 8601") from exc
    return scratch, people, day, moment, span, years


def _charts(person, day, moment, span, years, *, pair):
    wall, gender, city, expected = person
    try:
        lat, lon = map(float, geo.resolve(city))
    except LookupError as exc:
        raise InputError(str(exc)) from exc
    # Ба Цзы разрешает исторический пояс, включая выбор при повторе часа.
    # У других карт должны остаться исходные настенные часы и тот же пояс.
    b = bazi.chart_at_place(*wall.timetuple()[:5], gender, expected, city=city, as_of=day)
    offset = checked_offset(b["input"]["utc_offset"])
    if expected is not None and offset != expected:
        raise InputError(f"смещение не совпадает с историческим поясом города: UTC{format_offset(offset)}")
    utc = wall_to_utc(wall, offset)
    birth = wall.date().isoformat()
    meta = birth_meta(birth, wall.strftime("%H:%M"), offset)
    j = jyotish.build_chart(utc, lat, lon, as_of=moment, meta=meta)
    charts = {"bazi": b, "jyotish": j, "hd": hd.build_chart(utc, meta)}
    if not pair:
        charts.update(
            retro_signals=retro_signals.build_signals(b, j, years=years, as_of=day),
            gene_keys=gene_keys.build_profile(utc, meta),
            tibetan=tibetan.build_profile(wall.date(), {"birth": birth}, forecast_date=day),
            time_window=time_window.build_window(wall, lat, lon, offset, span),
        )
    return charts


def _private_file(path, flags):
    # При переносе из закрытой папки права на чтение остаются только у владельца.
    return os.open(path, flags, 0o600)


def run(scratch, people, day, moment, span, years):
    verify_all.require_pass()
    pair = len(people) == 2
    prefixes = ("A_", "B_") if pair else ("",)
    results = [_charts(person, day, moment, span, years, pair=pair) for person in people]
    # До конца расчётов на диске нет даже первой карты. При сбое записи
    # убираем только что созданную папку, не затрагивая соседние прогоны.
    with ExitStack() as cleanup:
        folder = Path(tempfile.mkdtemp(prefix="compat-" if pair else "profile3-", dir=scratch))
        cleanup.callback(shutil.rmtree, folder)
        for prefix, charts in zip(prefixes, results, strict=True):
            for name, chart in charts.items():
                with open(folder / f"{prefix}{name}.json", "x", encoding="utf-8", opener=_private_file) as out:
                    emit(name, chart, file=out)
        print(folder, flush=True)
        cleanup.pop_all()


def main():
    if sys.argv[1:] in (["--help"], ["-h"]):
        print(__doc__)
        return
    run(*parse_args(sys.argv[1:]))


if __name__ == "__main__":
    cli_errors.run(main)
