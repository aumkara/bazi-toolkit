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
город — `_bazi.input.wall_time`/`city` (старые персисты без них — `birth_local` из `_hd.json`, город из имени
папки), пол — `_bazi.input.gender`; солнечное `_bazi.input.time` обратно в CLI НЕ подаётся.

Запуск:  .venv/bin/python recheck_profiles.py [--all] [--only ПАПКА] [--verbose]
         .venv/bin/python recheck_profiles.py --test  # синтетические данные, profiles/ не читается
  по умолчанию пересчитываются только кандидаты по штампу; --all — все папки с персистом.
Данные людей остаются локально: скрипт ничего не пишет и не отправляет, только печатает отчёт.
Старые 7-файловые папки (/profile6), у которых есть свежий `<дата>_<город>__…3sys`, считаются ЗАМЕНЁННЫМИ и не пересчитываются.
Выход: 0 — все актуальны; 3 — есть устаревшие (список в выводе); 1 — ошибка пересчёта.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
from chart_input import format_offset
from json_contract import SchemaError, payload

DIR = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(DIR, ".venv", "bin", "python")
if not os.path.exists(PY):
    PY = sys.executable
sys.path.insert(0, DIR)

ENGINES = ["bazi.py", "jyotish.py", "hd.py", "gene_keys.py", "tibetan.py", "time_window.py", "retro_signals.py"]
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


def birth_inputs(folder, bz, hd):
    """(date, wall_time, offset_str, gender_arg, city) из персиста — без солнечного времени."""
    inp = (bz or {}).get("input", {})
    date = inp.get("date")
    wall = inp.get("wall_time")
    city = inp.get("city")
    gender = {"мужской": "М", "женский": "Ж"}.get(inp.get("gender"), None)
    off = inp.get("utc_offset")
    bl = ((hd or {}).get("input") or {}).get("birth_local")  # «1990-05-15 14:30 UTC+4»
    if bl:
        m = re.match(r"(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}) UTC([+-]?[\d.]+)", bl)
        if m:
            date = date or m.group(1)
            wall = wall or m.group(2)
            off = off if off is not None else float(m.group(3))
    if not city:
        base = os.path.basename(folder.rstrip("/"))
        parts = base.split("__")[0].split("_", 1)
        city = parts[1] if len(parts) > 1 else None
    return date, wall, off, gender, city


def run_json(cmd):
    p = subprocess.run([PY] + cmd, capture_output=True, text=True, cwd=DIR, timeout=300)
    if p.returncode != 0:
        raise RuntimeError(f"{cmd[0]} exit {p.returncode}: {p.stderr.strip()[:200]}")
    # Окно и ретро сравниваются целиком. Новый заголовок сам по себе не меняет чтение.
    return payload(json.loads(p.stdout), cmd[0].removesuffix(".py"), allow_legacy=False)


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


def window_command(saved, utc_offset=None):
    """Воспроизвести именно сохранённую сетку, включая размер и даты через полночь."""
    inp = saved.get("input") if isinstance(saved, dict) else None
    required = ("date", "time", "latitude", "longitude", "utc_offset", "span_minutes")
    if not isinstance(inp, dict) or any(k not in inp for k in required):
        raise RuntimeError("_time_window.json: не хватает input для пересчёта окна")
    offset = inp["utc_offset"] if utc_offset is None else utc_offset
    return ["time_window.py", str(inp["date"]), str(inp["time"]), str(inp["latitude"]),
            str(inp["longitude"]), str(offset), "--span", str(inp["span_minutes"]), "--json"]


def retro_command(folder, saved):
    """Дата проверки прошлого фиксирована: новый день запуска не добавляет сигналы."""
    inp = saved.get("input") if isinstance(saved, dict) else None
    if not isinstance(inp, dict) or any(k not in inp for k in ("as_of", "years")):
        raise RuntimeError("_retro_signals.json: не хватает input.as_of/years для пересчёта")
    return ["retro_signals.py", "--bazi", os.path.join(folder, "_bazi.json"),
            "--jyotish", os.path.join(folder, "_jyotish.json"),
            "--as-of", str(inp["as_of"]), "--years", str(inp["years"]), "--json"]


