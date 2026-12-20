# SPDX-License-Identifier: AGPL-3.0-or-later
"""Регрессии Ба Цзы: проверяем путь от настенных часов до карты и отчёта."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import bazi
import bazi_report
import mcp_server
import recheck_profiles
from timezones import historical_utc_offset


def run(script, *args):
    return subprocess.run([sys.executable, script, *args], capture_output=True, text=True, timeout=30)


def chart(*args):
    r = run("bazi.py", *args, "--json")
    r.check_returncode()
    return json.loads(r.stdout)


class BaziTests(unittest.TestCase):
    def test_midnight(self):
        # Личунь 1990: 10:14 UTC+8.
        for hour, expected in ((0, (1989, 12)), (12, (1990, 1)), (None, (1990, 1))):
            with self.subTest(hour=hour):
                c = bazi.build_chart_data(1990, 2, 4, hour, tz_off=8)
                self.assertEqual((c["bazi_year"], c["bazi_month_number"]), expected)
                self.assertEqual(c["pillars"]["hour"]["name"] is None, hour is None)
        for script, mode in (("bazi.py", []), ("jieqi.py", ["--month"]), ("jieqi.py", ["--chart"])):
            with self.subTest(script=script, mode=mode):
                r = run(script, *mode, "1990-02-04", "00:30", "UTC+8")
                self.assertIn("Год Ба Цзы: 1989", r.stdout)

    def test_midnight_luck(self):
        def age(h):
            return bazi.build_chart_data(1990, 5, 15, h, 30, "М", 8)["luck_pillars"]["start_age"]
        self.assertAlmostEqual(age(0) - age(12), 0.5 / 3)

    def test_city_and_zone_same_instant(self):
        # 05:30 после Личуня (05:14 МСК), в солнечном времени на часах ещё 04:46.
        for t, year in (("05:00", 1989), ("05:30", 1990)):
            with self.subTest(t=t):
                args = ("1990-02-04", t, "М")
                local = chart(*args, "--city", "Москва")
                fixed = chart(*args, "UTC+3")
                self.assertEqual(local["bazi_year"], year)
                self.assertEqual(local["bazi_month_number"], fixed["bazi_month_number"])
                self.assertEqual(local["luck_pillars"]["start_age"], fixed["luck_pillars"]["start_age"])
                def terms(data):
                    return [w for w in data["boundary_warnings"] if w["pillar"] in ("year", "month")]
                self.assertEqual(terms(local), terms(fixed))
                self.assertIn(f"Год Ба Цзы: {year}", run("bazi.py", *args, "--city", "Москва").stdout)
        self.assertNotEqual(local["pillars"]["hour"]["name"], fixed["pillars"]["hour"]["name"])

    def test_solar_midnight(self):
        args = ("1990-03-03", "01:00", "М", "--as-of", "1990-03-03")
        local = chart(*args, "--city", "Пермь")
        fixed = chart(*args, "UTC+5")
        self.assertEqual(local["input"]["solar_date"], "1990-03-02")
        self.assertEqual(local["input"]["date"], "1990-03-03")
        self.assertEqual(local["input"]["wall_time"], "01:00")
        self.assertEqual(local["input"]["solar_day_shift"], -1)
        self.assertEqual(local["input"]["time"], "23:32")
        self.assertEqual(local["pillars"]["day"]["name"], "丙寅")
        self.assertEqual(local["luck_pillars"]["start_age"], fixed["luck_pillars"]["start_age"])

    def test_clock_change(self):
        for time, off in (("01:30", 3), ("03:30", 4)):
            c = chart("1990-03-25", time, "--city", "Москва")
            self.assertEqual(c["input"]["utc_offset"], off)
            self.assertIn("⚠", c["input"]["tz_note"])
            self.assertEqual(c["pillars"]["day"]["name"], "己丑")
        self.assertEqual(historical_utc_offset("Москва", 1990, 3, 25)[0], 4)

    def test_custom_period_around_moscow_clock_changes(self):
        # В этих городах осенью 1981 остались на +4. Переходы зоны-референса
        # не должны порождать повтор 23:xx и пропуск 00:xx по краям окна.
        for city in ("Горький", "Казань", "Владикавказ"):
            for when in ((1981, 9, 30, 23, 30), (1982, 4, 1, 0, 30)):
                with self.subTest(city=city, when=when):
                    self.assertEqual(historical_utc_offset(city, *when)[0], 4)

    def test_invalid_or_repeated_clock(self):
        for date, offsets in (("1990-03-25", ()), ("1990-09-30", ()), ("1990-09-30", ("UTC+5",))):
            with self.subTest(date=date, offsets=offsets):
                r = run("bazi.py", date, "02:30", "--city", "Москва", *offsets, "--json")
                self.assertEqual(r.returncode, 2)
                self.assertEqual(json.loads(r.stdout)["error"]["kind"], "input")
        for off in (3, 4):
            c = chart("1990-09-30", "02:30", "--city", "Москва", f"UTC+{off}")
            self.assertEqual(c["input"]["utc_offset"], off)
            self.assertIn("⚠", c["input"]["tz_note"])

    def test_repeated_hour_archive_alias(self):
        c = chart("1990-09-30", "02:30", "М", "--city", "Ленинград", "UTC+4")
        self.assertEqual(c["input"]["city"], "Санкт-Петербург")
        self.assertEqual(c["input"]["utc_offset_options"], [4, 3])
        with tempfile.TemporaryDirectory(prefix="bazi-repeat-") as folder:
            path = Path(folder) / "_bazi.json"
            path.write_text(json.dumps(c), encoding="utf-8")
            self.assertEqual(recheck_profiles.recheck(folder), ("OK", {}))

    def test_other_city_tools(self):
        for tool in (mcp_server.jyotish_chart, mcp_server.human_design_chart, mcp_server.gene_keys_profile):
            with self.subTest(tool=tool.__name__):
                c = tool("1990-03-25", "01:30", city="Москва")
                self.assertIn("UTC+3", c["input"]["birth_local"])
                self.assertIn("error", tool("1990-03-25", "02:30", city="Москва"))

    def test_repeated_hour_with_negative_offset(self):
        for off in (-4, -5):
            with self.subTest(off=off):
                r = run("timezones.py", "Нью-Йорк", "2024-11-03", "01:30", f"UTC{off}")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertTrue(r.stdout.startswith(f"UTC{off} "))
                c = mcp_server.bazi_chart("2024-11-03", "01:30", gender="Ж", city="Нью-Йорк", utc_offset=off)
                self.assertEqual(c["input"]["utc_offset"], off)
                location = mcp_server.historical_utc_offset("Нью-Йорк", "2024-11-03", "01:30", off)
                self.assertEqual(location["utc_offset"], off)

    def test_duplicate_stems(self):
        # Повтор в часе меняет оценку, на этом примере раньше было −2 (слабый).
        old = bazi.build_chart_data(2005, 10, 16, 22, 0, "М", 8)
        self.assertEqual((old["strength"]["score"], old["strength"]["label"]), (8, "СРЕДНИЙ"))
        for day, weight, score in ((15, 1.5, 28), (16, 1, 36)):
            with self.subTest(day=day):
                args = (f"1990-05-{day}", "14:30", "М", "--city", "Москва")
                c = chart(*args)
                self.assertEqual({g["name"]: g["weight"] for g in c["ten_gods"]}.get("比肩"), weight)
                self.assertEqual(c["strength"]["score"], score)
                self.assertIn(f"比肩 (Друг): {weight:.1f}", run("bazi.py", *args).stdout)
                self.assertNotIn("Друг (比肩)", bazi_report._ten_gods(c).partition("Нет в карте:")[2])


if __name__ == "__main__":
    unittest.main()
