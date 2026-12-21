#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Tim
"""check_cli_errors.py — контракт ошибок CLI калькуляторов (cli_errors.py) на заведомо плохом вводе.

Для каждого случая проверяется: код возврата 2; в stderr есть сообщение и нет трассировки; при --json в stdout
лежит cli_error v1 с полями error.kind и error.message. Плюс по одному хорошему вызову на калькулятор: код 0 и JSON
без ключа error. Запуск: .venv/bin/python check_cli_errors.py   (выход 0 — контракт соблюдён).
BAZI_CHECK_JOBS=1 — последовательно, 2…8 — лимит одновременных CLI, auto — до 6.
"""
import json
import os
import subprocess
import sys
import tempfile
from contextlib import contextmanager

DIR = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(DIR, ".venv", "bin", "python")
PY = PY if os.path.exists(PY) else sys.executable

BAD = [  # (ярлык, скрипт, аргументы) — везде ждём код 2
    ("retro_signals: нет файлов", "retro_signals.py", []),
    ("retro_signals: отсутствующий файл", "retro_signals.py", ["--bazi", "/dev/null/нет.json", "--jyotish", "/dev/null/нет.json"]),
    ("time_window: нет данных", "time_window.py", []),
    ("time_window: слишком широкое окно", "time_window.py", ["1990-05-15", "14:30", "55.75", "37.62", "+4", "--span", "361"]),
    ("bazi: нет данных", "bazi.py", []),
    ("bazi: дата-мусор", "bazi.py", ["abc", "14:30", "М", "--city", "Москва"]),
    ("bazi: 13-й месяц", "bazi.py", ["2026-13-45", "14:30", "М", "--city", "Москва"]),
    ("bazi: города нет в базе", "bazi.py", ["1990-05-15", "14:30", "М", "--city", "Нетакого"]),
    ("bazi: нет пояса", "bazi.py", ["1990-05-15", "14:30", "М"]),
    ("bazi: время 25:99", "bazi.py", ["1990-05-15", "25:99", "М", "--city", "Москва"]),
    ("bazi: несуществующий день", "bazi.py", ["2026-02-31", "14:30", "М", "UTC+3"]),
    ("bazi: неверные часы с ручным поясом", "bazi.py", ["1990-05-15", "29:70", "М", "UTC+3"]),
    ("bazi: пропущено двоеточие", "bazi.py", ["1990-05-15", "1430", "М", "UTC+3"]),
    ("bazi: неизвестный пол", "bazi.py", ["1990-05-15", "14:30", "X", "UTC+3"]),
    ("bazi: нет даты расчёта", "bazi.py", ["1990-05-15", "UTC+3", "--as-of"]),
    ("bazi: смещение UTC+99", "bazi.py", ["1990-05-15", "14:30", "М", "UTC+99"]),
    ("bazi: два времени", "bazi.py", ["1990-05-15", "14:30", "14:31", "UTC+3"]),
    ("bazi: опечатка в названии флага", "bazi.py", ["1990-05-15", "UTC+3", "--ctiy", "Москва"]),
    ("jyotish: нет данных", "jyotish.py", []),
    ("jyotish: 13-й месяц", "jyotish.py", ["2026-13-45", "14:30", "55.75", "37.62", "+4"]),
    ("jyotish: широта-мусор", "jyotish.py", ["1990-05-15", "14:30", "abc", "37.62", "+4"]),
    ("jyotish: широта вне диапазона", "jyotish.py", ["1990-05-15", "14:30", "155.75", "37.62", "+4"]),
    ("jyotish: долгота вне диапазона", "jyotish.py", ["1990-05-15", "14:30", "55.75", "237.62", "+4"]),
    ("jyotish: долгота NaN", "jyotish.py", ["1990-05-15", "14:30", "55.75", "nan", "+4"]),
    ("jyotish: бесконечный пояс", "jyotish.py", ["1990-05-15", "14:30", "55.75", "37.62", "inf"]),
    ("hd: нет оффсета", "hd.py", ["1990-05-15", "14:30"]),
    ("hd: смещение +15", "hd.py", ["1990-05-15", "14:30", "+15"]),
    ("gene_keys: нечисловое смещение", "gene_keys.py", ["1990-05-15", "14:30", "NaN"]),
    ("hd: 13-й месяц", "hd.py", ["2026-13-45", "14:30", "+4"]),
    ("gene_keys: 13-й месяц", "gene_keys.py", ["2026-13-45", "14:30", "+4"]),
    ("matrix: нет данных", "matrix.py", []),
    ("matrix: 13-й месяц", "matrix.py", ["2026-13-45"]),
    ("tibetan: нет данных", "tibetan.py", []),
    ("tibetan: 13-й месяц", "tibetan.py", ["2026-13-45"]),
    ("qimen: 13-й месяц", "qimen.py", ["2026-13-45", "14:30", "UTC+3"]),
    ("qimen: неверные дата и время", "qimen.py", ["abc", "def", "UTC+3"]),
    ("qimen: время без двоеточия", "qimen.py", ["2026-04-08", "1430", "UTC+3"]),
    ("qimen: только дата", "qimen.py", ["2026-04-08", "UTC+3"]),
    ("qimen: только время", "qimen.py", ["14:30", "UTC+3"]),
    ("qimen: пояс UTC+99", "qimen.py", ["2026-04-08", "14:30", "UTC+99"]),
    ("qimen: --method bad", "qimen.py", ["2026-04-08", "14:30", "UTC+3", "--method", "bad"]),
    ("ziwei: нет данных", "ziwei.py", []),
    ("ziwei: лунный месяц 13", "ziwei.py", ["--lunar", "1990", "13", "15", "14", "М"]),
    ("ziwei: пол-мусор", "ziwei.py", ["--lunar", "1990", "4", "15", "14", "X"]),
    ("ziwei: год-мусор", "ziwei.py", ["--lunar", "abc", "4", "15", "14", "М"]),
    ("meihua: нет данных", "meihua.py", []),
    ("meihua: числа-мусор", "meihua.py", ["--numbers", "a", "b"]),
    ("meihua: дата с явным --lunar", "meihua.py", ["--time", "2026-02-31", "14:30", "--lunar", "2026", "2", "21"]),
    ("meihua: часы с явным --lunar", "meihua.py", ["--time", "2026-04-08", "29:70", "--lunar", "2026", "2", "21"]),
    ("meihua: месяц 13", "meihua.py", ["--numbers", "17", "29", "--month", "13"]),
    ("meihua: лунный день 31", "meihua.py", ["--time", "2026-04-08", "14:30", "--lunar", "2026", "2", "31"]),
    ("bazi_reverse: обратные границы", "bazi_reverse.py", ["庚午", "辛巳", "庚辰", "--from", "1991", "--to", "1990"]),
    ("bazi_reverse: столпы-мусор", "bazi_reverse.py", ["xx", "yy", "zz", "UTC+4"]),
    ("compat: нет файлов карт", "compat.py", []),
]
GOOD = [  # (ярлык, скрипт, аргументы, ключ, который обязан быть в JSON)
    ("time_window", "time_window.py", ["1990-05-15", "14:30", "55.75", "37.62", "+4"], "stable_window"),
    ("bazi", "bazi.py", ["1990-05-15", "14:30", "М", "--city", "Москва"], "pillars"),
    ("bazi: время пропущено", "bazi.py", ["1990-05-15", "М", "UTC+3"], "pillars"),
    ("jyotish", "jyotish.py", ["1990-05-15", "14:30", "55.75", "37.62", "+4"], "lagna"),
    ("hd", "hd.py", ["1990-05-15", "14:30", "+4"], "type"),
    ("gene_keys", "gene_keys.py", ["1990-05-15", "14:30", "+4"], "spheres"),
    ("matrix", "matrix.py", ["1990-05-15"], "core_points"),
    ("tibetan", "tibetan.py", ["1990-05-15"], "year_sign"),
    ("qimen, дробный пояс UTC+5.5", "qimen.py", ["2026-04-08", "14:30", "UTC+5.5"], "palaces"),
    ("ziwei", "ziwei.py", ["--lunar", "1990", "4", "15", "14", "М"], "zi_wei"),
    ("meihua", "meihua.py", ["--numbers", "17", "29"], "ben_gua"),
    ("meihua: момент", "meihua.py", ["--time", "2026-04-08", "14:30", "--lunar", "2026", "2", "21"], "ben_gua"),
    ("bazi_reverse", "bazi_reverse.py", ["庚午", "辛巳", "庚辰", "癸未", "UTC+4", "--from", "1980", "--to", "2000"], "matches"),
]


