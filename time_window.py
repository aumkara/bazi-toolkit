#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Tim
"""time_window.py — окно устойчивости показателей к минуте рождения.

time_window.py ГГГГ-ММ-ДД ЧЧ:ММ ШИРОТА ДОЛГОТА ОФФСЕТ [--span МИНУТ] [--json]
time_window.py --test
"""
import sys
from datetime import datetime, timedelta
from functools import lru_cache

import bazi  # ephemeris внутри обеспечивает общий бутстрап под .venv
import cli_errors
import ephem_core as ec
import hd
import jyotish
from chart_input import checked_offset, coordinates, parse_offset, parse_wall, wall_to_utc
from json_contract import emit
from timezones import true_solar_datetime


# Ключи уникальны и служат ссылками из limited_by_* на items.
ITEMS = (
    ("hd", "type", "Тип", "основа описания в Дизайне Человека"),
    ("hd", "authority", "Авторитет", "способ принятия решений в Дизайне Человека"),
    ("hd", "profile", "Профиль", "описание жизненной роли в Дизайне Человека"),
    ("jyotish", "lagna", "Знак Лагны", "восходящий знак"),
    ("jyotish", "moon_nakshatra", "Накшатра Луны", "лунный раздел карты"),
    ("bazi", "hour_pillar", "Часовой столп", "расчёт Ба Цзы по часу рождения"),
    ("bazi", "day_pillar", "Столп дня", "расчёт Ба Цзы по дню рождения"),
)
HONESTY_NOTE = (
    "Это сетка сдвигов времени рождения от указанной даты при том же месте и фиксированном "
    "UTC-смещении; через полночь дата меняется. Это не ректификация и не доказательство "
    "точности записанного времени. Шаг 5 минут может пропустить значение, которое менялось "
    "и вернулось внутри шага; найденная граница уточняется до целой минуты. "
    "Границы окна — последние проверенные целые минуты с базовыми показателями, "
    "а не точные секунды перехода. null означает отсутствие найденного перехода в пределах "
    "span_minutes, а не неограниченную устойчивость. Проверены только перечисленные показатели; "
    "линии, сферы, месячный и годовой столпы сюда не входят. Солнечная поправка Ба Цзы — "
    "из timezones.py, уравнение времени Swiss Ephemeris на каждый проверенный момент UTC."
)


def _solar(wall, lon, offset):
    return true_solar_datetime(wall.year, wall.month, wall.day, wall.hour, wall.minute,
                               lon, offset * 15)


def _bazi_values(wall, lon, offset):
    y, m, d, hour, _minute, _correction, _shift = _solar(wall, lon, offset)
    ds, db = bazi.day_pillar(y, m, d)
    hs, hb = bazi.hour_pillar(ds, hour)
    return {
        "hour_pillar": bazi.STEMS[hs] + bazi.BRANCHES[hb],
        "day_pillar": bazi.STEMS[ds] + bazi.BRANCHES[db],
    }


def _window(wall, items, span):
    out = {}
    for side, name, sign, edge in (("earlier", "before", -1, "from"),
                                   ("later", "after", 1, "to")):
        transitions = [i[side]["minutes"] for i in items if i[side] is not None]
        nearest = min(transitions) if transitions else None
        stable = nearest - 1 if nearest is not None else None
        limit = wall + timedelta(minutes=sign * (stable if stable is not None else span))
        out[edge] = limit.strftime("%H:%M")
        # Дата необходима для окна через полночь: одних ЧЧ:ММ недостаточно.
        out[edge + "_date"] = limit.date().isoformat()
        out["minutes_" + name] = stable
        out["limited_by_" + name] = [
            i["key"] for i in items if i[side] is not None and i[side]["minutes"] == nearest
        ]
    return out


def _summary(wall, window, span):
    labels = {key: plain for _system, key, _label, plain in ITEMS}

    def edge(name):
        date = window[name + "_date"]
        return (date + " " if date != wall.date().isoformat() else "") + window[name]

    changes = []
    for name, direction in (("before", "раньше"), ("after", "позже")):
        minutes = window["minutes_" + name]
        if minutes is None:
            changes.append(f"{direction} в пределах {span} минут изменений не найдено")
        else:
            what = ", ".join(labels[k] for k in window["limited_by_" + name])
            changes.append(f"при сдвиге на {minutes + 1} мин {direction} меняется: {what}")
    changes[0] = changes[0][0].upper() + changes[0][1:]
    return (f"В проверенной сетке профиль по выбранным показателям остаётся тем же "
            f"при времени рождения от {edge('from')} до {edge('to')}. "
            + "; ".join(changes) + ".")


def _validate(wall, lat, lon, offset, span):
    """Вызовы из Python тоже получают InputError до входа в движки."""
    if (not isinstance(wall, datetime) or wall.tzinfo is not None
            or wall.second or wall.microsecond):
        raise cli_errors.InputError("нужны местные дата и время с точностью до минуты, без пояса в дате")
    # Moshier в ephem_core работает до 3000 года; нужен запас для сетки и точки Дизайна.
    if not 2 <= wall.year <= 2999:
        raise cli_errors.InputError("год должен быть от 2 до 2999 (диапазон движков с запасом для сетки)")
    coordinates(lat, lon)
    checked_offset(offset)
    if isinstance(span, bool) or not isinstance(span, int) or not 10 <= span <= 360:
        raise cli_errors.InputError("--span должен быть целым числом от 10 до 360 минут")


