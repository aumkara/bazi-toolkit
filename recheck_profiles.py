#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Tim
"""recheck_profiles.py — найти сохранённые чтения, которые устарели после фиксов движков (issue #13).

Механизм: в каждой папке profiles/<дата>_<город>[__…]/ лежат персист `_bazi.json`, `_jyotish.json`,
`_hd.json`, `_gene_keys.json`, `_tibetan.json`, при наличии `_time_window.json` / `_retro_signals.json`,
и штамп `_engines.sha` (дата прогона + sha256 всех *.py).
Скрипт (а) отбирает кандидатов — папки, где отпечаток изменившегося движка старый или штампа нет;
(б) пересчитывает JSON текущим кодом с фиксацией даты (--as-of из сохранённого JSON) и сравнивает
натальные поля, солнечную минуту, сохранённые даши, окно и ретро; (в) печатает, какие профили перегенерировать.

Вход для пересчёта берётся из персиста правильно (правило profile3 «Куда сохранять»): настенное время и
город — `_bazi.input.wall_time`/`city` (старые персисты без них — `birth_local` из `_hd.json` или `_jyotish.json`, город из имени
папки), пол — `_bazi.input.gender`; солнечное `_bazi.input.time` обратно в расчёт НЕ подаётся.

Запуск:  .venv/bin/python recheck_profiles.py [--all] [--only ПАПКА] [--verbose]
         .venv/bin/python recheck_profiles.py --test  # синтетические данные, profiles/ не читается
  по умолчанию пересчитываются только кандидаты по штампу; --all — все папки с персистом.
Данные людей остаются локально: скрипт ничего не пишет и не отправляет, только печатает отчёт.
Пакет обрабатывается последовательно в отдельном процессе. Перед первой папкой процесс проверяет движки
через verify_all. При аварии или превышении 300 с на папку следующую папку получает новый процесс.
Старые 7-файловые папки (/profile6), у которых есть свежий `<дата>_<город>__…3sys`, считаются ЗАМЕНЁННЫМИ и не пересчитываются.
Выход: 0 — все актуальны; 3 — есть устаревшие (список в выводе); 1 — ошибка пересчёта.
"""
import hashlib
import json
import os
import re
import sys
from chart_input import birth_meta, checked_offset, parse_date, parse_wall, wall_to_utc
from cli_errors import InputError
from json_contract import SchemaError, payload

DIR = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(DIR, ".venv", "bin", "python")
if not os.path.exists(PY):
    PY = sys.executable
sys.path.insert(0, DIR)

# натальные поля для сравнения (пути через точку; списки сравниваются целиком)
NATAL = {
    "_bazi.json": ["pillars", "day_master", "strength", "element_balance", "yongshen", "jishen",
                   "yongshen_borderline", "kong_wang", "shensha", "interactions", "luck_pillars", "tiaohou", "ten_gods",
                   "geju", "boundary_warnings", "yongshen_alt", "yongshen_basis", "day_pillar", "kong_wang_active",
                   "hongluan", "tianxi", "bazi_year", "bazi_month_number", "bazi_month_branch"],
    "_jyotish.json": ["lagna", "moon_nakshatra", "grahas", "yogas", "house_lords",
                      "tropical", "navamsa", "ayanamsa", "dasha_timeline"],
    "_hd.json": ["type", "authority", "profile", "defined_centers", "defined_channels", "incarnation_cross",
                 "activations", "definition", "phs", "definition_components", "fragile_activations",
                 "convention_warnings", "open_centers", "profile_names", "strategy", "signature", "not_self_theme"],
    "_gene_keys.json": ["spheres", "prime_gifts", "fragile_spheres", "sequences"],
    "_tibetan.json": ["year_sign", "mewa", "forces", "parkha", "losar", "obstacle_year",
                       "alt_if_before_losar", "losar_warning"],
}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        h.update(f.read())
    return h.hexdigest()


def current_fingerprints():
    return {os.path.basename(p): sha256(os.path.join(DIR, p))
            for p in sorted(os.listdir(DIR)) if p.endswith(".py")}


def stamped_fingerprints(folder):
    path = os.path.join(folder, "_engines.sha")
    if not os.path.exists(path):
        return None, None
    with open(path, encoding="utf-8") as file:
        lines = file.read().splitlines()
    date = lines[0].strip() if lines else "?"
    fps = {}
    for ln in lines[1:]:
        m = re.match(r"([0-9a-f]{64})\s+(.*)$", ln.strip())
        if m:
            fps[os.path.basename(m.group(2))] = m.group(1)
    return date, fps