def call(script, args, env=None):
    return subprocess.run([PY, os.path.join(DIR, script), *args], capture_output=True, text=True, cwd=DIR, timeout=120,
                          env={**os.environ, **(env or {})})


@contextmanager
def retro_fixture_args():
    """Два нейтральных CLI JSON живут только внутри контекста; также нужны honesty-гейту."""
    with tempfile.TemporaryDirectory(prefix="retro-fixture-") as tmp:
        args = []
        for name, command in (
            ("bazi", ["1990-05-15", "14:30", "М", "--city", "Москва"]),
            ("jyotish", ["1990-05-15", "14:30", "55.75", "37.62", "+4"]),
        ):
            p = call(name + ".py", command + ["--json"])
            if p.returncode != 0:
                raise RuntimeError(f"не удалось посчитать нейтральный {name}.json: код {p.returncode}")
            path = os.path.join(tmp, name + ".json")
            with open(path, "w", encoding="utf-8") as f:
                f.write(p.stdout)
            args += ["--" + name, path]
        yield args


def is_cli_error(data, kind):
    return (isinstance(data, dict) and data.get("schema") == "cli_error"
            and type(data.get("schema_version")) is int and data["schema_version"] == 1
            and isinstance(data.get("error"), dict) and data["error"].get("kind") == kind
            and isinstance(data["error"].get("message"), str) and bool(data["error"]["message"]))


