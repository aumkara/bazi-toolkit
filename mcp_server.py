#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Tim
"""mcp_server.py — MCP-сервер над калькуляторами проекта (issue #21).

Сервер (stdio) отдаёт любому MCP-клиенту (OpenCode, Claude Desktop, Cursor…) те же JSON, что получают
скиллы через CLI. Для подключения калькуляторы последовательно вызываются в одном отдельном процессе
под `.venv/bin/python`. В ответе — `--json` калькулятора (включая все honesty-поля:
boundary_warnings, tz_note, conventions, fragile_activations, losar…). Образец — cantian-ai/bazi-mcp и
bazaar-of-fates (docs/related_projects.md §4 п. 6).

Запуск (stdio):           .venv/bin/python mcp_server.py
Самопроверка:             .venv/bin/python mcp_server.py --selftest   (функции + протокол в памяти и по stdio, если mcp установлен)
Ошибки: функции-инструменты возвращают {"error": текст, "kind": input|internal} (так их читает веб-страница), а для
MCP-клиента обёртка _as_tool превращает отказ в результат с isError=true.
Подключение в OpenCode:   opencode mcp add bazi --global -- /abs/path/.venv/bin/python /abs/path/mcp_server.py (см. README)
Зависимость: pip install "mcp>=2" (в .venv проекта; не входит в requirements.txt — ставится по желанию).
"""
import json
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any, Literal, get_args
from chart_input import checked_offset, format_offset, parse_clock, parse_date, parse_wall
from cli_errors import InputError
from json_contract import SchemaError, check_header, versioned

DIR = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(DIR, ".venv", "bin", "python")
if not os.path.exists(PY):
    PY = sys.executable


TIMEOUT = 300   # секунд на один расчёт
Gender = Literal["М", "Ж", "м", "ж", "M", "F", "m", "f", "male", "female", "мужской", "женский"]
_worker = ContextVar("mcp_calculator", default=None)


@asynccontextmanager
async def _lifespan(server):
    """Процесс запускается при первом расчёте и закрывается вместе с подключением."""
    from json_worker import JsonWorker

    with JsonWorker([PY, "-B", os.path.join(DIR, "mcp_worker.py")], DIR) as worker:
        yield worker


def _decode(reply):
    if (not isinstance(reply, list) or len(reply) != 3 or type(reply[0]) is not int
            or not isinstance(reply[1], str) or not isinstance(reply[2], str)):
        raise RuntimeError("некорректный ответ процесса расчёта")
    return subprocess.CompletedProcess([], *reply)


def _run(script: str, args: list[str]) -> dict[str, Any]:
    """Запустить калькулятор и вернуть его JSON. Отказ — словарь {"error": текст, "kind": input|internal}:
    так его читают и веб-страница, и MCP (там он превращается в результат с isError, см. _as_tool)."""
    try:
        worker = _worker.get()
        if worker is None:
            # Прямые вызовы Python, включая многопоточный web.py, остаются разовыми CLI.
            p = subprocess.run([PY, os.path.join(DIR, script), *args, "--json"],
                               capture_output=True, text=True, cwd=DIR, timeout=TIMEOUT)
        else:
            p = worker.request([script, args], TIMEOUT, _decode)
    except (subprocess.TimeoutExpired, TimeoutError):
        return {"error": f"{script} не ответил за {TIMEOUT} с", "kind": "internal", "script": script}
    except (OSError, RuntimeError, UnicodeError) as exc:
        return {"error": f"{script}: сбой процесса расчёта: {exc}", "kind": "internal", "script": script}
    try:
        data = json.loads(p.stdout) if p.stdout.strip() else None
    except json.JSONDecodeError:
        data = None
    if isinstance(data, dict):
        expected = "cli_error" if p.returncode else script.removesuffix(".py")
        try:
            check_header(data, expected, allow_legacy=False)
        except SchemaError as exc:
            return {"error": str(exc), "kind": "internal", "script": script}
    if p.returncode != 0:
        # калькуляторы сообщают об ошибке по контракту cli_errors: конверт {"error": {kind, message}} + код 2/1
        env = data.get("error") if isinstance(data, dict) else None
        if isinstance(env, dict) and env.get("message"):
            return {"error": env["message"], "kind": env.get("kind", "internal"), "script": script}
        return {"error": p.stderr.strip()[-600:] or f"{script} завершился с кодом {p.returncode}",
                "kind": "input" if p.returncode == 2 else "internal", "script": script}
    if not isinstance(data, dict):
        return {"error": "калькулятор вернул не JSON", "kind": "internal", "script": script, "stdout": p.stdout[:300]}
    return data


