#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Tim
"""
Вычисление точных дат солнечных терминов (节气 Jie Qi) для Ба Цзы.
Астрономия: Swiss Ephemeris (pyswisseph) через ephemeris.py.
Точность: ~1″ по Солнцу → ошибка времени термина < ~3 сек (1900-2100).

Использование:
    python3 jieqi.py 1990           # все 24 термина за 1990 год
    python3 jieqi.py 1990 jie       # только 12 Цзе (节) — границы месяцев Ба Цзы
    python3 jieqi.py 1990 2000      # диапазон лет
    python3 jieqi.py 1990 2000 jie  # Цзе за диапазон
    python3 jieqi.py --month 1990-03-15  # какой месяц Ба Цзы для даты (полдень UTC+8)
    python3 jieqi.py --chart 1990-03-15 14:30 М UTC+5.5
"""

import sys
from bisect import bisect_right
from datetime import datetime
from functools import lru_cache
from typing import NamedTuple
import cli_errors
from chart_input import format_offset, parse_clock, parse_date, parse_offset, wall_to_utc
from ephemeris import sun_lon, julian_day, jd_to_datetime, find_solar_term  # λ☉ и календарная арифметика — ephemeris.py

# ── Солнечные термины ──────────────────────────────────────────────────────

SOLAR_TERMS = [
    (315, "立春", "Li Chun",    "Начало Весны",        "节", 1,  "寅"),
    (330, "雨水", "Yu Shui",    "Дождевая Вода",       "气", None, None),
    (345, "惊蛰", "Jing Zhe",   "Пробуждение Насекомых","节", 2,  "卯"),
    (0,   "春分", "Chun Fen",   "Весеннее Равноденствие","气", None, None),
    (15,  "清明", "Qing Ming",  "Чистый Свет",         "节", 3,  "辰"),
    (30,  "谷雨", "Gu Yu",      "Хлебный Дождь",       "气", None, None),
    (45,  "立夏", "Li Xia",     "Начало Лета",         "节", 4,  "巳"),
    (60,  "小满", "Xiao Man",   "Малое Наполнение",    "气", None, None),
    (75,  "芒种", "Mang Zhong", "Колос в Ухе",         "节", 5,  "午"),
    (90,  "夏至", "Xia Zhi",    "Летнее Солнцестояние", "气", None, None),
    (105, "小暑", "Xiao Shu",   "Малая Жара",          "节", 6,  "未"),
    (120, "大暑", "Da Shu",     "Большая Жара",        "气", None, None),
    (135, "立秋", "Li Qiu",     "Начало Осени",        "节", 7,  "申"),
    (150, "处暑", "Chu Shu",    "Конец Жары",          "气", None, None),
    (165, "白露", "Bai Lu",     "Белая Роса",          "节", 8,  "酉"),
    (180, "秋分", "Qiu Fen",    "Осеннее Равноденствие","气", None, None),
    (195, "寒露", "Han Lu",     "Холодная Роса",       "节", 9,  "戌"),
    (210, "霜降", "Shuang Jiang","Выпадение Инея",     "气", None, None),
    (225, "立冬", "Li Dong",    "Начало Зимы",         "节", 10, "亥"),
    (240, "小雪", "Xiao Xue",   "Малый Снег",          "气", None, None),
    (255, "大雪", "Da Xue",     "Большой Снег",        "节", 11, "子"),
    (270, "冬至", "Dong Zhi",   "Зимнее Солнцестояние", "气", None, None),
    (285, "小寒", "Xiao Han",   "Малый Холод",         "节", 12, "丑"),
    (300, "大寒", "Da Han",     "Большой Холод",       "气", None, None),
]

# В таблице год Ба Цзы начинается с 立春, а в календарном году первым идёт 小寒.
CALENDAR_TERMS = tuple(sorted(SOLAR_TERMS, key=lambda row: (row[0] - 285) % 360))
_JIE = tuple(row for row in CALENDAR_TERMS if row[4] == "节")


def sun_longitude(jd):
    """Долгота Солнца (°) — Swiss Ephemeris (см. ephemeris.py).
    Прежнее приближение Meeus удалено (давало 3.5-13 мин ошибки на границе термина)."""
    return sun_lon(jd)


@lru_cache(maxsize=512)
def term_utc(year, longitude):
    """Момент термина по Swiss Ephemeris. В кеше только год и долгота Солнца, без данных карты."""
    return jd_to_datetime(find_solar_term(year, longitude))


class SolarTerm(NamedTuple):
    utc: datetime
    name: str
    month: int | None
    branch: str | None


