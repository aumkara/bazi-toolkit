#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Tim
"""Валидатор раскладки инфографики на МНОГИХ рождениях (закрывает «проверено на одном»).
Для каждого рождения: гоняет 6 калькуляторов → JSON, строит все 23 SVG, эвристически
проверяет, не вылезает ли текст/элемент за viewBox. Печатает матрицу проблем.

Запуск: python3 validate_layouts.py [--check-only]   (без сохранения диагностических JSON)
"""
import json
import math
import os
import sys
import tempfile
from xml.etree import ElementTree

import infographics as ig
from chart_input import format_offset, parse_wall
from json_contract import check_header
from json_worker import JsonWorker
from timezones import historical_utc_offset
from geo import resolve

DIR = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(DIR, ".venv", "bin", "python")
TIMEOUT = 90

# Разнообразные рождения (стресс раскладки: разные сезоны/времена/пол/эпохи; города из БД).
BIRTHS = [
    ("1990-03-03", "15:00", "М", "Москва"),
    ("1990-07-22", "23:40", "Ж", "Москва"),   # лето, 子时-граница, ж
    ("1983-08-08", "14:00", "Ж", "Сочи"),      # лето, много Огня/Земли
    ("2002-09-09", "00:20", "М", "Екатеринбург"),  # полночь
    ("1968-11-30", "09:45", "Ж", "Москва"),    # осень, поздние удачи/даши
    ("1995-12-25", "18:10", "М", "Москва"),    # зима
    ("2010-02-03", "11:30", "Ж", "Москва"),    # у 立春 — стресс boundary
    ("1977-06-21", "04:15", "М", "Москва"),    # солнцестояние, раннее утро
]

# JSON-источник -> список функций инфографики, его потребляющих.
CHARTS = {
    "bazi": ["four_pillars_svg", "interactions_svg", "shensha_svg", "nayin_svg", "fragility_svg",
             "five_elements_svg", "wuxing_cycle_svg", "tiaohou_svg", "strength_gauge_svg",
             "ten_gods_svg", "luck_timeline_svg", "annual_year_svg", "dynamic_interactions_svg"],
    "hd": ["bodygraph_svg", "activations_svg", "fragility_hd_svg"],
    "jyotish": ["rashi_chart_svg", "dasha_timeline_svg"],
    "matrix": ["matrix_diamond_svg"],
    "tibetan": ["mewa_square_svg", "forces_svg"],
    "gene_keys": ["spectrum_svg", "spheres_overview_svg"],
}


def _decode(reply, name):
    code, stdout, stderr = reply
    if type(code) is not int or code != 0:
        raise RuntimeError(stderr.strip() or f"код выхода {code}")
    chart = json.loads(stdout)
    check_header(chart, name, allow_legacy=False)
    if "error" in chart:
        raise ValueError("вместо карты получена ошибка")
    return chart, stdout


def run_calcs(worker, date, time, gender, city, outdir):
    """По одному вызову CLI на карту. Для графиков используем уже проверенный JSON из памяти."""
    wall = parse_wall(date, time)
    off, _ = historical_utc_offset(city, *wall.timetuple()[:5])
    zone = format_offset(off)
    lat, lon = resolve(city)
    cmds = {
        "bazi": [date, time, gender, f"UTC{zone}", "--city", city],
        "hd": [date, time, zone],
        "jyotish": [date, time, str(lat), str(lon), zone],
        "matrix": [date],
        "tibetan": [date],
        "gene_keys": [date, time, zone],
    }
    out = {}
    for name, args in cmds.items():
        try:
            chart, raw = worker.request([name + ".py", args], TIMEOUT, lambda r: _decode(r, name))
            if outdir is not None:
                with open(os.path.join(outdir, f"{name}.json"), "x", encoding="utf-8") as file:
                    file.write(raw)
            out[name] = chart
        except TimeoutError:
            print(f"    ✗ {name}: нет ответа за {TIMEOUT} с")
        except Exception as exc:
            print(f"    ✗ {name}: {exc}")
    return out


