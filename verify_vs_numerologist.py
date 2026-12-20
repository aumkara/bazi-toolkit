#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Tim
"""verify_vs_numerologist.py — второй, независимый от iztro оракул для ziwei.py: `ziwei_cli.py` из
FANzR-arch/Numerologist_skills (Python, только lunar_python; свои таблицы 安星 по 三合-школе, ruleset ziwei-sanhe-v1).
Issue #31. Контекст: все найденные JS-проекты (iztro, ziwei-doushu, mingpan) делят одно ядро iztro — это первая
реализация с другим кодом.

Сверяется по батарее лунных дат (без 子-часа и без 闰月 — там школы расходятся): 命宫, 身宫, 五行局, стволы дворцов,
14 главных звёзд, 四化 года, вспомогательные звёзды из числа тех, что считает ziwei.py (左辅 右弼 文昌 文曲 天魁 天钺
禄存 擎羊 陀罗). Имя дворца 事业 ≡ 官禄.
Лицензии у репозитория нет → исходники не вендорятся. При первом запуске скачиваются ziwei_cli.py и calendar_core.py
одной ревизии в ~/.cache/bazi-oracles/numerologist/. Оба файла проверяются по SHA-256 перед использованием.
Нужен lunar-python из .venv (requirements-dev). Без него и без доступа к исходникам — пропуск, с --require — ошибка.

Запуск: .venv/bin/python verify_vs_numerologist.py [N=60] [--seed 20261109] [--require]
"""
import hashlib
import json
import os
import random
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

DIR = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(DIR, ".venv", "bin", "python")
if not os.path.exists(PY):
    PY = sys.executable
REVISION = "54e4b9808a0e2a2b8f69a02ed8359551c08184d4"
CACHE = Path.home() / ".cache" / "bazi-oracles" / "numerologist" / REVISION
URL = f"https://raw.githubusercontent.com/FANzR-arch/Numerologist_skills/{REVISION}/ziwei-doushu/scripts/"
SHA256 = {
    "ziwei_cli.py": "eca7e3dca9857e39258518964ef18a747d1eddab8a612aaa37e79758ea7a50df",
    "calendar_core.py": "8541d2ecebda98ab2392ef606710a9eb449cb56face7ab75698b55aa4ceb4857",
}
CLI_TIMEOUT = 15
PALACE_ALIAS = {"官禄": "事业"}
MINOR_WE_HAVE = {"左辅", "右弼", "文昌", "文曲", "天魁", "天钺", "禄存", "擎羊", "陀罗"}


def skip(msg):
    if "--require" in sys.argv:
        print(f"verify_vs_numerologist: {msg} — оракул обязателен, exit 2"); sys.exit(2)
    print(f"verify_vs_numerologist: {msg} — оракул пропущен"); sys.exit(0)


def source(name):
    path = CACHE / name
    cached = path.is_file()
    if cached:
        raw = path.read_bytes()
    else:
        try:
            with urllib.request.urlopen(URL + name, timeout=30) as r:
                raw = r.read()
        except OSError as e:
            skip(f"не скачать {name}: {e}")
    if hashlib.sha256(raw).hexdigest() != SHA256[name]:
        raise RuntimeError(f"не совпадает SHA-256: {path if cached else URL + name}")
    if not cached:
        CACHE.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
            new = Path(tmp) / name
            new.write_bytes(raw)
            new.replace(path)
    return raw


def ensure(directory):
    try:
        subprocess.run([PY, "-c", "import lunar_python"], check=True, capture_output=True, timeout=CLI_TIMEOUT)
    except subprocess.CalledProcessError:
        skip("lunar-python не установлен в .venv")
    # Запускаем только проверенную пару, без посторонних модулей и старых .pyc из кеша.
    for name in SHA256:
        (directory / name).write_bytes(source(name))
    return directory / "ziwei_cli.py"


def theirs(cli, y, m, d, h, male):
    with tempfile.TemporaryDirectory() as td:
        inp = os.path.join(td, "in.json"); out = os.path.join(td, "out.json")
        with open(inp, "w", encoding="utf-8") as f:
            json.dump({"calendar_type": "lunar", "birth_time": {"year": y, "month": m, "day": d, "hour": h, "minute": 0},
                       "gender": "male" if male else "female"}, f)
        p = subprocess.run([PY, "-B", cli, "--input", inp, "--output", out],
                           capture_output=True, text=True, timeout=CLI_TIMEOUT)
        if p.returncode:
            detail = p.stderr.strip() or (Path(out).read_text(encoding="utf-8") if os.path.isfile(out) else "")
            raise RuntimeError(f"ziwei_cli.py: код {p.returncode}: {detail[-400:]}")
        data = json.loads(Path(out).read_text(encoding="utf-8"))
        if "error" in data:
            raise RuntimeError(data["error"])
        return data["chart"]


