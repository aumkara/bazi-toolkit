# SPDX-License-Identifier: AGPL-3.0-or-later
"""Контракты ввода: местная минута, смещение и календарная дата в разных командах."""
import io
import json
import unittest
from datetime import date, datetime, time, timezone
from unittest.mock import patch

import mcp_server
import web
import ziwei
from chart_input import (birth_utc, checked_offset, format_offset, parse_clock, parse_date,
                         parse_offset, wall_to_utc)
from check_cli_errors import call, is_cli_error
from cli_errors import InputError


class ChartInputTests(unittest.TestCase):
    def test_strict_calendar(self):
        self.assertEqual(parse_date("2000-02-29"), date(2000, 2, 29))
        self.assertEqual(parse_clock("00:00"), time(0))
        for parse, invalid in (
            (parse_date, ["1900-02-29", "2000-2-29", "20000229", "2000-W09-2", None]),
            (parse_clock, ["24:00", "23:60", "0:00", "1430", "12:30:00", "00:00Z", None]),
        ):
            for value in invalid:
                with self.subTest(value=value), self.assertRaises((ValueError, InputError)):
                    parse(value)

    def test_offset_round_trip(self):
        for raw, hours, canonical in (
            ("UTC−12", -12, "-12"), ("utc+14.0", 14, "+14"), ("+-5", -5, "-5"),
            ("-0.0", 0, "+0"), ("+.5", 0.5, "+0.5"), ("UTC+5.75", 5.75, "+5.75"),
            ("-0.0000001", -1e-7, "-0.0000001"), ("4.123456", 4.123456, "+4.123456"),
        ):
            with self.subTest(raw=raw):
                off = parse_offset(raw)
                self.assertEqual(off, hours)
                self.assertIs(type(off), type(hours))
                self.assertEqual(format_offset(off), canonical)
                self.assertEqual(parse_offset(canonical), off)
        for raw in ("UTC", "UTC+14.01", "-12.01", "+5:30", "1e1", "nan", "inf", "++3"):
            with self.subTest(raw=raw), self.assertRaises(InputError):
                parse_offset(raw)
        for value in (True, None, "4", float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaises(InputError):
                checked_offset(value)

    def test_utc_date_rollover(self):
        for day, clock, offset, expected in (
            ("2000-03-01", "00:00", "+5.75", datetime(2000, 2, 29, 18, 15, tzinfo=timezone.utc)),
            ("1999-12-31", "23:59", "UTC-3.5", datetime(2000, 1, 1, 3, 29, tzinfo=timezone.utc)),
        ):
            with self.subTest(offset=offset):
                utc, hours = birth_utc(day, clock, ["--json", offset])
                self.assertEqual(utc, expected)
                self.assertIs(utc.tzinfo, timezone.utc)
                self.assertEqual(hours, parse_offset(offset))
        for args in ([], ["--json"], ["+3", "+4"]):
            with self.assertRaises(InputError):
                birth_utc("2000-03-01", "00:00", args)
        with self.assertRaises(ValueError):
            wall_to_utc(datetime(2000, 3, 1, tzinfo=timezone.utc), 4)

    def test_web_keeps_year_and_quarter_hour_limits(self):
        data = {"date": "2000-02-29", "gender": "М", "utc_offset": 5.75}
        self.assertIsNone(web.parse_params(data, {})["time"])
        self.assertEqual(web.parse_params(dict(data, time="00:00"), {})["time"], "00:00")
        for changes in ({"date": "1899-12-31"}, {"as_of": "2101-01-01"}, {"date": "2000-2-29"},
                        {"time": "0:00"}, {"time": "24:00"}, {"utc_offset": True}, {"utc_offset": 5.1}):
            with self.subTest(**changes), self.assertRaises(web.BadRequest) as error:
                web.parse_params({**data, **changes}, {})
            self.assertEqual(error.exception.status, 400)

    def test_mcp_checks_time_before_calling_cli(self):
        day = "2000-02-29"
        with patch.object(mcp_server, "_run") as run:
            for result in (mcp_server.bazi_chart(day, "24:00", gender="М", city="Москва"),
                           mcp_server.qimen_board(day + " 24:00", 3),
                           mcp_server.human_design_chart(day, "24:00", city="Москва"),
                           mcp_server.historical_utc_offset("Москва", day, "24:00")):
                self.assertEqual(result["kind"], "input")
            run.assert_not_called()


class CalculatorInputTests(unittest.TestCase):
    def output(self, script, *args):
        result = call(script + ".py", list(args))
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_birth_local_is_wall_time(self):
        for script, extra in (("hd", []), ("gene_keys", []), ("jyotish", ["55.75", "37.62"])):
            with self.subTest(script=script):
                data = json.loads(self.output(script, "1999-12-31", "23:59", *extra, "utc−3.50", "--json"))
                self.assertEqual(data["input"]["birth_local"], "1999-12-31 23:59 UTC-3.5")

    def test_text_offset_can_be_passed_back_to_cli(self):
        for script, args in (("bazi", ["1990-05-15", "00:00", "М"]),
                             ("bazi_reverse", ["庚午", "辛巳", "庚辰", "--from", "1990", "--to", "1990"]),
                             ("jieqi", ["--month", "1990-05-15", "00:00"])):
            for zone in ("UTC+4.123456", "UTC-0.0000001"):
                with self.subTest(script=script, zone=zone):
                    self.assertIn(zone + ")", self.output(script, *args, zone))

    def check_cli_errors(self, cases):
        for script, args in cases:
            with self.subTest(script=script, args=args):
                result = call(script + ".py", [*args, "--json"])
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertTrue(is_cli_error(json.loads(result.stdout), "input"))

    def test_strict_cli_errors(self):
        self.check_cli_errors((
            ("bazi", ["1990-5-5", "UTC+8"]),
            ("qimen", ["1990-05-05", "0:30", "UTC+8"]),
            ("meihua", ["--time", "1990-5-5", "00:30", "--lunar", "1990", "4", "11"]),
            ("time_window", ["1990-05-05", "0:30", "55.75", "37.62", "+4"]),
            ("hd", ["0001-01-01", "00:00", "+14"]),
        ))

    def test_midnight_cannot_silently_change_the_day(self):
        self.check_cli_errors((
            ("bazi", ["2000-02-29", "24:00", "UTC+3"]),
            ("hd", ["2000-02-29", "24:00", "+3"]),
            ("qimen", ["2000-02-29", "24:00", "UTC+3"]),
            ("time_window", ["2000-02-29", "24:00", "55.75", "37.62", "+3"]),
            ("meihua", ["--time", "2000-02-29", "24:00", "--lunar", "2000", "1", "25"]),
        ))

    def test_ziwei_rejects_bad_input_before_conversion(self):
        self.check_cli_errors((
            ("ziwei", ["--solar", "1900-02-29", "14", "М"]),
            ("ziwei", ["--solar", "2000-02-29", "24", "М"]),
            ("ziwei", ["--solar", "2000-02-29"]),
        ))

    def test_short_fields_in_older_commands(self):
        for script, extra in (("matrix", []), ("tibetan", ["--as-of", "2026-11-09"])):
            with self.subTest(script=script):
                short = json.loads(self.output(script, "1990-5-5", *extra, "--json"))
                padded = json.loads(self.output(script, "1990-05-05", *extra, "--json"))
                self.assertEqual(short.pop("input")["birth"], "1990-5-5")
                padded.pop("input")
                self.assertEqual(short, padded)
        self.assertTrue(self.output("timezones", "Нью-Йорк", "2024-11-3", "1:30", "UTC-4").startswith("UTC-4 "))
        for mode in ("--chart", "--month"):
            self.assertIn("Год Ба Цзы: 1989", self.output("jieqi", mode, "1990-2-4", "0:30"))
            self.assertIn("Год Ба Цзы: 1990", self.output("jieqi", mode, "1990-2-4"))

    def test_ziwei_solar_input_without_optional_library(self):
        lunar = {"year": 1990, "month": 4, "day": 11, "is_leap_month": False}
        with patch.object(ziwei, "solar_to_lunar", return_value=lunar) as convert, \
                patch("sys.argv", ["ziwei.py", "--solar", "1990-5-5", "14", "М", "--json"]), \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            ziwei.main()
            convert.assert_called_once_with(1990, 5, 5)
            self.assertEqual(json.loads(out.getvalue())["input"]["source"]["date"], "1990-05-05")

    def test_jieqi_at_lichun(self):
        # Личунь 1990: 4 февраля в 02:14 UTC. В Нью-Йорке ещё 3 февраля.
        for mode in ("--chart", "--month"):
            for day, zone, before, after in (("1990-02-04", "UTC+5.5", "07:30", "08:00"),
                                             ("1990-02-03", "UTC-5", "21:00", "21:30")):
                for clock, year in ((before, 1989), (after, 1990)):
                    with self.subTest(mode=mode, zone=zone, clock=clock):
                        text = self.output("jieqi", mode, day, clock, zone)
                        self.assertIn(f"Год Ба Цзы: {year}", text)
                        self.assertIn(f"({zone})", text)

    def test_auxiliary_cli_bad_input(self):
        for script, args in (
            ("jieqi", ["--chart", "1900-02-29"]),
            ("jieqi", ["--month", "2000-02-29", "24:00"]),
            ("jieqi", ["--month", "2000-02-29", "UTC+15"]),
            ("jieqi", ["--chart", "2000-02-29", "UTC+0", "UTC+1"]),
            ("jieqi", ["--month", "2000-02-29", "00:00", "00:01"]),
            ("timezones", ["Москва", "2000-02-29", "24:00"]),
            ("timezones", ["Москва", "2000-02-29", "00:00", "UTC+15"]),
        ):
            with self.subTest(script=script, args=args):
                result = call(script + ".py", args)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertTrue(result.stderr.startswith("ОШИБКА: "), result.stderr)
                self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