def recheck(folder, verbose=False):
    retro = load(folder, "_retro_signals.json")
    bz, hd = load(folder, "_bazi.json"), load(folder, "_hd.json")
    date, wall, off, gender, city = birth_inputs(folder, bz, hd)
    if not (date and wall and gender):
        return "SKIP", [f"не хватает входа: date={date} wall={wall} gender={gender}"]
    off_s = format_offset(off) if off is not None else None
    changes = {}
    # bazi — как-of из сохранённого года (резолв Личуня внутри года устойчив вне граничных дней)
    cy = ((bz or {}).get("current_year") or {}).get("year")
    as_of = ((bz or {}).get("current_year") or {}).get("year_boundary", {}).get("as_of") or (f"{cy}-07-01" if cy else None)
    # Сохранённый пояс с городом нужен только для выбора при повторе часа.
    cmd = ["bazi.py", date, wall, gender] + (["--city", city] if city else []) + \
          ([f"UTC{off_s}"] if off_s else []) + (["--as-of", as_of] if as_of else []) + ["--json"]
    new = run_json(cmd)
    d = []
    corrected_offset = None
    if city:
        current = new["input"]["utc_offset"]
        if current != off:
            diff_paths(off, current, "input.utc_offset", d)
            corrected_offset = current
            off_s = format_offset(current)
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
    # jyotish
    jy = load(folder, "_jyotish.json")
    if jy and not (off_s and city):
        raise RuntimeError("_jyotish.json: для пересчёта необходимы город и смещение UTC")
    if jy:
        from geo import resolve
        lat, lon = resolve(city)
        das = jy.get("dasha_as_of_utc") or jy.get("dasha_as_of")
        cmd = ["jyotish.py", date, wall, str(lat), str(lon), off_s] + (["--as-of", das] if das else []) + ["--json"]
        new = run_json(cmd)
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
    for name, script in (("_hd.json", "hd.py"), ("_gene_keys.json", "gene_keys.py")):
        old = load(folder, name)
        if old and off_s:
            new = run_json([script, date, wall, off_s, "--json"])
            d = []
            _compare_fields(old, new, NATAL[name], d)
            d = _natal_only(d)
            if d:
                changes[name] = d
    # tibetan
    tb = load(folder, "_tibetan.json")
    if tb:
        ty = (tb.get("forces_year_relation") or {}).get("year")
        new = run_json(["tibetan.py", date] + (["--as-of", f"{ty}-07-01"] if ty else []) + ["--json"])
        d = []
        _compare_fields(tb, new, NATAL["_tibetan.json"], d)
        d = _natal_only(d)
        if d:
            changes["_tibetan.json"] = d
    # Окно — самостоятельная обязательная оговорка новых профилей. Старые чтения без
    # этого файла не считаем изменившимися только из-за расширения формата персиста.
    window = load(folder, "_time_window.json")
    if window is not None:
        new = run_json(window_command(window, corrected_offset))
        d = diff_paths(window, new)
        if d:
            changes["_time_window.json"] = d
    # Натальные исходники уже проверены выше; отдельно ловим изменения алгоритма
    # ретро-сигналов на тех же исходниках. Выбор ID человека не переписывается.
    if retro is not None:
        new = run_json(retro_command(folder, retro))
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

    # Не создаём и не открываем profiles/: load/run_json работают с копиями фикстур.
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
    calls = []

    def fake_run(cmd):
        calls.append(cmd)
        name = "_" + cmd[0].removesuffix(".py") + ".json"
        return copy.deepcopy(fresh[name])

    def check():
        with patch(__name__ + ".load", side_effect=lambda _f, name: copy.deepcopy(saved.get(name))), \
                patch(__name__ + ".run_json", side_effect=fake_run):
            return recheck("1990-05-15_Москва")

    status, changes = check()
    chk(status == "OK" and not changes, "пять карт и сохранённое окно без изменений — OK")
    cmd = next(c for c in calls if c[0] == "time_window.py")
    chk(cmd == ["time_window.py", "1990-05-15", "14:30", "55.75", "37.62", "4", "--span", "51", "--json"],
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
    cmd = next(c for c in calls if c[0] == "retro_signals.py")
    chk(cmd == ["retro_signals.py", "--bazi", os.path.join("1990-05-15_Москва", "_bazi.json"),
                "--jyotish", os.path.join("1990-05-15_Москва", "_jyotish.json"),
                "--as-of", "2026-11-17", "--years", "15", "--json"],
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
        and {c[0] for c in calls if "+3" in c} == {"jyotish.py", "gene_keys.py", "hd.py"}
        and next(c for c in calls if c[0] == "time_window.py")[5] == "3",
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
    folders = sorted(os.path.join(root, f) for f in os.listdir(root)
                     if os.path.isdir(os.path.join(root, f)) and os.path.exists(os.path.join(root, f, "_bazi.json")))
    if only:
        folders = [f for f in folders if os.path.basename(f) == only]
    stale, ok, errors, skipped, uptodate, superseded = [], [], [], [], [], []
    names = set(os.listdir(root))
    for f in folders:
        # старый 7-файловый профиль (/profile6), у которого уже есть свежий __3sys-прогон того же человека:
        # по правилу profile3 «Куда сохранять» его не редактируют — он заменён, а не устарел
        base = os.path.basename(f).split("__")[0]
        if os.path.exists(os.path.join(f, "7_synthesis.md")) and any(
                n.startswith(base + "__") and n.endswith("3sys") and n != os.path.basename(f) for n in names):
            superseded.append(f)
            continue
        date, fps = stamped_fingerprints(f)
        if not fps:
            reason = "без штампа"
        else:
            changed = sorted(k for k in cur.keys() | fps.keys() if fps.get(k) != cur.get(k))
            reason = f"штамп {date}, изменились: {', '.join(changed)}" if changed else None
        if reason is None and not do_all:
            uptodate.append(f)
            continue
        try:
            status, details = recheck(f, verbose)
        except Exception as e:  # noqa: BLE001
            errors.append((f, str(e)))
            continue
        if status == "SKIP":
            skipped.append((f, details))
        elif status == "CHANGED":
            stale.append((f, reason, details))
        else:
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
