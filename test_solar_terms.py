# SPDX-License-Identifier: AGPL-3.0-or-later
"""Границы солнечных месяцев, смена года и направление 大运."""
import unittest
from contextlib import redirect_stdout
from datetime import date, timedelta, timezone
from io import StringIO
from unittest.mock import patch

import bazi
import bazi_reverse
import ephemeris
import jieqi
import qimen


class SolarTermsTests(unittest.TestCase):
    def test_calendar_and_public_lists(self):
        longitudes = [(285 + 15 * i) % 360 for i in range(24)]
        for year in (1, 1582, 1990, 3002):
            with self.subTest(year=year):
                full = jieqi.get_solar_terms(year)
                self.assertEqual([row[1] for row in full], longitudes)
                self.assertEqual(full, sorted(full))
                self.assertEqual(jieqi.get_solar_terms(year, True), full[::2])
                months = bazi.get_jie_terms(year)
                self.assertEqual(months, [(t[0], t[6], t[7]) for t in full[::2]])
                self.assertEqual([row[1] for row in months], [12, *range(1, 12)])
                # Изменение результата вызывающим кодом не должно повредить следующей карте.
                full.clear()
                months.pop()
                self.assertEqual(len(jieqi.get_solar_terms(year)), 24)
                self.assertEqual(len(bazi.get_jie_terms(year)), 12)

    def test_month_and_year_edges(self):
        for args, off, expected in (
            ((1990, 1, 1, 0, 0), 14, (11, "子", 1989)),
            ((1990, 2, 4, 10, 14), 8, (12, "丑", 1989)),
            ((1990, 2, 4, 10, 15), 8, (1, "寅", 1990)),
            ((1990, 12, 31, 23, 59), -12, (11, "子", 1990)),
            ((2, 1, 1, 0, 0), 14, (11, "子", 1)),
            ((3001, 12, 31, 23, 59), -12, (11, "子", 3001)),
        ):
            with self.subTest(args=args, offset=off):
                self.assertEqual(bazi.get_bazi_month(*args, tz_off=off), expected)
                self.assertEqual(jieqi.get_bazi_month(*args, tz_offset_hours=off), expected)

    def test_exact_transitions_match_sorted_terms(self):
        second = timedelta(seconds=1)
        for year in (2, 1582, 1990, 3001):
            # Эталон — полный перебор без кеша и без предположений о порядке таблицы.
            terms = sorted((ephemeris.jd_to_datetime(ephemeris.find_solar_term(y, row[0])),
                            row[1], row[5], row[6])
                           for y in (year - 1, year, year + 1) for row in jieqi.SOLAR_TERMS)
            for jie_only in (False, True):
                rows = [t for t in terms if not jie_only or t[2] is not None]
                for i, (utc, name, _, _) in enumerate(rows):
                    if utc.year != year:
                        continue
                    with self.subTest(utc=utc, name=name, jie_only=jie_only):
                        for shift in (-1, 0, 1):
                            j = i - int(shift < 0)
                            actual = jieqi.solar_interval(utc + shift * second, jie_only=jie_only)
                            self.assertEqual(actual, (rows[j], rows[j + 1]))

    def test_reverse_full_cycle(self):
        # 12-й месяц года 庚午 идёт от 小寒 до 立春 следующего календарного года.
        zone = timezone(timedelta(hours=5.75))
        expected = {}
        for year in (1931, 1991, 2051):
            start, end = [t[0].astimezone(zone) for t in bazi.get_jie_terms(year)[:2]]
            day = start.date()
            while day <= end.date():
                ds, db = bazi.day_pillar(day.year, day.month, day.day)
                expected.setdefault(bazi.STEMS[ds] + bazi.BRANCHES[db], []).append(day.isoformat())
                day += timedelta(days=1)
        for pos in range(60):
            pillar = bazi.STEMS[pos % 10] + bazi.BRANCHES[pos % 12]
            with self.subTest(day=pillar):
                hits, why = bazi_reverse.find_dates("庚午", "己丑", pillar, y_from=1900, y_to=2100, tz_off=5.75)
                self.assertIsNone(why)
                self.assertEqual([hit["date"] for hit in hits], expected.get(pillar, []))
        # Невозможные пары не должны указывать на другой год или день с тем же номером.
        for year, day in (("庚未", "庚辰"), ("庚午", "庚巳")):
            self.assertEqual(bazi_reverse.find_dates(year, "辛巳", day), ([], None))

    def test_hour_conventions(self):
        for ds in range(10):
            for hour in range(24):
                branch = ((hour + 1) // 2) % 12
                stem = (2 * ds + branch) % 10
                with self.subTest(ds=ds, hour=hour):
                    self.assertEqual(jieqi.hour_pillar(ds, hour)[2:], (stem, branch))
                    self.assertEqual(qimen.hour_pillar(ds, hour), (stem, branch))
                    self.assertEqual(bazi.hour_pillar(ds, hour, "same_day"), (stem, branch))
                    expected = ((stem + 2) % 10 if hour == 23 else stem, branch)
                    self.assertEqual(bazi.hour_pillar(ds, hour, "next_day"), expected)

    def test_distance_to_hour_boundary(self):
        boundaries = range(60, 1440, 120)
        for minute in range(1440):
            nearest = min(abs(minute - b) for b in boundaries)
            self.assertEqual(jieqi.minutes_to_hour_boundary(*divmod(minute, 60)), nearest)

    def test_luck_at_exact_jie(self):
        # 1980: 小寒 пришёлся точно на начало минуты. Обратный отсчёт начинается с нуля,
        # прямой идёт уже до следующего 节. Часы в UTC+5:45.
        args = (1980, 1, 6, 10, 14, 5.75)
        self.assertEqual(bazi.get_bazi_month(*args), (12, "丑", 1979))
        for calculate in (bazi.luck_pillars, jieqi.calc_luck_pillars):
            for gender, direction, expected_age, first, last in (
                ("М", -1, 0.0, (2, 0), (3, 3)),
                ("Ж", 1, 9.828819444444445, (4, 2), (3, 11)),
            ):
                with self.subTest(fn=calculate.__name__, gender=gender):
                    age, step, pillars = calculate(*args, gender, 5, 3, 1, 12)
                    self.assertAlmostEqual(age, expected_age, places=10)
                    self.assertEqual(step, direction)
                    self.assertEqual([p[0] for p in pillars], [age + i * 10 for i in range(10)])
                    self.assertEqual((pillars[0][1:], pillars[-1][1:]), (first, last))
                    pillars.clear()
                    self.assertEqual(len(calculate(*args, gender, 5, 3, 1, 12)[2]), 10)

    def test_qimen_all_24_transitions(self):
        zone = timezone(timedelta(hours=-3.5))
        for instant, _, name, *_ in jieqi.get_solar_terms(2024):
            first = (instant.astimezone(zone) + timedelta(seconds=59)).replace(second=0)
            for wall, after in ((first - timedelta(minutes=1), False), (first, True)):
                with self.subTest(name=name, wall=wall):
                    args = (*wall.timetuple()[:5], -3.5)
                    current, start = qimen.current_solar_term(*args)
                    self.assertEqual((current, start) == (name, instant), after)
                    meta = qimen.build_chart(*args)["meta"]
                    self.assertEqual(meta["term"], current)
                    warning, = [w for w in meta["boundary_warnings"] if w["kind"] == "term"]
                    self.assertIn(name + (" был" if after else " через"), warning["detail"])
                    self.assertEqual(warning["severity"], "high")

    def test_zhirun_repeat_and_threshold(self):
        for day, expected in ((10, ("大雪", 10, False)), (11, ("大雪", 10, True)),
                              (25, ("大雪", 10, True)), (26, ("冬至", -5, False))):
            self.assertEqual(qimen.zhirun_assign(2024, 12, day, 8), expected)
        self.assertEqual(qimen.zhirun_assign(2010, 12, 10, 8, 8), ("大雪", -3, False))
        self.assertEqual(qimen.zhirun_assign(2010, 12, 10, 8, 9), ("大雪", 12, True))

    def test_reuse_term_instants(self):
        jieqi.term_utc.cache_clear()
        self.addCleanup(jieqi.term_utc.cache_clear)
        with patch.object(jieqi, "find_solar_term", wraps=jieqi.find_solar_term) as solve:
            bazi.build_chart_data(1990, 5, 15, 14, 30, "М", 4, as_of=date(2026, 2, 4))
            count = solve.call_count
            self.assertGreater(count, 0)
            self.assertLess(count, 12)  # даже с прогнозом не требуется календарь за весь год
            bazi.build_chart_data(1990, 5, 15, 14, 31, "Ж", 4, as_of=date(2026, 2, 4))
            self.assertEqual(solve.call_count, count)
            jieqi.term_utc.cache_clear()
            solve.reset_mock()
            qimen.zhirun_assign(2024, 12, 11, 8)
            self.assertGreater(solve.call_count, 0)
            self.assertLess(solve.call_count, 24)

    def test_single_calculation_per_chart(self):
        for calculate in (bazi.build_chart_data, bazi.print_full_chart):
            with self.subTest(fn=calculate.__name__), redirect_stdout(StringIO()), \
                    patch.object(jieqi, "solar_interval", wraps=jieqi.solar_interval) as interval, \
                    patch.object(bazi, "element_balance", wraps=bazi.element_balance) as balance:
                calculate(1990, 5, 15, 14, 30, "М", 4, as_of=date(2026, 2, 4))
                interval.assert_called_once()
                balance.assert_called_once()


if __name__ == "__main__":
    unittest.main()