def _tz_args(city: str | None, utc_offset: float | None) -> list[str]:
    args = ["--city", city] if city else []
    if utc_offset is not None:
        args.append("UTC" + format_offset(utc_offset))
    return args


def _moment_args(value):
    """Момент MCP обязателен: никакие его части не должны стать флагами CLI."""
    try:
        day, clock = value.split()
        parse_wall(day, clock)
    except (ValueError, InputError, AttributeError) as exc:
        raise InputError("datetime_local — нужны действительные дата и время «ГГГГ-ММ-ДД ЧЧ:ММ»") from exc
    return [day, clock]


# ── инструменты (чистые функции — их же дёргает --selftest) ───────────────────────────────────────

def bazi_chart(date: str, time: str | None = None, *, gender: Gender, city: str | None = None,
               utc_offset: float | None = None, as_of: str | None = None) -> dict[str, Any]:
    """Карта Ба Цзы (八字): четыре столпа по точному 节气, скрытые стволы, 10 божеств, сила ХД, 用神/忌神, 调候,
    空亡, Шэнь Ша, столпы удачи, текущий год и динамика; honesty-поля boundary_warnings/tz_note/conventions.
    date ГГГГ-ММ-ДД; time ЧЧ:ММ (без времени — три столпа); gender М|Ж обязателен; city (предпочтительно: исторический
    пояс + истинное солнечное время) или utc_offset; при повторе часа нужны оба.
    as_of ГГГГ-ММ-ДД — прогнозный год/удача на дату."""
    if gender not in get_args(Gender):
        return {"error": "gender: укажи пол М или Ж", "kind": "input"}
    if not city and utc_offset is None:
        return {"error": "нужен city или utc_offset — без пояса Ба Цзы не считаем (issue #9)", "kind": "input"}
    try:
        parse_date(date)
        if time is not None:
            parse_clock(time)
        if as_of is not None:
            parse_date(as_of)
        if utc_offset is not None:
            checked_offset(utc_offset)
    except (ValueError, InputError) as exc:
        return {"error": str(exc), "kind": "input"}
    args = [date] + ([time] if time else []) + [gender] + _tz_args(city, utc_offset) + (["--as-of", as_of] if as_of else [])
    return _run("bazi.py", args)


def historical_utc_offset(city: str, date: str, time: str | None = None,
                          utc_offset: float | None = None) -> dict[str, Any]:
    """Исторический UTC-оффсет и координаты города на дату и местное время ЧЧ:ММ.
    Без времени — на полдень. При повторе часа уточни utc_offset. NOTE с «⚠» обязательна."""
    from geo import resolve
    from timezones import historical_utc_offset as offset_at, resolve_city
    try:
        if utc_offset is not None:
            checked_offset(utc_offset)
        day = parse_date(date)
        clock = parse_clock(time) if time is not None else None
        hh, mm = (clock.hour, clock.minute) if clock else (None, 0)
        off, note = offset_at(city, day.year, day.month, day.day, hh, mm, utc_offset=utc_offset)
        city, _ = resolve_city(city)
        lat, lon = resolve(city)
    except (ValueError, LookupError, OverflowError, InputError) as exc:
        return {"error": str(exc), "kind": "input"}
    return versioned("historical_utc_offset", {"city": city, "utc_offset": off, "note": note, "lat": lat, "lon": lon})


def _place(city, date, time, lat, lon, utc_offset):
    """city → (lat, lon, utc_offset, tz_note) через historical_utc_offset; без city — как передано."""
    try:
        parse_wall(date, time)
        if utc_offset is not None:
            checked_offset(utc_offset)
    except (InputError, ValueError) as exc:
        return None, None, None, str(exc)
    if city:
        if lat is not None or lon is not None:
            return None, None, None, "выбери city либо координаты lat и lon"
        r = historical_utc_offset(city, date, time, utc_offset)
        if "error" in r:
            return None, None, None, r["error"]
        return r["lat"], r["lon"], r["utc_offset"], r.get("note")
    return lat, lon, utc_offset, None