def _term_at(year, rows, index):
    """Соседние индексы −1 и len(rows) относятся к предыдущему и следующему годам."""
    shift, pos = divmod(index, len(rows))
    lon, name, _, _, _, month, branch = rows[pos]
    return SolarTerm(term_utc(year + shift, lon), name, month, branch)


def solar_interval(target_utc, *, jie_only=False):
    """Границы [начало, конец) для 12 节 Ба Цзы или всех 24 терминов Ци Мэнь."""
    rows = _JIE if jie_only else CALENDAR_TERMS
    year = target_utc.year
    # Вычисляем только те моменты, которые нужны двоичному поиску.
    stop = bisect_right(rows, target_utc, key=lambda row: term_utc(year, row[0]))
    return _term_at(year, rows, stop - 1), _term_at(year, rows, stop)


def bazi_month_bounds(bazi_year, month_num):
    """Границы заданного месяца Ба Цзы для обратного поиска."""
    if not 1 <= month_num <= 12:
        raise ValueError("номер месяца Ба Цзы должен быть от 1 до 12")
    # В _JIE[0] январский 小寒; 1 = 立春, 12 = 小寒 уже следующего года.
    return _term_at(bazi_year, _JIE, month_num), _term_at(bazi_year, _JIE, month_num + 1)


def get_solar_terms(year, jie_only=False):
    """Получить все солнечные термины за год.

    Возвращает список (datetime_utc, longitude, chinese, pinyin, russian, type, month_num, branch).
    Порядок календарный, от 小寒 до 冬至. При каждом вызове возвращается новый список.
    """
    rows = _JIE if jie_only else CALENDAR_TERMS
    return [(term_utc(year, row[0]), *row) for row in rows]


class SolarMonth(NamedTuple):
    """Момент карты и его границы 节. Живёт только во время расчёта одной карты."""
    target: datetime
    start: SolarTerm
    stop: SolarTerm

    @property
    def bazi_year(self):
        # Из 12 границ лишь 小寒 (месяц 12) лежит в январе, до Личуня своего календарного года.
        return self.start.utc.year - int(self.start.month == 12)

    def as_tuple(self):
        return self.start.month, self.start.branch, self.bazi_year


def solar_month(year, month, day, hour, minute, tz_offset):
    target = wall_to_utc(datetime(year, month, day, hour, minute), tz_offset)
    return SolarMonth(target, *solar_interval(target, jie_only=True))


def get_bazi_month(year, month, day, hour=0, minute=0, tz_offset_hours=0):
    """Номер месяца Ба Цзы (1=寅, …, 12=丑), ветвь и год Ба Цзы."""
    return solar_month(year, month, day, hour, minute, tz_offset_hours).as_tuple()


# ── Небесные Стволы и Земные Ветви ────────────────────────────────────────

STEMS = ["甲", "乙", "丙", "丁", "戊", "己", "庚", "辛", "壬", "癸"]
BRANCHES = ["子", "丑", "寅", "卯", "辰", "巳", "午", "未", "申", "酉", "戌", "亥"]
ANIMALS = ["Крыса", "Бык", "Тигр", "Кролик", "Дракон", "Змея",
           "Лошадь", "Коза", "Обезьяна", "Петух", "Собака", "Свинья"]
ELEMENTS = ["Дерево", "Дерево", "Огонь", "Огонь", "Земля", "Земля",
            "Металл", "Металл", "Вода", "Вода"]
POLARITIES = ["Ян", "Инь", "Ян", "Инь", "Ян", "Инь", "Ян", "Инь", "Ян", "Инь"]


def year_indices(by):
    return (by + 6) % 10, (by + 8) % 12


def year_pillar(bazi_year):
    stem_idx, branch_idx = year_indices(bazi_year)
    return STEMS[stem_idx], BRANCHES[branch_idx], stem_idx, branch_idx


def month_indices(ys, mn):
    """五虎遁: ствол первого месяца по стволу года, затем по одному шагу за месяц."""
    base = (2, 4, 6, 8, 0)[ys % 5]
    return (base + mn - 1) % 10, (mn + 1) % 12


def month_pillar(year_stem_idx, month_num):
    """month_num: 1=寅月 ... 12=丑月"""
    month_stem_idx, month_branch_idx = month_indices(year_stem_idx, month_num)
    return STEMS[month_stem_idx], BRANCHES[month_branch_idx], month_stem_idx, month_branch_idx


def day_number(y, m, d):
    """Целый JDN для календарной даты."""
    return int(julian_day(y, m, d, 12) + 0.5)


def day_indices(y, m, d):
    jdn = day_number(y, m, d)
    return (jdn + 9) % 10, (jdn + 1) % 12