def build_window(wall, lat, lon, offset, span=120):
    _validate(wall, lat, lon, offset, span)
    utc = wall_to_utc(wall, offset)  # смещение фиксировано для всего окна

    # Кеши живут в пределах одного окна. При уточнении границы считаем только
    # нужную систему, а для одновременных переходов используем один результат.
    @lru_cache(maxsize=None)
    def jd(shift):
        return ec.jd_ut(utc + timedelta(minutes=shift))

    @lru_cache(maxsize=None)
    def at(system, shift):
        if system == "hd":
            return hd.window_values(jd(shift), hd.DEFAULT_NODE)
        if system == "jyotish":
            return jyotish.window_values(jd(shift), lat, lon)
        if system == "bazi":
            return _bazi_values(wall + timedelta(minutes=shift), lon, offset)
        raise ValueError(f"неизвестная система: {system}")

    items = [dict(system=s, key=k, label_ru=label, value=at(s, 0)[k], earlier=None, later=None)
             for s, k, label, _plain in ITEMS]
    grid = list(range(5, span + 1, 5))
    if grid[-1] != span:
        grid.append(span)
    for side, sign in (("earlier", -1), ("later", 1)):
        previous = 0
        for step in grid:
            for item in items:
                system, key = item["system"], item["key"]
                if item[side] is not None or at(system, sign * step)[key] == item["value"]:
                    continue
                lo, hi = previous, step
                while hi - lo > 1:
                    mid = (lo + hi) // 2
                    if at(system, sign * mid)[key] == item["value"]:
                        lo = mid
                    else:
                        hi = mid
                moment = wall + timedelta(minutes=sign * hi)
                item[side] = {"minutes": hi, "value": at(system, sign * hi)[key],
                              "wall_time": moment.strftime("%H:%M"), "date": moment.date().isoformat()}
            previous = step
    stable = _window(wall, items, span)
    return {
        "input": {"date": wall.date().isoformat(), "time": wall.strftime("%H:%M"),
                  "latitude": lat, "longitude": lon, "utc_offset": offset, "span_minutes": span},
        "items": items,
        "stable_window": stable,
        "stable_window_core": _window(wall, [i for i in items if i["key"] != "moon_nakshatra"], span),
        "summary_ru": _summary(wall, stable, span),
        "precision_minutes": 1,
        "honesty_note": HONESTY_NOTE,
        "conventions": {"hd": hd.DEFAULT_NODE, "jyotish": jyotish.CONVENTIONS,
                        "bazi": bazi.conventions_now()},
    }


def parse_args(args):
    args = list(args)
    json_mode = "--json" in args
    if json_mode:
        args.remove("--json")
    span = 120
    try:
        if "--span" in args:
            pos = args.index("--span")
            span = int(args[pos + 1])
            del args[pos:pos + 2]
        if len(args) != 5:
            raise cli_errors.InputError(__doc__.splitlines()[2])
        date, time, lat, lon, offset = args
        wall = parse_wall(date, time)
        lat, lon = float(lat), float(lon)
        offset = parse_offset(offset)
    except (ValueError, IndexError, OverflowError) as exc:
        raise cli_errors.InputError("неверная дата, время, координаты, пояс или --span") from exc
    _validate(wall, lat, lon, offset, span)
    return wall, lat, lon, offset, span, json_mode