def _with_tz_note(res, note):
    if note and isinstance(res, dict) and "error" not in res:
        res.setdefault("input", {})["tz_note"] = note
    return res


def jyotish_chart(date: str, time: str, lat: float | None = None, lon: float | None = None, utc_offset: float | None = None,
                  city: str | None = None, as_of: str | None = None) -> dict[str, Any]:
    """Джйотиш: Лагна, 9 грах по раши/накшатрам/домам, Вимшоттари даша, йоги, тропический «западный взгляд».
    Лахири, знаковые дома, средний Раху (conventions в ответе). Место: city (исторический пояс + координаты из базы)
    или lat/lon/utc_offset явно. При повторе часа передай и city, и utc_offset.
    as_of: ГГГГ-ММ-ДД (00:00 UTC) или момент ISO 8601 с T. Вне шкалы обе даши равны null."""
    lat, lon, utc_offset, note = _place(city, date, time, lat, lon, utc_offset)
    if lat is None or lon is None or utc_offset is None:
        return {"error": note or "нужны city или lat+lon+utc_offset", "kind": "input"}
    args = [date, time, str(lat), str(lon), format_offset(utc_offset)]
    if as_of is not None:
        args.extend(["--as-of", as_of])
    return _with_tz_note(_run("jyotish.py", args), note)


def human_design_chart(date: str, time: str, utc_offset: float | None = None, city: str | None = None) -> dict[str, Any]:
    """Дизайн Человека: Тип, Стратегия, Авторитет, Профиль, центры, каналы, крест, PHS; fragile_activations
    (хрупкость к минутам), convention_warnings (узлы true/mean). Пояс: city или utc_offset, при повторе часа нужны оба."""
    _, _, utc_offset, note = _place(city, date, time, None, None, utc_offset)
    if utc_offset is None:
        return {"error": note or "нужны city или utc_offset", "kind": "input"}
    return _with_tz_note(_run("hd.py", [date, time, format_offset(utc_offset)]), note)


def gene_keys_profile(date: str, time: str, utc_offset: float | None = None, city: str | None = None) -> dict[str, Any]:
    """Генные Ключи: 11 сфер Голограммы, Тень → Дар → Сиддхи, программные партнёры; spectrum_provenance.
    Пояс: city или utc_offset, при повторе часа нужны оба."""
    _, _, utc_offset, note = _place(city, date, time, None, None, utc_offset)
    if utc_offset is None:
        return {"error": note or "нужны city или utc_offset", "kind": "input"}
    return _with_tz_note(_run("gene_keys.py", [date, time, format_offset(utc_offset)]), note)


def bazi_find_dates(year_pillar: str, month_pillar: str, day_pillar: str, hour_pillar: str | None = None,
                    year_from: int = 1900, year_to: int = 2100, utc_offset: float = 8) -> dict[str, Any]:
    """Обратный поиск по столпам Ба Цзы (ректификация): даты (и двухчасовые окна, если дан час), когда бывают
    заданные 干支 — год каждые 60 лет, месяц по точным 节, день по 60-дневному циклу. Несогласованные столпы
    (五虎遁/五鼠遁) → пустой список с причиной. Столпы — иероглифами, например «庚午» «辛巳» «庚辰» «癸未»."""
    args = [year_pillar, month_pillar, day_pillar]
    if hour_pillar is not None:
        args.append(hour_pillar)
    if any(len(pillar) != 2 for pillar in args):
        return {"error": "каждый столп задаётся двумя иероглифами", "kind": "input"}
    try:
        args.extend(["--from", str(year_from), "--to", str(year_to), "UTC" + format_offset(utc_offset)])
    except InputError as exc:
        return {"error": str(exc), "kind": "input"}
    return _run("bazi_reverse.py", args)