def load(folder, name):
    p = os.path.join(folder, name)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        try:
            value = payload(json.load(f), name.removeprefix("_").removesuffix(".json"))
        except SchemaError as exc:
            raise RuntimeError(f"{name}: {exc}") from exc
    if not value or "error" in value:
        raise RuntimeError(f"{name}: нужна непустая карта или результат без error")
    return value


def birth_inputs(folder, bz, hd, jy=None):
    """(date, wall_time, utc_offset, gender_arg, city) из персиста — без солнечного времени."""
    inp = (bz or {}).get("input", {})
    date = inp.get("date")
    wall = inp.get("wall_time")
    city = inp.get("city")
    gender = {"мужской": "М", "женский": "Ж"}.get(inp.get("gender"), None)
    off = inp.get("utc_offset")
    for card in (hd, jy):
        if date and wall and off is not None:
            break
        bl = ((card or {}).get("input") or {}).get("birth_local")
        if not bl:
            continue
        m = re.fullmatch(r"(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}) UTC([+-]?\d+(?:\.\d+)?)", bl)
        if m:
            if (date and date != m[1]) or (wall and wall != m[2]):
                raise RuntimeError("birth_local не совпадает с настенной датой или временем Ба Цзы")
            date, wall = m[1], m[2]
            off = off if off is not None else float(m[3])
    if not city:
        base = os.path.basename(os.path.normpath(folder))
        parts = base.split("__")[0].split("_", 1)
        city = parts[1] if len(parts) > 1 else None
    return date, wall, off, gender, city


def _calculate(engine, *args, **kwargs):
    """Сравниваем содержимое на уровне JSON: кортежи — массивы, ключи объектов — строки."""
    try:
        result = engine(*args, **kwargs)
    except InputError as exc:
        raise RuntimeError(f"{engine.__module__}.py exit 2: ОШИБКА: {exc}") from exc
    if not isinstance(result, dict) or not result or "error" in result:
        raise RuntimeError(f"{engine.__module__}.py: движок не вернул карту или результат")
    return json.loads(json.dumps(result, ensure_ascii=False))


def diff_paths(a, b, prefix="", out=None, limit=40):
    out = [] if out is None else out
    if len(out) >= limit:
        return out
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a:
                out.append(f"+{prefix}{k}")
            elif k not in b:
                out.append(f"-{prefix}{k}")
            else:
                diff_paths(a[k], b[k], f"{prefix}{k}.", out, limit)
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append(f"~{prefix}len {len(a)}→{len(b)}")
        for i, (x, y) in enumerate(zip(a, b)):
            diff_paths(x, y, f"{prefix}[{i}].", out, limit)
    else:
        if isinstance(a, bool) != isinstance(b, bool) or (
                a != b and not (isinstance(a, float) and isinstance(b, float) and abs(a - b) < 1e-6)):
            out.append(f"~{prefix.rstrip('.')}: {a!r}→{b!r}")
    return out


# Расхождения схемы/метаданных — не натальные: не повод перегенерировать чтение
IGNORE_RX = [
    re.compile(r"luck_pillars\.pillars\.\[\d+\]\.age_end$"),   # issue #8: граница окна +9 → +10 (подпись)
    re.compile(r"year_boundary\.as_of$"),                        # дата as-of пересчёта
    re.compile(r"^\+conventions"),                               # issue #18: новый блок конвенций
    re.compile(r"age_exact$"),
]


def _natal_only(paths):
    out = []
    for ln in paths:
        key = ln.lstrip("+-~").split(":")[0]
        if any(rx.search(key) or rx.search(ln) for rx in IGNORE_RX):
            continue
        out.append(ln)
    return out


def _compare_fields(old, new, fields, out):
    """Отличать отсутствующее поле от законного null в сохранённой карте."""
    for key in fields:
        if key in old and key in new:
            diff_paths(old[key], new[key], f"{key}.", out)
        elif key in old or key in new:
            out.append(("+" if key in new else "-") + key)