def _workers():
    from check_runner import auto_jobs, available_cpus

    value = os.environ.get("BAZI_CHECK_JOBS") or "auto"
    if value == "auto":
        jobs = auto_jobs()
    elif len(value) == 1 and value in "12345678":
        jobs = int(value)
    else:
        raise ValueError("BAZI_CHECK_JOBS — нужно целое число от 1 до 8 или auto")
    if os.environ.get("BAZI_CHECK_STEP") == "check_cli_errors.py":
        # У check_all.sh уже есть пул: занимаем максимум одно дополнительное ядро.
        return 2 if 1 < jobs < available_cpus() else 1
    return jobs


def _cases():
    """Метка, команда, аргументы, обязательный ключ успешного JSON (None — ждём отказ)."""
    for label, script, args in BAD:
        yield f"отказ: {label}", script, [*args, "--json"], None
        if (script != "bazi.py" or args) and script != "compat.py":
            yield f"отказ без --json: {label}", script, args, None
    for label, script, args, key in GOOD:
        yield f"результат: {label}", script, [*args, "--json"], key


def _check_case(case):
    label, script, args, key = case
    try:
        p = call(script, args)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, label, str(exc)
    if "--json" not in args:
        valid = p.returncode == 2 and p.stderr.strip() and "Traceback" not in p.stderr and not p.stdout.strip()
        return bool(valid), label, f"код {p.returncode}, stdout {p.stdout[:60]!r}"
    try:
        data = json.loads(p.stdout)
    except ValueError:
        data = None
    if key is not None:
        valid = p.returncode == 0 and isinstance(data, dict) and key in data and "error" not in data
        return valid, label, f"код {p.returncode}, stderr {p.stderr.strip()[-80:]!r}"
    valid = p.returncode == 2 and p.stderr.strip() and "Traceback" not in p.stderr and is_cli_error(data, "input")
    return bool(valid), label, f"код {p.returncode}, stdout {p.stdout[:60]!r}, stderr {p.stderr.strip()[-80:]!r}"