def _test():
    ok = True

    def chk(cond, label):
        nonlocal ok
        ok &= bool(cond)
        print(("  ✓ " if cond else "  ✗ ") + label)

    wall = datetime(1990, 5, 15, 14, 30)
    lat, lon, offset = 55.75, 37.62, 4

    @lru_cache(maxsize=None)
    def direct(shift):
        moment = wall + timedelta(minutes=shift)
        utc = wall_to_utc(moment, offset)
        h = hd.build_chart(utc)
        j = jyotish.build_chart(utc, lat, lon, as_of=utc)
        solar = _solar(moment, lon, offset)
        b = bazi.build_chart_data(*solar[:5], tz_off=offset, as_of=wall.date(), wall=moment.timetuple()[:5])
        return {"type": h["type"], "authority": h["authority"], "profile": h["profile"],
                "lagna": j["lagna"]["rashi"], "moon_nakshatra": j["moon_nakshatra"]["nakshatra"],
                "hour_pillar": b["pillars"]["hour"]["name"], "day_pillar": b["pillars"]["day"]["name"]}

    data = build_window(wall, lat, lon, offset)
    chk(all(i["value"] == direct(0)[i["key"]] for i in data["items"]),
        "база совпадает с полными картами трёх движков")
    count = 0
    for item in data["items"]:
        for side, sign in (("earlier", -1), ("later", 1)):
            event = item[side]
            if event is None:
                continue
            n, key = event["minutes"], item["key"]
            moment = wall + timedelta(minutes=sign * n)
            chk(direct(sign * (n - 1))[key] == item["value"]
                and direct(sign * n)[key] == event["value"] != item["value"]
                and event["date"] == moment.date().isoformat()
                and event["wall_time"] == moment.strftime("%H:%M"),
                f"{key}, {side}: на {n - 1} мин база, на {n} мин новое значение")
            count += 1
    solar = _solar(wall, lon, offset)
    warnings = bazi.boundary_warnings(*solar[:5], offset, wall=wall.timetuple()[:5])
    hour = next(i for i in data["items"] if i["key"] == "hour_pillar")
    # Предупреждение округляет солнечное время вниз: назад граница включена
    # в текущий час, поэтому новое значение появляется на следующей целой минуте.
    chk(any(w["pillar"] == "hour" and w["detail"].startswith("4 мин") for w in warnings)
        and hour["earlier"]["minutes"] == 5, "Ба Цзы: «4 мин до границы», смена назад на 5-й минуте")
    for field in ("stable_window", "stable_window_core"):
        selected = [i for i in data["items"] if field == "stable_window" or i["key"] != "moon_nakshatra"]
        for side, name, sign, edge in (("earlier", "before", -1, "from"), ("later", "after", 1, "to")):
            events = [i[side]["minutes"] for i in selected if i[side]]
            nearest = min(events) if events else None
            expected = nearest - 1 if nearest is not None else None
            bound = wall + timedelta(minutes=sign * (expected if expected is not None else 120))
            chk(data[field]["minutes_" + name] == expected
                and data[field]["limited_by_" + name] ==
                [i["key"] for i in selected if i[side] and i[side]["minutes"] == nearest]
                and data[field][edge] == bound.strftime("%H:%M")
                and data[field][edge + "_date"] == bound.date().isoformat(),
                f"{field}, {name}: минимум по показателям и последняя устойчивая минута")
    short = build_window(wall, lat, lon, offset, span=10)
    chk(all(s[side] == (i[side] if i[side] and i[side]["minutes"] <= 10 else None)
            for s, i in zip(short["items"], data["items"]) for side in ("earlier", "later")),
        "--span 10: дальние переходы дают null")
    clipped = build_window(wall, lat, lon, offset, span=51)
    chk(next(i for i in clipped["items"] if i["key"] == "lagna")["later"]["minutes"] == 51,
        "последний неполный шаг сетки: переход ровно на краю --span")
    # Сдвигаем ту же фикстуру: солнечная и настенная полночь — разные события.
    shifted = wall + timedelta(hours=9)
    midnight = build_window(shifted, lat, lon, offset)
    day = next(i for i in midnight["items"] if i["key"] == "day_pillar")
    event = day["later"]
    n = event["minutes"]
    chk(day["value"] == direct(540)["day_pillar"]
        and direct(540 + n - 1)["day_pillar"] == day["value"]
        and direct(540 + n)["day_pillar"] == event["value"] != day["value"]
        and event["date"] == (shifted + timedelta(minutes=n)).date().isoformat()
        and event["date"] != wall.date().isoformat()
        and midnight["stable_window"]["from_date"] != midnight["stable_window"]["to_date"],
        "сдвиг той же фикстуры через полночь: дата перехода и солнечный столп дня")
    good = ["1990-05-15", "14:30", "55.75", "37.62", "+4"]
    bad = [[], good + ["--span"], good + ["--span", "9"], good + ["--span", "361"],
           ["1990-05-15", "25:00", *good[2:]], [*good[:2], "nan", *good[3:]],
           [*good[:3], "181", "+4"], [*good[:4], "inf"], good + ["--unknown"]]
    for args in bad:
        try:
            parse_args(args)
        except cli_errors.InputError:
            continue
        chk(False, f"неверный ввод не отклонён: {args}")
    chk(all(parse_args(good)[i] == v for i, v in enumerate((wall, lat, lon, offset, 120))),
        "валидный ввод разобран; неверный ввод проверен на InputError")
    print(f"time_window: проверено переходов — {count}")
    print("time_window --test:", "ЗЕЛЕНО ✓" if ok else "КРАСНОЕ ✗")
    return ok


def main():
    if sys.argv[1:] == ["--test"]:
        return 0 if _test() else 1
    wall, lat, lon, offset, span, json_mode = parse_args(sys.argv[1:])
    data = build_window(wall, lat, lon, offset, span)
    if json_mode:
        emit("time_window", data)
    else:
        print("Показатель | Значение | Раньше | Позже")
        for item in data["items"]:
            def fmt(event):
                if event is None:
                    return f"не найдено в пределах {span} мин"
                return f"{event['minutes']} мин → {event['value']} ({event['date']} {event['wall_time']})"
            print(f"{item['label_ru']} | {item['value']} | {fmt(item['earlier'])} | {fmt(item['later'])}")
        print(data["summary_ru"])
        print(data["honesty_note"])


if __name__ == "__main__":
    cli_errors.run(main)