def _window(saved, utc_offset=None):
    """Воспроизвести именно сохранённую сетку, включая размер и даты через полночь."""
    from time_window import build_window

    inp = saved.get("input") if isinstance(saved, dict) else None
    required = ("date", "time", "latitude", "longitude", "utc_offset", "span_minutes")
    if not isinstance(inp, dict) or any(k not in inp for k in required):
        raise RuntimeError("_time_window.json: не хватает input для пересчёта окна")
    offset = inp["utc_offset"] if utc_offset is None else utc_offset
    return _calculate(build_window, parse_wall(inp["date"], inp["time"]),
                      inp["latitude"], inp["longitude"], offset, inp["span_minutes"])


def _retro(saved, bz, jy):
    """Дата проверки прошлого фиксирована: новый день запуска не добавляет сигналы."""
    from retro_signals import build_signals

    inp = saved.get("input") if isinstance(saved, dict) else None
    if not isinstance(inp, dict) or any(k not in inp for k in ("as_of", "years")):
        raise RuntimeError("_retro_signals.json: не хватает input.as_of/years для пересчёта")
    if jy is None:
        raise RuntimeError("_retro_signals.json: для пересчёта нужна сохранённая _jyotish.json")
    return _calculate(build_signals, bz, jy, years=inp["years"], as_of=parse_date(inp["as_of"]))


def _tibetan(saved, birth):
    from tibetan import build_profile

    relation = saved.get("forces_year_relation") or {}
    obstacle = saved.get("obstacle_year") or {}
    year = relation.get("year", obstacle.get("forecast_year"))
    boundary = relation.get("year_boundary") or {}
    if "as_of" not in boundary:
        boundary = obstacle.get("year_boundary") or {}
    # До Лосара календарный и тибетский годы различаются. Даже в день Лосара
    # пояснение для исходной даты отличается от июльского.
    if "as_of" in boundary and boundary["as_of"] is None:  # явный --year
        if type(year) is not int:
            raise RuntimeError("_tibetan.json: не указан тибетский год прогноза")
        return _calculate(build_profile, birth, forecast_year=year)
    day = boundary.get("as_of")
    if day is None and year:  # старый формат: известен только год
        day = f"{year:04d}-07-01"
    return _calculate(build_profile, birth, forecast_date=parse_date(day) if day is not None else None)