def overflow(svg):
    """Эвристика: координаты/оценочная ширина текста за пределами viewBox → список проблем."""
    root = ElementTree.fromstring(svg)
    if root.tag not in ("svg", "{http://www.w3.org/2000/svg}svg"):
        return ["нет корневого элемента svg"]
    if "viewBox" not in root.attrib:
        return ["нет viewBox"]
    x0, y0, W, H = map(float, root.get("viewBox").split())
    if x0 != 0 or y0 != 0 or not (0 < W < math.inf and 0 < H < math.inf):
        return ["некорректный viewBox"]
    iss, MAR = [], 3.0

    def bounds(label, left, top, right, bottom):
        if not -MAR <= left <= right <= W + MAR:
            iss.append(f"{label} x[{left:.0f}..{right:.0f}] vs W={W:.0f}")
        if not -MAR <= top <= bottom <= H + MAR:
            iss.append(f"{label} y[{top:.0f}..{bottom:.0f}] vs H={H:.0f}")

    for el in root.iter():
        tag = el.tag.rpartition("}")[2]
        if tag == "text":
            content = "".join(el.itertext())
            x, y = float(el.get("x", 0)), float(el.get("y", 0))
            w = len(content) * float(el.get("font-size", 11)) * 0.58
            anchor = el.get("text-anchor")
            lo = x - w / 2 if anchor == "middle" else x - w if anchor == "end" else x
            bounds(f"текст «{content[:16]}»", lo, y, lo + w, y)
        elif tag == "rect":
            x, y = float(el.get("x", 0)), float(el.get("y", 0))
            bounds(tag, x, y, x + float(el.get("width", 0)), y + float(el.get("height", 0)))
        elif tag == "circle":
            x, y, r = float(el.get("cx", 0)), float(el.get("cy", 0)), float(el.get("r", 0))
            bounds(tag, x - r, y - r, x + r, y + r)
        elif tag == "line":
            for i in ("1", "2"):
                x, y = float(el.get("x" + i, 0)), float(el.get("y" + i, 0))
                bounds(tag, x, y, x, y)
        elif tag == "polygon":
            coords = el.get("points", "").replace(",", " ").split()
            if len(coords) < 6 or len(coords) % 2:
                iss.append("некорректные точки polygon")
            for x, y in zip(coords[::2], coords[1::2]):
                x, y = float(x), float(y)
                bounds(tag, x, y, x, y)
    return iss


def validate(worker, tmp):
    total_issues, checked, chart_fail = 0, 0, {}
    expected = len(BIRTHS) * sum(map(len, CHARTS.values()))
    for bi, (date, time, gender, city) in enumerate(BIRTHS):
        print(f"\n=== [{bi}] {date} {time} {gender} {city} ===")
        outdir = os.path.join(tmp, str(bi)) if tmp else None
        if outdir:
            os.mkdir(outdir)
        charts = run_calcs(worker, date, time, gender, city, outdir)
        for src, fns in CHARTS.items():
            if src not in charts:
                print(f"    ✗ {src}: нет карты для {len(fns)} графиков")
                continue
            for fn in fns:
                try:
                    svg = getattr(ig, fn)(charts[src])
                    iss = overflow(svg)
                    checked += 1
                except Exception as e:
                    print(f"    ✗ {fn}: ИСКЛЮЧЕНИЕ {e}")
                    chart_fail[fn] = chart_fail.get(fn, 0) + 1
                    continue
                if iss:
                    total_issues += len(iss)
                    chart_fail[fn] = chart_fail.get(fn, 0) + 1
                    print(f"    ⚠ {fn}: " + "; ".join(iss[:4]) + (" …" if len(iss) > 4 else ""))
    print(f"\n══════ ИТОГ: {total_issues} проблем раскладки; проверено SVG: {checked}/{expected}")
    if chart_fail:
        print(f"Графики с проблемами: {sorted(chart_fail.items(), key=lambda x: -x[1])}")
    return int(not expected or checked != expected or total_issues != 0)


def main():
    tmp = None if "--check-only" in sys.argv else tempfile.mkdtemp(prefix="validate_")
    command = [PY if os.path.exists(PY) else sys.executable, "-B", "mcp_worker.py", "--layouts"]
    with JsonWorker(command, DIR) as worker:
        result = validate(worker, tmp)
    if tmp:
        print(f"JSON-ы рождений: {tmp}")
    return result


if __name__ == "__main__":
    sys.exit(main())