def ours(y, m, d, h, male):
    p = subprocess.run([PY, os.path.join(DIR, "ziwei.py"), "--lunar", str(y), str(m), str(d), str(h), "М" if male else "Ж", "--json"],
                       capture_output=True, text=True, cwd=DIR, check=True, timeout=CLI_TIMEOUT)
    return json.loads(p.stdout)


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    n = int(args[0]) if args else 60
    seed = int(sys.argv[sys.argv.index("--seed") + 1]) if "--seed" in sys.argv else 20261109
    try:
        with tempfile.TemporaryDirectory() as td:
            return compare(ensure(Path(td)), n, seed)
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as e:
        print(f"verify_vs_numerologist: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


def compare(cli, n, seed):
    if n < 1:
        raise ValueError("нужна хотя бы одна карта")
    rnd = random.Random(seed)
    cats = {"命宫": 0, "身宫": 0, "五行局": 0, "стволы": 0, "главные": 0, "四化": 0, "вспомогательные": 0, "имена дворцов": 0}
    ex = []
    nm = lambda s: s if isinstance(s, str) else s.get("name")
    # Во всех лунных месяцах есть дни 1–29. Ошибка CLI не означает «выбрать другую дату».
    for _ in range(n):
        y, m, d = rnd.randint(1930, 2030), rnd.randint(1, 12), rnd.randint(1, 29)
        h = rnd.choice([1, 3, 5, 7, 9, 11, 13, 15, 17, 19, 21]); male = rnd.random() < 0.5
        t = theirs(cli, y, m, d, h, male)
        o = ours(y, m, d, h, male); bad = []
        if o["ming_gong"]["branch"] != t["ming_gong"]["branch"]: cats["命宫"] += 1; bad.append(f"命宫 {o['ming_gong']['branch']}≠{t['ming_gong']['branch']}")
        if o["shen_gong"]["branch"] != t["shen_gong"]["branch"]: cats["身宫"] += 1; bad.append(f"身宫 {o['shen_gong']['branch']}≠{t['shen_gong']['branch']}")
        if o["ju"]["name"] != t["wuxing_ju"]["name"]: cats["五行局"] += 1; bad.append(f"局 {o['ju']['name']}≠{t['wuxing_ju']['name']}")
        tp = {p["branch"]: p for p in t["palaces"]}
        for p in o["palaces"].values():
            q = tp[p["branch"]]
            if p["stem"] != q["stem"]: cats["стволы"] += 1; bad.append(f"ствол {p['branch']}"); break
        for p in o["palaces"].values():
            q = tp[p["branch"]]
            if PALACE_ALIAS.get(q["name"], q["name"]) != PALACE_ALIAS.get(p["name"], p["name"]): cats["имена дворцов"] += 1; bad.append(f"дворец {p['branch']}: {p['name']}≠{q['name']}"); break
        for p in o["palaces"].values():
            q = tp[p["branch"]]
            om = sorted(s["name"] for s in p["stars"] if s["type"] == "main"); tm = sorted(nm(s) for s in q["major_stars"])
            if om != tm: cats["главные"] += 1; bad.append(f"{p['branch']}: {om}≠{tm}"); break
        osh = sorted((s["name"], s.get("transformation")) for p in o["palaces"].values() for s in p["stars"] if s.get("transformation"))
        tsh = sorted((x["star"], x["type"]) for x in t["year_sihua"])
        if osh != tsh: cats["四化"] += 1; bad.append(f"四化 {osh}≠{tsh}")
        for p in o["palaces"].values():
            q = tp[p["branch"]]
            omi = sorted(s["name"] for s in p["stars"] if s["type"] != "main" and s["name"] in MINOR_WE_HAVE)
            tmi = sorted(nm(s) for s in q["minor_stars"] if nm(s) in MINOR_WE_HAVE)
            if omi != tmi: cats["вспомогательные"] += 1; bad.append(f"вспом. {p['branch']}: {omi}≠{tmi}"); break
        if bad and len(ex) < 8: ex.append((f"лунная {y}-{m}-{d} ч{h} {'М' if male else 'Ж'}", bad))
    print(f"verify_vs_numerologist: {n} карт против ziwei_cli.py (Numerologist_skills, без iztro) — расхождения: "
          + ", ".join(f"{k}={v}" for k, v in cats.items()))
    for w, bad in ex if sum(cats.values()) else []:
        print(f"  ✗ {w}: {'; '.join(bad)[:300]}")
    return 1 if sum(cats.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