def recheck(folder, verbose=False):
    import bazi
    import gene_keys
    import hd
    import jyotish

    retro = load(folder, "_retro_signals.json")
    bz, saved_hd = load(folder, "_bazi.json"), load(folder, "_hd.json")
    jy = load(folder, "_jyotish.json")
    date, wall, off, gender, city = birth_inputs(folder, bz, saved_hd, jy)
    if not (date and wall and gender):
        return "SKIP", [f"не хватает входа: date={date} wall={wall} gender={gender}"]
    local = parse_wall(date, wall)
    if not 2 <= local.year <= 3001:
        raise RuntimeError("_bazi.json: год рождения вне диапазона солнечных терминов: 2…3001")
    if off is not None:
        off = checked_offset(off)
    if not city and off is None:
        raise RuntimeError("_bazi.json: нужен город или смещение UTC")
    changes = {}
    # В старых картах без даты расчёта 1 июля попадает внутрь нужного года Ба Цзы.
    current_year = bz.get("current_year") or {}
    cy = current_year.get("year")
    as_of = current_year.get("year_boundary", {}).get("as_of") or (f"{cy:04d}-07-01" if cy else None)
    as_of = parse_date(as_of) if as_of else None
    if as_of and as_of.year > 3003:
        raise RuntimeError("_bazi.json: Личунь доступен до 3003 года включительно")
    # Сохранённый пояс с городом нужен только для выбора при повторе часа.
    new = _calculate(bazi.chart_at_place, *local.timetuple()[:5], bazi.GENDERS[gender], off,
                     city=city, as_of=as_of)
    d = []
    corrected_offset = None
    if city:
        current = checked_offset(new["input"]["utc_offset"])
        if current != off:
            diff_paths(off, current, "input.utc_offset", d)
            corrected_offset = current
            off = current
        # Старый движок выбирал полдень даже при повторе часа. Совпадение числа
        # с одним из вариантов не подтверждает выбор. Сама смена текста не важна.
        choices = new["input"].get("utc_offset_options")
        if choices and choices != bz["input"].get("utc_offset_options"):
            options = " или ".join(f"UTC{v:+g}" for v in choices)
            return "CHANGED", {"_bazi.json": [f"~input.utc_offset: {wall} повторяется, нужно уточнение: {options}"]}
    _compare_fields(bz, new, NATAL["_bazi.json"], d)
    if city and "wall_time" in bz["input"]:
        for key in ("time", "solar_date", "solar_day_shift"):
            diff_paths(bz["input"].get(key), new["input"].get(key), f"input.{key}", d)
    d = _natal_only(d)
    # Исходники ретро сравниваются ПОСЛЕ фильтра метаданных: даже добавленная конвенция
    # должна помечать сохранённые вопросы устаревшими, а не исчезать как +conventions.*.
    if retro is not None:
        diff_paths(bz.get("conventions"), new.get("conventions"), "conventions.", d)
    if d:
        changes["_bazi.json"] = d
    # Один и тот же момент UTC — в Джйотиш, ДЧ и Генных Ключах.
    utc = wall_to_utc(local, off)
    meta = birth_meta(date, wall, off)
    if jy and not city:
        raise RuntimeError("_jyotish.json: для пересчёта необходимы город и смещение UTC")
    if jy:
        from geo import resolve
        lat, lon = resolve(city)
        das = jy.get("dasha_as_of_utc") or jy.get("dasha_as_of")
        new = _calculate(jyotish.build_chart, utc, lat, lon, as_of=jyotish.parse_as_of(das) if das else None,
                         meta=meta)
        d = []
        _compare_fields(jy, new, NATAL["_jyotish.json"], d)
        if das:
            _compare_fields(jy, new, ("maha_dasha", "antar_dasha"), d)
        d = _natal_only(d)
        if retro is not None:
            diff_paths(jy.get("conventions"), new.get("conventions"), "conventions.", d)
        if d:
            changes["_jyotish.json"] = d
    # hd / gene_keys — от даты запуска не зависят
    for name, old, engine in (("_hd.json", saved_hd, hd.build_chart),
                              ("_gene_keys.json", load(folder, "_gene_keys.json"), gene_keys.build_profile)):
        if old:
            new = _calculate(engine, utc, meta=meta)
            d = []
            _compare_fields(old, new, NATAL[name], d)
            d = _natal_only(d)
            if d:
                changes[name] = d
    # tibetan
    tb = load(folder, "_tibetan.json")
    if tb:
        new = _tibetan(tb, local.date())
        d = []
        _compare_fields(tb, new, NATAL["_tibetan.json"], d)
        # В старых картах этого раздела могло не быть. Если он есть, сверяем
        # в том числе год и отношение пяти сил к нему, даже при верном obstacle_year.
        if "forces_year_relation" in tb:
            relation = tb["forces_year_relation"]
            fresh = new["forces_year_relation"]
            if isinstance(relation, dict) and "year_boundary" not in relation:
                # Старая карта могла хранить границу только в obstacle_year.
                fresh = {k: v for k, v in fresh.items() if k != "year_boundary"}
            diff_paths(relation, fresh, "forces_year_relation.", d)
        d = _natal_only(d)
        if d:
            changes["_tibetan.json"] = d
    # Окно — самостоятельная обязательная оговорка новых профилей. Старые чтения без
    # этого файла не считаем изменившимися только из-за расширения формата персиста.
    window = load(folder, "_time_window.json")
    if window is not None:
        new = _window(window, corrected_offset)
        d = diff_paths(window, new)
        if d:
            changes["_time_window.json"] = d
    # Натальные исходники уже проверены выше; отдельно ловим изменения алгоритма
    # ретро-сигналов на тех же исходниках. Выбор ID человека не переписывается.
    if retro is not None:
        new = _retro(retro, bz, jy)
        d = diff_paths(retro, new)
        if d:
            changes["_retro_signals.json"] = d
    return ("CHANGED" if changes else "OK"), changes