def tibetan_year(date: str, as_of: str | None = None) -> dict[str, Any]:
    """Джунгци (тибетская): знак года (животное + стихия), Меуа, 5 сил, обструктивные годы; граница года по
    фактическому Лосару (Пхугпа) — losar.bazi_divergence, alt_if_before_losar."""
    return _run("tibetan.py", [date] + (["--as-of", as_of] if as_of else []))


def qimen_board(datetime_local: str, utc_offset: float, method: str = "chaibu") -> dict[str, Any]:
    """Ци Мэнь Дунь Цзя: доска 9 дворцов на момент (时家, 转盘) — 地盘/天盘/九星/八门/八神, 值符/值使;
    meta.conventions. datetime_local — «ГГГГ-ММ-ДД ЧЧ:ММ»; method — chaibu (拆补, сверен с kinqimen) | zhirun
    (置闰 超神接气; в ответе meta.ju_term и meta.chaojie)."""
    try:
        parts = _moment_args(datetime_local)
        zone = "UTC" + format_offset(utc_offset)
    except InputError as exc:
        return {"error": str(exc), "kind": "input"}
    return _run("qimen.py", [*parts, zone, "--method", method])


def ziwei_chart(lunar_year: int, lunar_month: int, lunar_day: int, hour: int, gender: Gender) -> dict[str, Any]:
    """Цзы Вэй Доу Шу по ЛУННОЙ дате: 命宫, 身宫, 五行局, 12 дворцов с главными/вспомогательными звёздами и 四化
    (сверено с iztro). hour — час 0–23 местного времени; gender М|Ж обязателен."""
    if gender not in get_args(Gender):
        return {"error": "gender: укажи пол М или Ж", "kind": "input"}
    gender = {"мужской": "М", "женский": "Ж"}.get(gender, gender)
    return _run("ziwei.py", ["--lunar", str(lunar_year), str(lunar_month), str(lunar_day), str(hour), gender])


def meihua_cast(numbers: list[int] | None = None, datetime_local: str | None = None, lunar: list[int] | None = None,
                minutes_mode: bool = False, month: int | None = None) -> dict[str, Any]:
    """Мэй Хуа И Шу (梅花易数): гексаграмма по 2–3 числам (numbers) ИЛИ по моменту datetime_local «ГГГГ-ММ-ДД ЧЧ:ММ»
    (лунная дата — lunar-python, либо lunar=[год, месяц, день] явно). Отдаёт 本卦/变卦/互卦/错卦/综卦, 动爻, 体/用 и их
    отношение, 卦气 (month — лунный месяц для расчёта по числам). minutes_mode — современное расширение (помечается)."""
    if numbers is not None:
        if datetime_local is not None or lunar is not None or minutes_mode:
            return {"error": "выбери числа либо расчёт по моменту", "kind": "input"}
        args = ["--numbers", *map(str, numbers)] + (["--month", str(month)] if month is not None else [])
    elif datetime_local:
        if month is not None or (lunar is not None and len(lunar) != 3):
            return {"error": "для момента допустима лунная дата [год, месяц, день]", "kind": "input"}
        try:
            d, t = _moment_args(datetime_local)
        except InputError as exc:
            return {"error": str(exc), "kind": "input"}
        args = ["--time", d, t] + (["--lunar", *map(str, lunar)] if lunar else []) + (["--minutes"] if minutes_mode else [])
    else:
        return {"error": "нужны numbers или datetime_local", "kind": "input"}
    return _run("meihua.py", args)


TOOLS = [bazi_chart, historical_utc_offset, jyotish_chart, human_design_chart, gene_keys_profile, tibetan_year,
         qimen_board, ziwei_chart, meihua_cast, bazi_find_dates]