def day_pillar(year, month, day):
    stem_idx, branch_idx = day_indices(year, month, day)
    return STEMS[stem_idx], BRANCHES[branch_idx], stem_idx, branch_idx


def hour_indices(ds, h):
    """五鼠遁: для 23:xx вызывающая школа выбирает ствол дня ds."""
    branch = ((h + 1) // 2) % 12
    return (2 * ds + branch) % 10, branch


def minutes_to_hour_boundary(hour, minute):
    """Расстояние до ближайшей границы 时辰: 01:00, 03:00, …, 23:00."""
    elapsed = (hour * 60 + minute - 60) % 120
    return min(elapsed, 120 - elapsed)


def hour_pillar(day_stem_idx, hour, minute=0):
    """Столп часа по стволу текущего дня, в том числе в 23:xx."""
    stem_idx, branch_idx = hour_indices(day_stem_idx, hour)
    return STEMS[stem_idx], BRANCHES[branch_idx], stem_idx, branch_idx


def full_chart(year, month, day, hour=None, minute=0, gender=None, tz_offset=8):
    """Полный расчёт карты Ба Цзы."""
    term_hour = 12 if hour is None else hour
    period = solar_month(year, month, day, term_hour, minute, tz_offset)
    bazi_month, bazi_branch, bazi_year = period.as_tuple()

    yr = year_pillar(bazi_year)
    mo = month_pillar(yr[2], bazi_month) if bazi_month else (None, None, None, None)
    dy = day_pillar(year, month, day)
    hr = hour_pillar(dy[2], hour, minute) if hour is not None else (None, None, None, None)

    print(f"\n{'='*60}")
    print(f"  Дата: {year}-{month:02d}-{day:02d}", end="")
    if hour is not None:
        print(f" {hour:02d}:{minute:02d} (UTC{format_offset(tz_offset)})", end="")
    if gender:
        print(f"  Пол: {gender}", end="")
    print(f"\n  Год Ба Цзы: {bazi_year}  Месяц Ба Цзы: {bazi_month} ({bazi_branch})")
    print(f"{'='*60}")

    print(f"\n  {'Час (时)':>12}  {'День (日)':>12}  {'Месяц (月)':>12}  {'Год (年)':>12}")
    print(f"  {'─'*12}  {'─'*12}  {'─'*12}  {'─'*12}")

    def fmt(stem, branch):
        if stem is None:
            return "    ??    "
        si = STEMS.index(stem)
        return f"  {stem} {ELEMENTS[si][:3]}{'+' if si % 2 == 0 else '-'}"

    print(f"  {fmt(hr[0], hr[1]):>12}  {fmt(dy[0], dy[1]):>12}  {fmt(mo[0], mo[1]):>12}  {fmt(yr[0], yr[1]):>12}")

    def fmt_branch(branch):
        if branch is None:
            return "    ??    "
        bi = BRANCHES.index(branch)
        return f"  {branch} {ANIMALS[bi]}"

    print(f"  {fmt_branch(hr[1]):>12}  {fmt_branch(dy[1]):>12}  {fmt_branch(mo[1]):>12}  {fmt_branch(yr[1]):>12}")

    day_stem = dy[0]
    day_si = STEMS.index(day_stem)
    print(f"\n  Хозяин Дня: {day_stem} ({ELEMENTS[day_si]} {POLARITIES[day_si]})")

    # Столпы Удачи
    if gender and bazi_month and mo[2] is not None:
        luck_pillars = luck_for_month(period, gender, yr[2], mo[2], mo[3])
        if luck_pillars:
            start_age, direction, pillars = luck_pillars
            dir_str = "прямое (顺)" if direction == 1 else "обратное (逆)"
            print(f"\n  Столпы Удачи (大运): направление {dir_str}, начало с {start_age:.1f} лет")
            print(f"  {'─'*70}")
            print(f"  {'Возраст':>8}  {'Столп':>6}  {'Ствол':>12}  {'Ветвь':>12}")
            print(f"  {'─'*70}")
            for age, s_idx, b_idx in pillars:
                age_end = age + 10   # исключающая граница окна, как в bazi.py (issue #8)
                print(f"  {age:4.0f}-{age_end:<4.0f}  {STEMS[s_idx]}{BRANCHES[b_idx]:>4}    "
                      f"{STEMS[s_idx]} {ELEMENTS[s_idx][:3]}{'+' if s_idx % 2 == 0 else '-':>4}  "
                      f"{BRANCHES[b_idx]} {ANIMALS[b_idx]}")
    print()


def calc_luck_pillars(year, month, day, hour, minute, tz_offset,
                      gender, year_stem_idx, month_stem_idx, month_branch_idx, bazi_month):
    """Рассчитать Столпы Удачи (大运)."""
    period = solar_month(year, month, day, hour, minute, tz_offset)
    return luck_for_month(period, gender, year_stem_idx, month_stem_idx, month_branch_idx)


def luck_for_month(period, gender, year_stem_idx, month_stem_idx, month_branch_idx):
    # Направление: Ян-муж / Инь-жен = прямое, Инь-муж / Ян-жен = обратное
    is_yang_year = (year_stem_idx % 2 == 0)  # 0-indexed: 0=甲(ян), 1=乙(инь)
    is_male = gender in ("мужской", "М", "м", "M", "m", "male")
    forward = is_yang_year == is_male
    direction = 1 if forward else -1

    # Ровно в момент 节 обратный отсчёт даёт 0, прямой идёт до следующего 节.
    target_jie = period.stop.utc if forward else period.start.utc

    # Подсчёт дней
    diff = abs((target_jie - period.target).total_seconds()) / 86400.0
    start_age = diff / 3.0  # 3 дня = 1 год

    # Столпы Удачи: от месячного столпа в нужном направлении
    pillars = []
    current_stem = month_stem_idx
    current_branch = month_branch_idx
    for i in range(10):
        current_stem = (current_stem + direction) % 10
        current_branch = (current_branch + direction) % 12
        age = start_age + i * 10
        pillars.append((age, current_stem, current_branch))

    return start_age, direction, pillars


# ── CLI ────────────────────────────────────────────────────────────────────

def print_terms(year, jie_only=False):
    terms = get_solar_terms(year, jie_only)
    label = "Цзе (节) — границы месяцев" if jie_only else "Все 24 солнечных термина"
    print(f"\n{label} за {year} год:")
    print(f"{'─'*75}")
    print(f"  {'Дата UTC':20} {'Долг.':>6}  {'中文':5}  {'Pinyin':14} {'Русский':28} {'Тип':3}")
    print(f"{'─'*75}")
    for dt, lon, zh, pinyin, ru, ttype, mnum, branch in terms:
        date_str = dt.strftime("%Y-%m-%d %H:%M:%S")
        month_info = f"  → М{mnum} {branch}" if mnum else ""
        print(f"  {date_str:20} {lon:6.1f}°  {zh:5}  {pinyin:14} {ru:28} {ttype:3}{month_info}")
    print()


def main():
    args = sys.argv[1:]

    if not args:
        print(__doc__)
        return

    if args[0] in ("--month", "--chart"):
        chart = args[0] == "--chart"
        if len(args) < 2:
            raise cli_errors.InputError(f"{args[0]}: нужна дата ГГГГ-ММ-ДД")
        day = parse_date(args[1], allow_unpadded=True)
        if not 2 <= day.year <= 3001:
            raise cli_errors.InputError("год вне диапазона солнечных терминов: 2…3001")
        y, m, d = day.year, day.month, day.day
        hour, minute = None, 0
        gender, tz_off = None, None
        for arg in args[2:]:
            if arg.upper().startswith("UTC") and tz_off is None:
                tz_off = parse_offset(arg)
            elif ":" in arg and hour is None:
                clock = parse_clock(arg, allow_unpadded=True)
                hour, minute = clock.hour, clock.minute
            elif chart and gender is None and arg in ("М", "м", "M", "m", "male", "мужской"):
                gender = "мужской"
            elif chart and gender is None and arg in ("Ж", "ж", "F", "f", "female", "женский"):
                gender = "женский"
            else:
                raise cli_errors.InputError(f"{args[0]}: лишний или неверный аргумент «{arg}»")
        if tz_off is None:
            tz_off = 8  # Пекин
        if chart:
            full_chart(y, m, d, hour, minute, gender, tz_off)
            return

        bm, bb, by = get_bazi_month(y, m, d, 12 if hour is None else hour, minute, tz_off)
        print(f"\nДата: {y}-{m:02d}-{d:02d}", end="")
        if hour is not None:
            print(f" {hour:02d}:{minute:02d}", end="")
        print(f" (UTC{format_offset(tz_off)})")
        print(f"Год Ба Цзы: {by}")
        print(f"Месяц Ба Цзы: {bm} (ветвь: {bb})")
        return

    # Парсинг аргументов для вывода терминов
    jie_only = "jie" in args or "цзе" in args
    years = [a for a in args if a.isdigit()]

    if len(years) == 1:
        print_terms(int(years[0]), jie_only)
    elif len(years) >= 2:
        for y in range(int(years[0]), int(years[1]) + 1):
            print_terms(y, jie_only)
    else:
        print(__doc__)


if __name__ == "__main__":
    cli_errors.run(main)