def _test():
    """Пять карт неизменны: исправление только окна всё равно должно дать CHANGED."""
    import copy
    import tempfile
    from datetime import datetime
    from unittest.mock import patch
    from time_window import build_window

    ok = True

    def chk(cond, label):
        nonlocal ok
        ok &= bool(cond)
        print(("  ✓ " if cond else "  ✗ ") + label)

    # Не создаём и не открываем profiles/: load/_calculate работают с копиями фикстур.
    wall = datetime(1990, 5, 15, 14, 30)
    saved = {name: {"input": {"birth_local": "1990-05-15 14:30 UTC+4"}} for name in NATAL}
    saved["_bazi.json"] = {
        "input": {"date": wall.date().isoformat(), "wall_time": "14:30", "time": "13:04",
                  "utc_offset": 4, "gender": "мужской", "city": "Москва"},
        "current_year": {"year": wall.year, "year_boundary": {"as_of": wall.date().isoformat()}},
    }
    saved["_jyotish.json"]["dasha_as_of"] = wall.date().isoformat()
    saved["_time_window.json"] = build_window(wall, 55.75, 37.62, 4, span=51)
    fresh = copy.deepcopy(saved)
    calls = {}

    def fake_run(engine, *args, **kwargs):
        calls[engine.__module__] = args, kwargs
        name = "_" + engine.__module__ + ".json"
        return copy.deepcopy(fresh[name])

    def check():
        with patch(__name__ + ".load", side_effect=lambda _f, name: copy.deepcopy(saved.get(name))), \
                patch(__name__ + "._calculate", side_effect=fake_run):
            return recheck("1990-05-15_Москва")

    status, changes = check()
    chk(status == "OK" and not changes, "пять карт и сохранённое окно без изменений — OK")
    chk(calls["time_window"][0] == (wall, 55.75, 37.62, 4, 51),
        "пересчёт по настенному input окна, исходным координатам/поясу и span=51")
    for key in ("items", "stable_window", "stable_window_core", "honesty_note", "conventions"):
        fresh["_time_window.json"] = copy.deepcopy(saved["_time_window.json"])
        if key == "items":
            fresh["_time_window.json"][key][0]["value"] = "синтетическое изменение"
        elif key.startswith("stable_window"):
            fresh["_time_window.json"][key]["minutes_before"] += 1
        elif key == "honesty_note":
            fresh["_time_window.json"][key] += " Изменённая оговорка."
        else:
            fresh["_time_window.json"][key]["hd"] = "синтетическая конвенция"
        status, changes = check()
        chk(status == "CHANGED" and set(changes) == {"_time_window.json"},
            f"изменилось только {key} окна — CHANGED, не скрыто неизменностью пяти карт")
    legacy = saved.pop("_time_window.json")
    chk(check() == ("OK", {}), "старый персист без окна — прежнее поведение")
    saved["_time_window.json"] = copy.deepcopy(legacy)
    del saved["_time_window.json"]["input"]["latitude"]
    try:
        check()
    except RuntimeError:
        chk(True, "неполный input сохранённого окна — ошибка, не OK")
    else:
        chk(False, "неполный input сохранённого окна не отклонён")
    saved["_time_window.json"] = legacy
    fresh["_time_window.json"] = copy.deepcopy(legacy)
    # Синтетический результат проверяет интеграцию, не формулы retro_signals.
    saved["_retro_signals.json"] = {
        "input": {"as_of": "2026-11-17", "years": 15}, "signals": [{"id": "synthetic"}],
        "source_note": "Синтетический источник", "honesty_note": "Синтетическая оговорка",
        "not_computed": [], "conventions": {"annual_years": "Синтетическая конвенция"},
    }
    saved["_bazi.json"].update(ten_gods=[{"name": "正官", "weight": 1}], conventions={"test": "синтетическая"})
    saved["_jyotish.json"].update(dasha_timeline=[{"from": "синтетическая дата"}], conventions="синтетическая")
    fresh["_bazi.json"] = copy.deepcopy(saved["_bazi.json"])
    fresh["_jyotish.json"] = copy.deepcopy(saved["_jyotish.json"])
    fresh["_retro_signals.json"] = copy.deepcopy(saved["_retro_signals.json"])
    chk(check() == ("OK", {}), "сохранённые ретро-сигналы без изменений — OK")
    args, kwargs = calls["retro_signals"]
    chk(args == (saved["_bazi.json"], saved["_jyotish.json"])
        and kwargs == {"as_of": datetime(2026, 11, 17).date(), "years": 15},
        "ретро пересчитывается по сохранённым JSON с исходными as_of/years")
    for key in ("signals", "source_note", "honesty_note", "not_computed", "conventions"):
        fresh["_retro_signals.json"] = copy.deepcopy(saved["_retro_signals.json"])
        if key == "signals":
            fresh["_retro_signals.json"][key][0]["id"] = "synthetic-changed"
        elif key == "not_computed":
            fresh["_retro_signals.json"][key].append("Синтетическое ограничение")
        elif key == "conventions":
            fresh["_retro_signals.json"][key]["annual_years"] += " Изменение."
        else:
            fresh["_retro_signals.json"][key] += " Изменение."
        status, changes = check()
        chk(status == "CHANGED" and set(changes) == {"_retro_signals.json"},
            f"изменилось только {key} ретро — CHANGED")
    fresh["_retro_signals.json"] = copy.deepcopy(saved["_retro_signals.json"])
    for name, key in (("_bazi.json", "ten_gods"), ("_jyotish.json", "dasha_timeline"),
                      ("_bazi.json", "conventions"), ("_jyotish.json", "conventions")):
        original = copy.deepcopy(fresh[name])
        fresh[name][key] = "синтетическое изменение исходника ретро"
        status, changes = check()
        chk(status == "CHANGED" and name in changes,
            f"изменился только свежий {name}:{key} — устаревшее ретро не скрывает CHANGED")
        fresh[name] = original
    fresh["_bazi.json"]["conventions"]["new_rule"] = "синтетическое новое правило"
    status, changes = check()
    chk(status == "CHANGED" and any("+conventions.new_rule" in s for s in changes.get("_bazi.json", [])),
        "добавление +conventions.new_rule не отфильтровано — CHANGED")
    fresh["_bazi.json"] = copy.deepcopy(saved["_bazi.json"])
    del saved["_retro_signals.json"]
    chk(check() == ("OK", {}), "старый персист без ретро — прежнее поведение")
    fresh["_bazi.json"]["ten_gods"][0]["weight"] += 1
    chk(check()[0] == "CHANGED", "поправка веса 十神 видна и без ретро")
    fresh["_bazi.json"] = copy.deepcopy(saved["_bazi.json"])
    fresh["_bazi.json"]["input"]["tz_note"] = "Уточнённое пояснение для однозначной минуты"
    chk(check() == ("OK", {}), "уточнение текста оговорки без изменения пояса — OK")
    fresh["_bazi.json"] = copy.deepcopy(saved["_bazi.json"])
    fresh["_bazi.json"]["input"]["utc_offset"] = 3
    calls.clear()
    status, changes = check()
    chk(status == "CHANGED" and "_bazi.json" in changes
        and all(calls[k][0][0].isoformat() == "1990-05-15T11:30:00+00:00"
                and calls[k][1]["meta"]["birth_local"] == "1990-05-15 14:30 UTC+3"
                for k in ("jyotish", "gene_keys", "hd"))
        and calls["time_window"][0][3] == 3,
        "уточнённый пояс города передаётся всем движкам и окну")
    saved["_bazi.json"]["input"].update(date="1990-09-30", wall_time="02:30", utc_offset=3,
                                       tz_note="оффсет взят на 12:00")
    fresh["_bazi.json"] = copy.deepcopy(saved["_bazi.json"])
    fresh["_bazi.json"]["input"].update(tz_note="02:30 повторяется, выбран UTC+3", utc_offset_options=[4, 3])
    status, changes = check()
    chk(status == "CHANGED" and "уточнение" in changes["_bazi.json"][0],
        "старое полуденное смещение при повторе часа требует подтверждения")
    saved["_bazi.json"] = copy.deepcopy(fresh["_bazi.json"])
    chk(check() == ("OK", {}), "подтверждённое смещение при повторе часа воспроизводится")
    with tempfile.TemporaryDirectory(prefix="recheck-null-test-") as folder:
        for name in (*NATAL, "_time_window.json", "_retro_signals.json"):
            chk(load(folder, name) is None, f"отсутствующий {name} допустим для легаси")
            with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
                json.dump(None, f)
            try:
                load(folder, name)
            except RuntimeError:
                chk(True, f"существующий {name} с JSON null — ошибка, не легаси")
            else:
                chk(False, f"JSON null в {name} не отклонён")
    print("recheck_profiles --test:", "ЗЕЛЕНО ✓" if ok else "КРАСНОЕ ✗")
    return 0 if ok else 1


