# SPDX-License-Identifier: AGPL-3.0-or-later
"""Перепроверка временных архивов: воспроизведение дат, отбор и сбои процесса."""
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import bazi
import recheck_profiles as archive
import tibetan
from json_contract import versioned


def chart():
    return bazi.chart_at_place(1990, 5, 15, 14, 30, "мужской", 4, city="Москва", as_of=date(2026, 11, 9))


def save(folder, name, data):
    folder.mkdir(exist_ok=True)
    (folder / f"_{name}.json").write_text(json.dumps(versioned(name, data), ensure_ascii=False), encoding="utf-8")


def snapshot(root):
    return {f: (f.stat().st_mtime_ns, f.read_bytes()) for f in root.rglob("*") if f.is_file()}


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="recheck тест ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.profiles = self.root / "profiles"
        self.profiles.mkdir()
        self.folder = self.profiles / "профиль"
        save(self.folder, "bazi", chart())

    def test_tibetan_replay_before_on_and_after_losar(self):
        birth = date(1990, 5, 15)
        for day in (date(2026, 1, 15), date(2026, 2, 10), date(2026, 2, 18), date(2026, 2, 19)):
            with self.subTest(day=day):
                tb = tibetan.build_profile(birth, forecast_date=day)
                save(self.folder, "tibetan", tb)
                self.assertEqual(archive.recheck(self.folder), ("OK", {}))
                tb["obstacle_year"]["year_boundary"]["basis"] = "другая граница"
                save(self.folder, "tibetan", tb)
                status, changes = archive.recheck(self.folder)
                self.assertEqual(status, "CHANGED")
                self.assertIn("obstacle_year.year_boundary.basis", changes["_tibetan.json"][0])

    def test_explicit_and_legacy_tibetan_year(self):
        birth = date(1990, 5, 15)
        save(self.folder, "tibetan", tibetan.build_profile(birth, forecast_year=2025))
        self.assertEqual(archive.recheck(self.folder), ("OK", {}))
        # В памяти оба раздела ссылаются на одну границу; в архиве это два объекта.
        save(self.folder, "tibetan", tibetan.build_profile(birth, forecast_date=date(2025, 7, 1)))
        tb = archive.load(self.folder, "_tibetan.json")
        for key in ("forces_year_relation", "obstacle_year"):
            del tb[key]["year_boundary"]["as_of"]
        save(self.folder, "tibetan", tb)
        self.assertEqual(archive.recheck(self.folder), ("OK", {}))

    def test_tibetan_date_in_one_section_and_changed_forecast(self):
        tb = tibetan.build_profile(date(1990, 5, 15), forecast_date=date(2026, 2, 10))
        save(self.folder, "tibetan", tb)
        for section in ("forces_year_relation", "obstacle_year"):
            with self.subTest(section=section):
                partial = json.loads(json.dumps(tb))
                del partial[section]["year_boundary"]["as_of"]
                save(self.folder, "tibetan", partial)
                self.assertEqual(archive.recheck(self.folder), ("OK", {}))
        del tb["forces_year_relation"]["year_boundary"]
        save(self.folder, "tibetan", tb)
        self.assertEqual(archive.recheck(self.folder), ("OK", {}))
        tb["forces_year_relation"]["year"] += 1
        del tb["forces_year_relation"]["relations"]
        save(self.folder, "tibetan", tb)
        status, changes = archive.recheck(self.folder)
        self.assertEqual(status, "CHANGED")
        self.assertEqual(changes["_tibetan.json"], [
            "+forces_year_relation.relations", "~forces_year_relation.year: 2026→2025"])

    def test_legacy_wall_minute_from_jyotish_without_hd(self):
        from jyotish import build_chart, parse_as_of

        folder = self.profiles / "1990-05-15_Москва__3sys"
        b = chart()
        for key in ("wall_time", "city", "utc_offset"):
            del b["input"][key]
        j = build_chart(parse_as_of("1990-05-15T10:30:00Z"), 55.75, 37.6,
                        as_of=parse_as_of("1993-09-02"), meta={"birth_local": "1990-05-15 14:30 UTC+4"})
        del j["dasha_as_of_utc"]
        save(folder, "bazi", b)
        self.assertEqual(archive.recheck(folder)[0], "SKIP")
        save(folder, "jyotish", j)
        self.assertEqual(archive.recheck(folder), ("OK", {}))
        j["input"]["birth_local"] = "1990-05-17 14:30 UTC+4"
        save(folder, "jyotish", j)
        with self.assertRaisesRegex(RuntimeError, "birth_local"):
            archive.recheck(folder)

    def test_saved_retro_sources_read_once(self):
        from jyotish import build_chart, parse_as_of
        from retro_signals import build_signals

        b = chart()
        j = build_chart(parse_as_of("1990-05-15T10:30:00Z"), 55.75, 37.6,
                        as_of=parse_as_of("1993-09-02T07:00:00.123456+03:00"),
                        meta={"birth_local": "1990-05-15 14:30 UTC+4"})
        # Нужна проверка ретро по исходным картам, даже если изменились сами движки.
        j["conventions"] += "; прежнее правило"
        save(self.folder, "jyotish", j)
        save(self.folder, "retro_signals", build_signals(b, j, years=3, as_of=date(2026, 2, 4)))
        before = snapshot(self.profiles)
        with (patch.object(archive, "load", wraps=archive.load) as load,
              patch.object(subprocess, "Popen", side_effect=AssertionError("лишний запуск"))):
            status, changes = archive.recheck(self.folder)
        self.assertEqual(status, "CHANGED")
        self.assertEqual(list(changes), ["_jyotish.json"])
        self.assertIn("conventions", changes["_jyotish.json"][0])
        names = [c.args[1] for c in load.call_args_list]
        self.assertEqual(len(names), 7)
        self.assertEqual(len(set(names)), len(names))
        self.assertEqual(snapshot(self.profiles), before)

    def test_one_worker_and_recovery_from_invalid_card(self):
        broken, last = self.profiles / "ошибка", self.profiles / "дальше"
        broken.mkdir()
        (broken / "_bazi.json").write_text("null")
        changed = chart()
        del changed["strength"]
        save(last, "bazi", changed)
        before = snapshot(self.profiles)
        with patch.object(subprocess, "Popen", wraps=subprocess.Popen) as start:
            self.assertEqual(list(archive._batch([])), [])
            start.assert_not_called()
            rows = list(archive._batch([(p, "") for p in (self.folder, broken, last, self.folder)]))
            self.assertEqual(start.call_count, 1)
        self.assertEqual([status for _, _, status, _ in rows], ["OK", "ERROR", "CHANGED", "OK"])
        self.assertEqual(rows[2][3], {"_bazi.json": ["+strength"]})
        self.assertEqual(snapshot(self.profiles), before)

    def test_gate_once_per_worker_before_any_read(self):
        requests = b"".join((json.dumps([i, str(self.folder)]) + "\n").encode("ascii") for i in (1, 2))
        for rc in (0, 1):
            with (self.subTest(rc=rc), patch("verify_all.main", return_value=rc) as gate,
                  patch.object(archive, "recheck", wraps=archive.recheck) as check,
                  patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(requests))),
                  patch.object(sys, "stdout", io.TextIOWrapper(io.BytesIO())) as output):
                archive._worker()
                gate.assert_called_once_with()
                self.assertEqual(check.call_count, 0 if rc else 2)
                numbers, rows = zip(*(json.loads(line) for line in output.buffer.getvalue().splitlines()))
                self.assertEqual(numbers, (1, 2))
                self.assertEqual([row[0] for row in rows], ["ERROR" if rc else "OK"] * 2)
                if rc:
                    self.assertIn("verify_all", rows[0][1])

    def test_worker_exit_does_not_skip_next_folder(self):
        start = subprocess.Popen
        children = []

        def launch(command, **kwargs):
            if not children:
                command = [sys.executable, "-c", "import sys; sys.stdin.readline(); sys.exit(7)"]
            children.append(start(command, **kwargs))
            return children[-1]

        with patch.object(subprocess, "Popen", side_effect=launch):
            rows = list(archive._batch([(self.folder, "первая"), (self.folder, "вторая")]))
        self.assertEqual([status for _, _, status, _ in rows], ["ERROR", "OK"])
        self.assertEqual([p.returncode for p in children], [7, 0])

    def test_bad_reply_and_exit_between_requests(self):
        start = subprocess.Popen
        children = []

        def launch(command, **kwargs):
            replies = ("null", '["OK", {}]')
            if len(children) < len(replies):
                reply = replies[len(children)]
                command = [sys.executable, "-c", "import sys, json; n, _ = json.loads(sys.stdin.readline()); "
                           f"print(json.dumps([n, json.loads({reply!r})]))"]
            children.append(start(command, **kwargs))
            return children[-1]

        with patch.object(subprocess, "Popen", side_effect=launch):
            rows = archive._batch([(self.folder, "")] * 3)
            self.addCleanup(rows.close)
            self.assertEqual(next(rows)[2:], ("ERROR", "некорректный ответ процесса пересчёта"))
            self.assertEqual(next(rows)[2], "OK")
            children[1].wait(timeout=5)
            last, = rows
            self.assertEqual(last[2], "OK")
            self.assertEqual(len(children), 3)

    def test_timeout_closes_child(self):
        # Читает до EOF, ответить не может. Лимит применяется только к этому тесту.
        child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="ascii")
        with patch.object(subprocess, "Popen", return_value=child):
            row, = archive._batch([(self.folder, "")], timeout=0.1)
        self.assertEqual(row[2], "ERROR")
        self.assertIn("превысил", row[3])
        self.assertIsNotNone(child.returncode)
        self.assertTrue(child.stdout.closed and child.stdin.closed)

    def test_cli_stamps_filters_and_exit_codes(self):
        # У копии CLI своя profiles/; калькуляторы импортируются из checkout.
        script = self.root / "recheck_profiles.py"
        shutil.copyfile(archive.__file__, script)
        env = {**os.environ, "PYTHONPATH": archive.DIR, "PYTHONDONTWRITEBYTECODE": "1"}

        def run(code, *args):
            p = subprocess.run([sys.executable, script, *args], cwd=self.root, env=env,
                               capture_output=True, text=True, timeout=30)
            self.assertEqual(p.returncode, code, p.stdout + p.stderr)
            self.assertFalse(p.stderr, p.stderr)
            return p.stdout

        changed = chart()
        del changed["geju"]
        save(self.folder, "bazi", changed)
        digest = hashlib.sha256(script.read_bytes()).hexdigest()
        (self.folder / "_engines.sha").write_text(f"2026-11-09\n{digest}  {script.name}\n")
        old = self.profiles / "старая"
        save(old, "bazi", changed)
        (old / "7_synthesis.md").touch()
        save(self.profiles / "старая__3sys", "bazi", chart())
        before = snapshot(self.profiles)
        report = run(0)
        self.assertIn("(не трогаем): 1", report)
        self.assertIn("(не пересчитывались): 1", report)
        self.assertIn("пересчитано 1: без изменений 1", report)
        self.assertIn("+geju", run(3, "--only", self.folder.name, "--all", "--verbose"))
        self.assertIn("пересчитано 0:", run(0, "--only", old.name, "--all"))
        self.assertEqual(snapshot(self.profiles), before)
        # Штамп содержит верный хеш скрипта, но не содержит новый модуль.
        (self.root / "additional.py").touch()
        self.assertIn("изменились: additional.py", run(3, "--only", self.folder.name))
        (old.parent / "старая__3sys" / "_engines.sha").write_bytes(b"\xff")
        report = run(1, "--all")
        self.assertIn("УСТАРЕЛИ 1", report)
        self.assertIn("ошибок 1", report)
        self.assertIn("_engines.sha", report)


if __name__ == "__main__":
    unittest.main()
