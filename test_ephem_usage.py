# SPDX-License-Identifier: AGPL-3.0-or-later
"""Сверка положений тел, активаций и окна устойчивости с полными расчётами."""
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import bazi
import ephem_core as ec
import gene_keys
import hd
import jyotish
import time_window
from chart_input import wall_to_utc


UTC = datetime(1990, 3, 3, 12, 0, tzinfo=timezone.utc)


class EphemerisTests(unittest.TestCase):
    def test_selected_bodies_and_opposites(self):
        jd = ec.jd_ut(UTC)
        # Производное тело может стоять перед исходным или запрашиваться отдельно.
        names = ("south_node_true", "earth", "sun", "south_node_mean", "node_true")
        for sidereal in (False, True):
            with self.subTest(sidereal=sidereal):
                full = ec.longitudes(jd, sidereal)
                with patch.object(ec.swe, "calc_ut", wraps=ec.swe.calc_ut) as calc:
                    subset = ec.longitudes(jd, sidereal, bodies=names)
                    self.assertEqual(ec.longitudes(jd, sidereal, bodies=()), {})
                self.assertEqual(tuple(subset), names)
                self.assertEqual(subset, {key: full[key] for key in names})
                self.assertCountEqual([c.args[1] for c in calc.call_args_list],
                                      [ec.swe.SUN, ec.swe.TRUE_NODE, ec.swe.MEAN_NODE])

    def test_design_positions_match_returned_jd(self):
        jd = ec.jd_ut(UTC)
        # При исчерпании итераций последнее вычисленное Солнце относится к предыдущему JD.
        for steps in (0, 1, 60):
            with self.subTest(steps=steps), patch.object(ec, "_DESIGN_STEPS", steps):
                design, positions = ec.design_longitudes(jd, personality=("earth",), design=("sun", "moon"))
                self.assertEqual(design, ec.design_jd(jd, max_iter=steps))
                self.assertEqual(positions["personality"], ec.longitudes(jd, bodies=("earth",)))
                self.assertEqual(positions["design"], ec.longitudes(design, bodies=("sun", "moon")))

    def test_no_repeated_queries(self):
        # Число итераций Ньютона для Солнца зависит от даты. Остальные тела
        # считаем по одному разу на момент и систему координат.
        for run, args, non_solar in (
            (hd.build_chart, (UTC,), 22),
            (hd.activations, (UTC,), 20),
            (gene_keys.build_profile, (UTC,), 7),
            (jyotish.build_chart, (UTC, 55.75, 37.62, UTC), 8),
        ):
            with self.subTest(fn=run), patch.object(ec.swe, "calc_ut", wraps=ec.swe.calc_ut) as calc:
                run(*args)
                queries = [c.args for c in calc.call_args_list]
                self.assertEqual(len(queries), len(set(queries)))
                self.assertEqual(sum(body != ec.swe.SUN for _, body, _ in queries), non_solar)

    def test_nodes_and_design(self):
        jd = ec.jd_ut(UTC)
        design = ec.design_jd(jd)
        for node in ("node_true", "node_mean"):
            with self.subTest(node=node):
                chart = hd.build_chart(UTC, node=node)
                self.assertEqual(hd.window_values(jd, node), {k: chart[k] for k in ("type", "authority", "profile")})
                warning, = chart["convention_warnings"]
                self.assertEqual(warning["current"], node)
                self.assertEqual(warning["canonical"], "node_true")
                self.assertNotEqual(warning["alternative"], node)
                act = hd.activations(UTC, node)
                self.assertEqual(act["design_jd"], design)
                for side, moment in (("personality", jd), ("design", design)):
                    self.assertEqual(chart["activations"][side], act[side])
                    self.assertEqual([a["body"] for a in act[side]], hd.hd_bodies(node))
                    full = ec.longitudes(moment)
                    for a in act[side]:
                        gate, line, residual = hd.gate_line(full[a["body"]]["lon"])
                        self.assertEqual((gate, line), (a["gate"], a["line"]))
                        self.assertEqual(hd.line_substructure(residual)[:3], (a["color"], a["tone"], a["base"]))
                env = chart["phs"]["environment"]
                self.assertEqual((env["color"], env["tone"]), (act["design"][2]["color"], act["design"][2]["tone"]))

    def test_gene_keys_match_hd(self):
        for dt in (UTC, UTC + timedelta(days=73), UTC.replace(year=2000)):
            act = hd.activations(dt)
            for sphere in gene_keys.build_profile(dt)["spheres"]:
                item = next(a for a in act[sphere["side"]] if a["body"] == sphere["body"])
                for key in ("gate", "line", "minutes_to_line_change"):
                    self.assertEqual(sphere[key], item[key])