def _worker():
    from json_worker import serve
    serve(recheck, lambda message: ("ERROR", message))


def _decode(reply):
    if isinstance(reply, list) and len(reply) == 2:
        status, details = reply
        if (status == "OK" and details == {}
                or status == "ERROR" and isinstance(details, str)
                or status == "SKIP" and isinstance(details, list) and details and isinstance(details[0], str)
                or status == "CHANGED" and isinstance(details, dict) and details
                and all(isinstance(lines, list) and lines for lines in details.values())):
            return status, details
    raise RuntimeError("некорректный ответ процесса пересчёта")


def _batch(candidates, timeout=300):
    """Один процесс с эфемеридами на весь пакет. При аварии не повторяем сбойную папку."""
    from json_worker import JsonWorker

    command = [PY, "-B", "-c", "from recheck_profiles import _worker; _worker()"]
    with JsonWorker(command, DIR) as worker:
        for folder, reason in candidates:
            try:
                status, details = worker.request(os.fspath(folder), timeout, _decode)
            except TimeoutError:
                status, details = "ERROR", f"пересчёт превысил {timeout} с"
            except (OSError, ValueError, RuntimeError) as exc:
                status, details = "ERROR", str(exc)
            yield folder, reason, status, details


def main():
    argv = sys.argv[1:]
    if argv == ["--test"]:
        return _test()
    verbose = "--verbose" in argv
    only = argv[argv.index("--only") + 1] if "--only" in argv else None
    do_all = "--all" in argv
    root = os.path.join(DIR, "profiles")
    if not os.path.isdir(root):
        print("profiles/ нет — нечего проверять")
        return 0
    cur = current_fingerprints()
    names = os.listdir(root)
    folders = sorted(os.path.join(root, f) for f in names
                     if (only is None or f == only) and os.path.exists(os.path.join(root, f, "_bazi.json")))
    stale, ok, errors, skipped, uptodate, superseded = [], [], [], [], [], []
    replacements = {}
    for n in names:
        if "__" in n and n.endswith("3sys"):
            replacements.setdefault(n.split("__")[0], set()).add(n)
    candidates = []
    for f in folders:
        # старый 7-файловый профиль (/profile6), у которого уже есть свежий __3sys-прогон того же человека:
        # по правилу profile3 «Куда сохранять» его не редактируют — он заменён, а не устарел
        base = os.path.basename(f).split("__")[0]
        if base in replacements and os.path.exists(os.path.join(f, "7_synthesis.md")) and (
                len(replacements[base]) > 1 or os.path.basename(f) not in replacements[base]):
            superseded.append(f)
            continue
        try:
            date, fps = stamped_fingerprints(f)
        except (OSError, UnicodeError) as exc:
            errors.append((f, f"_engines.sha: {exc}"))
            continue
        if not fps:
            reason = "без штампа"
        else:
            changed = sorted(k for k in cur.keys() | fps.keys() if fps.get(k) != cur.get(k))
            reason = f"штамп {date}, изменились: {', '.join(changed)}" if changed else None
        if reason is None and not do_all:
            uptodate.append(f)
            continue
        candidates.append((f, reason))
    for f, reason, status, details in _batch(candidates):
        if status == "ERROR":
            errors.append((f, details))
        elif status == "SKIP":
            skipped.append((f, details))
        elif status == "CHANGED":
            stale.append((f, reason, details))
        else:  # OK, ответ проверен в _decode
            ok.append((f, reason))
    name = os.path.basename
    print(f"recheck_profiles: папок с персистом {len(folders)}; заменены новым __3sys (не трогаем): {len(superseded)}; "
          f"штамп актуален (не пересчитывались): {len(uptodate)}; пересчитано {len(ok) + len(stale)}: без изменений {len(ok)}, "
          f"УСТАРЕЛИ {len(stale)}; пропущено {len(skipped)}; ошибок {len(errors)}")
    for f, reason, details in stale:
        n = sum(len(v) for v in details.values())
        print(f"  ✗ {name(f)}  ({reason}) — расхождений {n} в {', '.join(details)}")
        if verbose:
            for js, lines in details.items():
                for ln in lines[:12]:
                    print(f"       {js}: {ln}")
    for f, msg in errors:
        print(f"  ! {name(f)}: {msg}")
    for f, details in skipped:
        print(f"  – {name(f)}: {details[0]}")
    if stale:
        print("Перепроверить чтения с расхождениями (profile3 «Куда сохранять», п. (б)); "
              "затронутые файлы — те, где лежат изменившиеся поля.")
    return 1 if errors else (3 if stale else 0)


if __name__ == "__main__":
    sys.exit(main())
