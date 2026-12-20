# SPDX-License-Identifier: AGPL-3.0-or-later
"""Проверки границ календаря, солнечных суток, столпов и Вимшоттари."""
import json
import unittest
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from unittest.mock import patch

import bazi
import bazi_reverse
import ephemeris
import infographics
import jyotish
import mcp_server
import timezones
from check_cli_errors import call


class CalendarTests(unittest.TestCase):
    def test_calendar_round_trip(self):
        for day in ("0100-03-01", "1500-03-01", "1582-10-04", "1582-10-14", "1582-10-15", "1990-05-15"):
            for clock in ("00:00:00", "12:01:00", "23:59:59"):
                dt = datetime.fromisoformat(day + "T" + clock).replace(tzinfo=timezone.utc)
                jd = ephemeris.julian_day(*dt.timetuple()[:6])
                self.assertEqual(ephemeris.jd_to_datetime(jd), dt)

    def test_apparent_midnight(self):
        # Независимый якорь: часовой угол Солнца PyEphem, 00:01:24.84.
        wall = datetime(1990, 12, 9, 0, 23)
        solar = timezones.true_solar_datetime(1990, 12, 9, 0, 23, 37.6, 45)
        self.assertAlmostEqual(solar[5] * 60, 84.84 - 23 * 60, delta=0.2)
        self.assertEqual(timezones.true_solar_time(0, 23, 12, 37.6, 45, 1990, 9), solar[3:6])
        chart = mcp_server.bazi_chart(wall.date().isoformat(), "00:23", gender="М", city="Москва")
        self.assertEqual((chart["input"]["time"], chart["input"]["solar_day_shift"]), ("00:01", 0))
        self.assertEqual(chart["day_pillar"]["name"], "戊申")

    def test_reverse_at_all_terms(self):
        zone = timezone(timedelta(hours=8))
        minute = timedelta(minutes=1)

        def direct(t):
            mn, _, year = bazi.get_bazi_month(*t.timetuple()[:5], 8)
            yp = bazi.year_pillar(year)
            dp = bazi.day_pillar(t.year, t.month, t.day)
            ps = yp, bazi.month_pillar(yp[0], mn), dp, bazi.hour_pillar(dp[0], t.hour)
            return year, [bazi.STEMS[s] + bazi.BRANCHES[b] for s, b in ps]

        terms = lru_cache(None)(bazi.get_jie_terms)
        with patch.object(bazi, "get_jie_terms", terms), patch.object(bazi_reverse, "get_jie_terms", terms):
            for moment, _, _ in terms(1990):
                local = moment.astimezone(zone)
                for t in (local.replace(second=0), local.replace(second=0) + minute):
                    year, pillars = direct(t)
                    hits, _ = bazi_reverse.find_dates(*pillars, year, year, 8)
                    hit = next(h for h in hits if h["date"] == t.date().isoformat())
                    lo, hi = [datetime.fromisoformat(hit["date"] + "T" + s).replace(tzinfo=zone)
                              for s in hit["hours"].split("–")]
                    self.assertTrue(lo <= t <= hi)
                    self.assertNotEqual(direct(lo - minute)[1], pillars)
                    self.assertNotEqual(direct(hi + minute)[1], pillars)
                    while lo <= hi:
                        self.assertEqual(direct(lo)[1], pillars)
                        lo += minute

    def test_qimen_host_timezone(self):
        zone = timezone(timedelta(hours=5.5))
        for host in ("America/New_York", "Asia/Tokyo"):
            before = datetime.now(zone)
            p = call("qimen.py", ["UTC+5.5", "--json"], env={"TZ": host})
            after = datetime.now(zone)
            p.check_returncode()
            inp = json.loads(p.stdout)["input"]
            self.assertIn(f"{inp['date']} {inp['time']}", [d.strftime("%Y-%m-%d %H:%M") for d in (before, after)])
            self.assertEqual(inp["utc_offset"], 5.5)


class DashaTests(unittest.TestCase):
    birth = datetime(1990, 5, 15, 10, 30, tzinfo=timezone.utc)

    def test_first_balance(self):
        chart = jyotish.build_chart(self.birth, 55.75, 37.6, as_of=self.birth)
        self.assertEqual(chart["antar_dasha"], {"lord": "Юпитер", "from": "1990-05-15", "to": "1990-07-09"})
        last_day = datetime(1993, 9, 2, tzinfo=timezone.utc)
        ch = jyotish.build_chart(self.birth, 55.75, 37.6, as_of=last_day)
        self.assertEqual(ch["antar_dasha"]["lord"], "Венера")
        self.assertEqual(ch["antar_dasha"]["to"], ch["maha_dasha"]["to"])

    def test_all_subperiods(self):
        # Независимая разметка вперёд от начала полной махи. Рождение
        # внутри неё должно оставить те же границы оставшихся антардаш.
        tiny = timedelta(microseconds=1)
        for i, lord in enumerate(jyotish.NAK_LORD):
            for part in (0, 0.375, 0.99999):
                lon = (i + part) * 40 / 3
                first, _, timeline = jyotish.vimshottari(self.birth, lon, self.birth)
                self.assertEqual(first["lord"], lord)
                self.assertEqual(jyotish.vimshottari(self.birth, lon, timeline[-1]["end"])[:2], (None, None))
                for index, maha in enumerate(timeline):
                    length = timedelta(days=jyotish.DASHA_YEARS[maha["lord"]] * jyotish.YEAR_DAYS)
                    start = maha["end"] - length
                    for j in range(9):
                        sub = jyotish.DASHA_ORDER[(i + index + j) % 9]
                        end = start + length * jyotish.DASHA_YEARS[sub] / 120
                        if end > self.birth:
                            for at in (max(start, self.birth), end - tiny):
                                m, a, _ = jyotish.vimshottari(self.birth, lon, at)
                                self.assertEqual(m, maha)
                                self.assertEqual(a, {"lord": sub, "start": max(start, self.birth), "end": end})
                        start = end
                    self.assertEqual(start, maha["end"])

    def test_outside_timeline(self):
        for dt in (self.birth - timedelta(seconds=1), self.birth.replace(year=2114)):
            ch = jyotish.build_chart(self.birth, 55.75, 37.6, as_of=dt)
            self.assertIsNone(ch["maha_dasha"])
            self.assertIsNone(ch["antar_dasha"])
            self.assertIn("вне шкалы", ch["note"])
            self.assertNotIn("None", infographics.jy_demo_md(ch))


if __name__ == "__main__":
    unittest.main()