def _selftest() -> int:
    ok = True
    r = historical_utc_offset("Москва", "1990-05-15"); ok &= r.get("utc_offset") == 4; print("✓" if r.get("utc_offset") == 4 else "✗", "historical_utc_offset Москва 1990 →", r.get("utc_offset"), r.get("lat"), r.get("lon"))
    r = bazi_chart("1990-05-15", "14:30", gender="М", city="Москва"); good = r.get("pillars", {}).get("day", {}).get("name") == "庚辰"; ok &= good; print("✓" if good else "✗", "bazi_chart день", r.get("pillars", {}).get("day", {}).get("name"), "| conventions:", bool(r.get("conventions")))
    r = bazi_chart("1990-05-15", "14:30", gender="М"); good = "error" in r; ok &= good; print("✓" if good else "✗", "bazi_chart без пояса → ошибка:", r.get("error", "")[:40])
    for gender, label, direction in (("М", "мужской", "forward"), ("Ж", "женский", "reverse")):
        bz = bazi_chart("1990-05-15", gender=gender, city="Москва")
        zw = ziwei_chart(1990, 4, 15, 14, gender=gender)
        good = (bz.get("input", {}).get("gender") == zw.get("raw", {}).get("gender") == label
                and bz["luck_pillars"]["direction"] == direction and bz["pillars"]["hour"]["name"] is None)
        ok &= good
        print("✓" if good else "✗", f"пол {gender} передан обоим калькуляторам, без часа — три столпа, удача {direction}")
    good = (bazi_chart("1990-05-15", gender="", city="Москва").get("kind") == "input"
            and ziwei_chart(1990, 4, 15, 14, gender="").get("kind") == "input")
    ok &= good
    print("✓" if good else "✗", "оба калькулятора отклоняют пустой gender")
    r = jyotish_chart("1990-05-15", "14:30", 55.75, 37.62, 4); good = r.get("lagna", {}).get("rashi") == "Лев"; ok &= good; print("✓" if good else "✗", "jyotish_chart Лагна", r.get("lagna", {}).get("rashi"))
    r = human_design_chart("1990-05-15", "14:30", 4); good = r.get("type") == "Проектор" and r.get("profile") == "6/2"; ok &= good; print("✓" if good else "✗", "human_design_chart", r.get("type"), r.get("profile"))
    r = gene_keys_profile("1990-05-15", "14:30", 4); good = "spheres" in r; ok &= good; print("✓" if good else "✗", "gene_keys_profile spheres:", len(r.get("spheres", [])) if isinstance(r.get("spheres"), (list, dict)) else r.get("error"))
    r = tibetan_year("1990-05-15"); good = "year_sign" in r; ok &= good; print("✓" if good else "✗", "tibetan_year", r.get("year_sign"))
    r = qimen_board("2026-04-08 14:30", 8); good = r.get("meta", {}).get("ju") == 4; ok &= good; print("✓" if good else "✗", "qimen_board 局", r.get("meta", {}).get("ju"))
    r = ziwei_chart(1990, 4, 15, 14, "М"); good = r.get("zi_wei", {}).get("branch") == "辰"; ok &= good; print("✓" if good else "✗", "ziwei_chart 紫微", r.get("zi_wei", {}).get("branch"))
    r = meihua_cast(numbers=[17, 29]); good = r.get("ben_gua", {}).get("number") == 44; ok &= good; print("✓" if good else "✗", "meihua_cast 17 29 →", r.get("ben_gua", {}).get("number"), r.get("ben_gua", {}).get("name"))
    r = human_design_chart("1990-05-15", "14:30", city="Москва"); good = r.get("type") == "Проектор" and "UTC+4" in (r.get("input", {}).get("tz_note") or ""); ok &= good; print("✓" if good else "✗", "human_design_chart city=Москва →", r.get("type"), "| tz_note:", (r.get("input", {}).get("tz_note") or "")[:40])
    r = jyotish_chart("1990-05-15", "14:30", city="Москва"); good = r.get("lagna", {}).get("rashi") == "Лев"; ok &= good; print("✓" if good else "✗", "jyotish_chart city=Москва → Лагна", r.get("lagna", {}).get("rashi"))
    r = bazi_find_dates("庚午", "辛巳", "庚辰", "癸未", 1980, 2000, 4); good = [m["date"] for m in r.get("matches", [])] == ["1990-05-15"]; ok &= good; print("✓" if good else "✗", "bazi_find_dates 庚午 辛巳 庚辰 癸未 →", [(m["date"], m["hours"]) for m in r.get("matches", [])])
    r = qimen_board("2026-04-08 14:30", 5.5); good = r.get("input", {}).get("utc_offset") == 5.5; ok &= good; print("✓" if good else "✗", "qimen_board дробный пояс UTC+5.5 →", r.get("input", {}).get("utc_offset"))
    r = ziwei_chart(1990, 13, 15, 14, "М"); good = r.get("kind") == "input" and "месяц" in r.get("error", ""); ok &= good; print("✓" if good else "✗", "ziwei_chart лунный месяц 13 → отказ:", r.get("error", "")[:50])
    ok &= _selftest_protocol()
    print("mcp_server --selftest:", "ЗЕЛЕНО ✓" if ok else "КРАСНОЕ ✗")
    return 0 if ok else 1