def _results(jobs):
    if jobs == 1:
        yield from map(_check_case, _cases())
        return
    from concurrent.futures import ThreadPoolExecutor

    # Потоки ждут независимые процессы. map отдаёт ответы в порядке входных примеров.
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        yield from pool.map(_check_case, _cases())


def main():
    try:
        jobs = _workers()
    except ValueError as exc:
        print(f"ОШИБКА: {exc}", file=sys.stderr)
        return 2
    ok = True

    def chk(cond, label, detail=""):
        nonlocal ok
        ok &= bool(cond)
        print(("  ✓ " if cond else "  ✗ ") + label + (f" — {detail}" if detail and not cond else ""))

    for result in _results(jobs):
        chk(*result)
    # Сначала должны появиться обе карты. До конца этого блока каталог существует.
    with retro_fixture_args() as args:
        p = call("retro_signals.py", [*args, "--as-of", "2026-11-17", "--json"])
        try:
            data = json.loads(p.stdout)
        except ValueError:
            data = {}
        chk(p.returncode == 0 and isinstance(data.get("signals"), list) and bool(data.get("source_note")),
            "результат: retro_signals (временные нейтральные JSON)",
            f"код {p.returncode}, stderr {p.stderr.strip()[-80:]!r}")
    p = call("hd.py", ["2026-13-45", "14:30", "+4", "--json"], env={"BAZI_DEBUG": "1"})
    chk(p.returncode == 2 and "Traceback" in p.stderr, "BAZI_DEBUG=1 показывает трассировку")
    p = call("hd.py", ["2026-13-45", "14:30", "+4", "--json"], env={"BAZI_DEBUG": "0"})
    chk(p.returncode == 2 and "Traceback" not in p.stderr, "BAZI_DEBUG=0 трассировку не включает")

    def probe(body, *argv):
        code = "import sys, cli_errors\n" + body
        return subprocess.run([PY, "-c", code, *argv], capture_output=True, text=True, cwd=DIR, timeout=60)

    p = probe("def engine(): return {}['дефект']\ndef main(): engine()\ncli_errors.run(main)", "--json")
    env = json.loads(p.stdout) if p.stdout.strip().startswith("{") else {}
    chk(p.returncode == 1 and is_cli_error(env, "internal") and "Traceback" not in p.stderr,
        "исключение из глубины расчёта — внутренняя ошибка (код 1), а не «неверный ввод»", f"код {p.returncode}, {p.stdout[:70]!r}")
    p = probe("def main(): return int(sys.argv[1])\ncli_errors.run(main)", "abc", "--json")
    chk(p.returncode == 2, "то же исключение прямо в точке входа — неверный ввод (код 2)", f"код {p.returncode}")
    p = probe("def test(): assert 1 == 2, 'красный'\ndef main(): test()\ncli_errors.run(main)", "--test")
    chk(p.returncode == 1 and "AssertionError" in p.stderr, "красный --test (assert) даёт код 1", f"код {p.returncode}")
    p = probe("def main(): return 1\ncli_errors.run(main)", "--test")
    chk(p.returncode == 1, "--test, вернувший 1, даёт код 1", f"код {p.returncode}")
    sh = subprocess.run(f'"{PY}" bazi.py 1990-05-15 14:30 М --city Москва --json | head -c 0', shell=True, capture_output=True,
                        text=True, cwd=DIR, timeout=120)
    chk("Traceback" not in sh.stderr and "BrokenPipe" not in sh.stderr, "закрытый получатель (| head) не даёт трассировки",
        sh.stderr.strip()[-120:])
    print("check_cli_errors:", "ЗЕЛЕНО ✓" if ok else "КРАСНОЕ ✗")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