class WindowTests(unittest.TestCase):
    def test_window_values_match_full_charts(self):
        for wall, lat, lon, offset in (
            (datetime(1990, 5, 15, 0, 1), 55.75, 37.62, 4),
            (datetime(2000, 2, 29, 23, 59), 27.7, 85.3, 5.75),
            (datetime(1990, 3, 3, 22, 30), 40.71, -74, -5),
            (datetime(2024, 3, 20, 12, 0), 71.4, 35.5, 2.313333),
        ):
            with self.subTest(wall=wall, offset=offset):
                utc = wall_to_utc(wall, offset)
                h = hd.build_chart(utc)
                j = jyotish.build_chart(utc, lat, lon, as_of=utc)
                solar = time_window._solar(wall, lon, offset)
                b = bazi.build_chart_data(*solar[:5], tz_off=offset, wall=wall.timetuple()[:5],
                                          as_of=wall.date())
                w = time_window.build_window(wall, lat, lon, offset, span=10)
                self.assertEqual({i["key"]: i["value"] for i in w["items"]}, {
                    "type": h["type"], "authority": h["authority"], "profile": h["profile"],
                    "lagna": j["lagna"]["rashi"], "moon_nakshatra": j["moon_nakshatra"]["nakshatra"],
                    "hour_pillar": b["pillars"]["hour"]["name"], "day_pillar": b["pillars"]["day"]["name"],
                })

    def test_window_reuses_only_within_one_call(self):
        args = datetime(1990, 3, 11, 14, 30), 55.75, 37.62, 3
        with patch.object(hd, "build_chart") as h, patch.object(jyotish, "build_chart") as j, \
                patch.object(ec.swe, "calc_ut", wraps=ec.swe.calc_ut) as calc:
            for _ in range(2):
                calc.reset_mock()
                time_window.build_window(*args, span=10)
                queries = [c.args for c in calc.call_args_list]
                self.assertTrue(queries)
                self.assertEqual(len(queries), len(set(queries)))
                self.assertEqual({body for _, body, flags in queries if flags & ec.swe.FLG_SIDEREAL},
                                 {ec.swe.MOON})
            h.assert_not_called()
            j.assert_not_called()

    def test_multiple_changes_on_one_minute(self):
        wall = datetime(1990, 3, 11, 14, 30)
        w = time_window.build_window(wall, 55.75, 37.62, 3, span=173)
        items = {i["key"]: i for i in w["items"]}
        self.assertEqual(w["stable_window_core"]["limited_by_before"], ["type", "authority", "profile"])
        for key in ("type", "authority", "profile"):
            self.assertEqual(items[key]["earlier"]["minutes"], 9)
        self.assertEqual(items["profile"]["later"]["minutes"], 173)
        utc = wall_to_utc(wall, 3)
        self.assertEqual(w["conventions"]["hd"], hd.build_chart(utc)["node_convention"])
        self.assertEqual(w["conventions"]["jyotish"], jyotish.build_chart(utc, 55.75, 37.62, as_of=utc)["conventions"])


if __name__ == "__main__":
    unittest.main()