def _as_tool(fn):
    """Обёртка инструмента для MCP: отказ калькулятора ({"error": …}) и кривые аргументы становятся ToolError —
    клиент получает результат с isError=true и текстом причины, а не «успешный» JSON с ключом error."""
    import functools
    from mcp.server.mcpserver.exceptions import ToolError

    @functools.wraps(fn)
    def tool(*args, **kwargs):
        try:
            result = fn(*args, **kwargs)
        except (ValueError, TypeError, KeyError) as exc:
            raise ToolError(f"неверные аргументы: {exc}") from exc
        if isinstance(result, dict) and "error" in result:
            raise ToolError(str(result["error"]))
        return result
    return tool


def build_server():
    """Собрать MCP-сервер (без запуска транспорта) — его же поднимает в памяти --selftest."""
    from mcp.server.mcpserver import MCPServer
    from mcp.types import ToolAnnotations

    class CalculatorServer(MCPServer):
        async def call_tool(self, name, arguments, context=None):
            # По stdio обработчик запроса может не наследовать ContextVar из lifespan.
            # SDK передаёт объект подключения в контексте самого запроса.
            worker = context.request_context.lifespan_context if context is not None else None
            token = _worker.set(worker)
            try:
                return await super().call_tool(name, arguments, context)
            finally:
                _worker.reset(token)

    server = CalculatorServer(name="bazi", lifespan=_lifespan, log_level="WARNING", instructions=(
        "Калькуляторы китайской и ведической метафизики (Swiss Ephemeris). Считает код; интерпретация — за "
        "клиентом. Для bazi_chart и ziwei_chart нужен явный gender (М или Ж), при отсутствии уточни у пользователя. "
        "Пояс для Ба Цзы задавай городом (historical_utc_offset/city) — исторические пояса СССР и "
        "истинное солнечное время учитываются сами. Все оговорки (boundary_warnings, tz_note, conventions, "
        "fragile_activations, losar.*) — обязательная часть чтения."))
    # все инструменты — чистые локальные расчёты: ничего не меняют, в сеть не ходят
    hints = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
    for fn in TOOLS:
        server.tool(annotations=hints)(_as_tool(fn))
    return server


def _selftest_protocol() -> bool:
    """Проверка через сам протокол MCP (клиент и сервер в памяти): список инструментов, схемы, успех и isError."""
    try:
        import anyio
        from mcp import Client, StdioServerParameters
    except ImportError:
        from check_status import report_skip
        reason = "пакет mcp недоступен — проверка по протоколу пропущена"
        print(f"~ {reason} (pip install 'mcp>=2')")
        report_skip(reason, partial=True)
        return True
    import logging
    logging.getLogger("mcp").setLevel(logging.WARNING)   # ожидаемые отказы инструментов не шумят в выводе проверки
    ok = True

    def chk(cond, label):
        nonlocal ok
        ok &= bool(cond)
        print(("✓" if cond else "✗"), label)

    async def go():
        async with Client(build_server()) as client:
            tools = (await client.list_tools()).tools
            names = sorted(t.name for t in tools)
            chk(names == sorted(fn.__name__ for fn in TOOLS), f"MCP tools/list: {len(tools)} инструментов, имена совпадают с TOOLS")
            chk(all(t.input_schema.get("type") == "object" and t.description for t in tools), "у каждого инструмента есть описание и схема входа")
            chk(all(t.annotations and t.annotations.read_only_hint and t.annotations.open_world_hint is False for t in tools),
                "аннотации: только чтение, без выхода в сеть")
            bazi = next(t for t in tools if t.name == "bazi_chart")
            chk(set(bazi.input_schema.get("required", [])) == {"date", "gender"} and "city" in bazi.input_schema["properties"],
                "схема bazi_chart: обязательны date и gender, time можно опустить")
            for name, params in (("bazi_chart", {"date": "1990-05-15", "city": "Москва"}),
                                 ("ziwei_chart", {"lunar_year": 1990, "lunar_month": 4, "lunar_day": 15, "hour": 14})):
                schema = next(t.input_schema for t in tools if t.name == name)
                chk("gender" in schema["required"] and "default" not in schema["properties"]["gender"],
                    f"{name}: gender обязателен и без значения по умолчанию")
                for extra in ({}, {"gender": ""}, {"gender": None}, {"gender": "неизвестно"}):
                    r = await client.call_tool(name, {**params, **extra})
                    chk(r.is_error and "gender" in r.content[0].text and not r.structured_content,
                        f"MCP {name}: {extra} → ошибка gender")
                r = await client.call_tool(name, {**params, "gender": "Ж"})
                field = "input" if name == "bazi_chart" else "raw"
                chk(not r.is_error and (r.structured_content or {}).get(field, {}).get("gender") == "женский",
                    f"MCP {name}: явный gender=Ж дошёл до карты")
            r = await client.call_tool("bazi_chart", {"date": "1990-05-15", "time": "14:30", "gender": "М", "city": "Москва"})
            chart = r.structured_content or {}
            chk(not r.is_error and chart.get("schema") == "bazi" and chart.get("schema_version") == 1
                and chart.get("pillars", {}).get("day", {}).get("name") == "庚辰",
                "MCP bazi_chart → structuredContent bazi v1 со столпом дня 庚辰, isError=false")
            r = await client.call_tool("bazi_chart", {"date": "1990-05-15", "time": "14:30", "gender": "М"})
            chk(r.is_error and "city" in r.content[0].text, f"MCP bazi_chart без пояса → isError=true: {r.content[0].text[:50]}")
            r = await client.call_tool("bazi_chart", {"date": "1990-05-15", "time": "14:30", "gender": "М", "city": "Нетакого"})
            chk(r.is_error and "не найден" in r.content[0].text, f"MCP неизвестный город → isError=true: {r.content[0].text[:50]}")
            r = await client.call_tool("qimen_board", {"datetime_local": "2026-04-08 14:30", "utc_offset": 5.5})
            chk(not r.is_error and (r.structured_content or {}).get("input", {}).get("utc_offset") == 5.5, "MCP qimen_board с дробным поясом UTC+5.5 считается")
            for moment in ("без-времени", "abc def", "2026-04-08 1430", "--json --json"):
                r = await client.call_tool("qimen_board", {"datetime_local": moment, "utc_offset": 3})
                chk(r.is_error and "ГГГГ-ММ-ДД" in r.content[0].text, f"MCP неверный момент {moment!r} → isError=true")
        # настоящий процесс по stdio: stdout сервера чист для протокола, запуск и завершение проходят штатно
        async with Client(StdioServerParameters(command=PY, args=[os.path.abspath(__file__)], cwd=DIR)) as client:
            tools = (await client.list_tools()).tools
            r = await client.call_tool("historical_utc_offset", {"city": "Москва", "date": "1990-05-15"})
            result = r.structured_content or {}
            chk(len(tools) == len(TOOLS) and not r.is_error and result.get("utc_offset") == 4
                and result.get("schema") == "historical_utc_offset" and result.get("schema_version") == 1,
                f"MCP по stdio (отдельный процесс): {len(tools)} инструментов, historical_utc_offset v1 → UTC+4")
            r = await client.call_tool("meihua_cast", {"numbers": [17, 29]})
            chk(not r.is_error and (r.structured_content or {}).get("ben_gua", {}).get("number") == 44,
                "MCP по stdio: расчёт через отдельный процесс → гексаграмма 44")

    anyio.run(go)
    return ok


def main() -> int:
    if "--selftest" in sys.argv:
        return _selftest()
    try:
        server = build_server()
    except ImportError:
        print("Нужен пакет mcp ≥ 2: .venv/bin/pip install 'mcp>=2'", file=sys.stderr)
        return 2
    server.run("stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
