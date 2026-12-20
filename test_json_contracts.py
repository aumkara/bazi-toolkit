# SPDX-License-Identifier: AGPL-3.0-or-later
"""Контроль структуры JSON на воспроизводимых примерах. --snapshot печатает только ключи и типы."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import mcp_server as mcp
import recheck_profiles
import web
from check_cli_errors import call


BASELINE = Path(__file__).with_name("contracts") / "v1.json"
DAY, TIME, AS_OF = "1990-05-15", "14:30", "2026-11-09"
LOCATION = ["55.75", "37.6", "+4"]


def cli(name, *args, code=0):
    p = call(name + ".py", [*args, "--json"])
    if p.returncode != code:
        raise AssertionError(f"{name}: ожидался код {code}, получен {p.returncode}: {p.stderr[:250]}")
    return json.loads(p.stdout)


def cards(day, gender):
    return {
        "bazi": cli("bazi", day, TIME, gender, "--city", "Москва", "--as-of", AS_OF),
        "jyotish": cli("jyotish", day, TIME, *LOCATION, "--as-of", AS_OF),
        "hd": cli("hd", day, TIME, "+4"),
    }


def save(folder, data):
    paths = []
    for name, result in data.items():
        path = Path(folder) / f"_{name}.json"
        path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        paths.append(str(path))
    return paths


def samples():
    first = cards(DAY, "М")
    results = {
        **first,
        "bazi:no_hour": cli("bazi", DAY, "М", "UTC+3", "--as-of", AS_OF),
        "jyotish:outside": cli("jyotish", DAY, TIME, *LOCATION, "--as-of", DAY),
        "time_window": cli("time_window", DAY, TIME, *LOCATION),
        "gene_keys": cli("gene_keys", DAY, TIME, "+4"),
        "matrix": cli("matrix", DAY),
        "tibetan": cli("tibetan", DAY, "--as-of", AS_OF),
        "qimen": cli("qimen", DAY, TIME, "UTC+5.5"),
        "qimen:zhirun": cli("qimen", DAY, TIME, "UTC+5.5", "--method", "zhirun"),
        "ziwei": cli("ziwei", "--lunar", "1990", "4", "15", "14", "М"),
        "meihua": cli("meihua", "--numbers", "17", "29"),
        "meihua:time": cli("meihua", "--time", DAY, TIME, "--lunar", "1990", "4", "21"),
        "bazi_reverse": cli("bazi_reverse", "庚午", "辛巳", "庚辰", "癸未", "UTC+4", "--from", "1980", "--to", "2000"),
        "cli_error": cli("bazi", "invalid", code=2),
        "historical_utc_offset": mcp.historical_utc_offset("Москва", DAY, TIME),
        "web_meta": web.meta(web._city_index()[0]),
        "web_bazi": web.compute(dict(date=DAY, time=TIME, gender="М", city="Москва", as_of=AS_OF)),
    }
    with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
        paths = save(a, first)
        results["retro_signals"] = cli("retro_signals", "--bazi", paths[0], "--jyotish", paths[1], "--as-of", AS_OF)
        for gender, suffix in (("Ж", ""), ("М", ":both_roles")):
            results["compat" + suffix] = cli("compat", *paths, *save(b, cards("1990-05-17", gender)))
    return results


def shape(value):
    """Снимок без значений. У однородного списка достаточно одного образца."""
    if isinstance(value, dict):
        return {key: shape(v) for key, v in value.items()}
    if isinstance(value, list):
        items = [shape(v) for v in value]
        return items[:1] if items and all(item == items[0] for item in items) else items
    return {str: "string", bool: "boolean", int: "integer", float: "number", type(None): "null"}[type(value)]


def legacy_view(expected, actual, path):
    """Проверить типы и вернуть только поля прежнего формата, в том числе внутри массивов."""
    if isinstance(expected, dict) and isinstance(actual, dict):
        result = {}
        for key, child in expected.items():
            if key not in actual:
                raise AssertionError(f"{path}.{key}: поле исчезло")
            result[key] = legacy_view(child, actual[key], f"{path}.{key}")
        return result
    if isinstance(expected, list) and isinstance(actual, list):
        if len(expected) == 1 and actual:
            expected = expected * len(actual)
        if len(actual) != len(expected):
            raise AssertionError(f"{path}: ожидалось элементов {len(expected)}, получено {len(actual)}")
        return [legacy_view(child, item, f"{path}[{i}]") for i, (child, item) in enumerate(zip(expected, actual))]
    kind = "object" if isinstance(actual, dict) else "array" if isinstance(actual, list) else shape(actual)
    wanted = "object" if isinstance(expected, dict) else "array" if isinstance(expected, list) else expected
    if kind != wanted:
        raise AssertionError(f"{path}: ожидалось {wanted}, получено {kind}")
    return actual


class ContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.expected = json.loads(BASELINE.read_text(encoding="utf-8"))
        cls.results = samples()

    def check_header(self, result, name):
        self.assertEqual(result.get("schema"), name)
        self.assertIs(type(result.get("schema_version")), int)
        self.assertEqual(result["schema_version"], 1)

    def test_baseline(self):
        from json_contract import VERSIONS
        self.assertEqual(self.expected.keys(), self.results.keys())
        self.assertEqual({name.split(":")[0] for name in self.results} | {"web_error"}, set(VERSIONS))
        for name, result in self.results.items():
            with self.subTest(case=name):
                self.check_header(result, name.split(":")[0])
                self.assertEqual("error" in result, name == "cli_error")
                legacy_view(self.expected[name], result, name)
        self.assertEqual(self.results["web_bazi"]["chart"], self.results["bazi"])

    def test_fixed_sizes(self):
        # У однородных массивов снимок хранит только тип элемента. Здесь размер важен сам по себе.
        for case, key, count in (("web_meta", "years", 2), ("bazi_reverse", "range", 2),
                                 ("bazi_reverse", "pillars", 4), ("jyotish", "grahas", 9),
                                 ("jyotish", "house_lords", 12), ("hd", "all_channels", 36),
                                 ("gene_keys", "spheres", 11), ("ziwei", "sihua", 4)):
            with self.subTest(case=case, key=key):
                self.assertEqual(len(self.results[case][key]), count)
        for side in ("personality", "design"):
            self.assertEqual(len(self.results["hd"]["activations"][side]), 13)

    def test_mcp(self):
        tools = {
            mcp.bazi_chart: ("bazi", dict(date=DAY, time=TIME, gender="М", city="Москва", as_of=AS_OF)),
            mcp.historical_utc_offset: ("historical_utc_offset", dict(city="Москва", date=DAY, time=TIME)),
            mcp.jyotish_chart: ("jyotish", dict(date=DAY, time=TIME, city="Москва", as_of=AS_OF)),
            mcp.human_design_chart: ("hd", dict(date=DAY, time=TIME, city="Москва")),
            mcp.gene_keys_profile: ("gene_keys", dict(date=DAY, time=TIME, city="Москва")),
            mcp.tibetan_year: ("tibetan", dict(date=DAY, as_of=AS_OF)),
            mcp.qimen_board: ("qimen", dict(datetime_local=f"{DAY} {TIME}", utc_offset=5.5)),
            mcp.ziwei_chart: ("ziwei", dict(lunar_year=1990, lunar_month=4, lunar_day=15, hour=14, gender="М")),
            mcp.meihua_cast: ("meihua", dict(numbers=[17, 29])),
            mcp.bazi_find_dates: ("bazi_reverse", dict(year_pillar="庚午", month_pillar="辛巳", day_pillar="庚辰",
                                                     hour_pillar="癸未", year_from=1980, year_to=2000, utc_offset=4)),
        }
        self.assertEqual(set(mcp.TOOLS), set(tools))
        for tool, (schema, args) in tools.items():
            with self.subTest(tool=tool.__name__):
                result = tool(**args)
                self.check_header(result, schema)
                legacy_view(self.expected[schema], result, tool.__name__)

    def test_mcp_rejects_mismatched_cli(self):
        # При обновлении файлов на диске живой сервер может запустить калькулятор другой версии.
        for code, response in ((0, {"input": {}}), (0, self.results["hd"]),
                               (0, dict(self.results["bazi"], schema_version=2)),
                               (2, dict(self.results["cli_error"], schema_version=2))):
            with self.subTest(code=code, schema=response.get("schema")), patch.object(mcp.subprocess, "run") as run:
                run.return_value.returncode = code
                run.return_value.stdout = json.dumps(response)
                result = mcp.bazi_chart(DAY, TIME, gender="М", city="Москва")
                self.assertEqual(result["kind"], "internal")
                self.assertIn("schema", result["error"])

    def test_legacy_readers(self):
        systems = ("bazi", "jyotish", "hd", "gene_keys", "tibetan", "time_window", "retro_signals")
        old = {name: legacy_view(self.expected[name], self.results[name], name) for name in systems}
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as second:
            paths = save(folder, old)
            before = [Path(p).read_bytes() for p in paths]
            self.assertNotIn("schema", old["bazi"])
            self.assertEqual(recheck_profiles.recheck(folder), ("OK", {}))
            b, j, h = old["bazi"], old["jyotish"], old["hd"]
            texts = {
                "1_bazi.md": "Столпы: " + " ".join(p["name"] for p in b["pillars"].values()),
                "2_jyotish.md": f"Лагна {j['lagna']['rashi']}, Луна {j['moon_nakshatra']['nakshatra']}.",
                "3_human_design.md": f"Тип {h['type']}, профиль {h['profile']}.",
            }
            for name, text in texts.items():
                (Path(folder) / name).write_text(text, encoding="utf-8")
            check = call("fact_check_reading.py", [folder])
            self.assertEqual(check.returncode, 0, check.stdout)
            self.assertEqual(call("bazi_report.py", [paths[0], "--sections", "pillars"]).returncode, 0)
            self.assertEqual(call("infographics.py", [paths[2], "--product", "hd"]).returncode, 0)
            other = save(second, cards("1990-05-17", "Ж"))
            self.assertEqual(cli("compat", *paths[:3], *other), self.results["compat"])
            self.assertEqual(cli("retro_signals", "--bazi", paths[0], "--jyotish", paths[1], "--as-of", AS_OF),
                             self.results["retro_signals"])
            self.assertEqual([Path(p).read_bytes() for p in paths], before)
        with tempfile.TemporaryDirectory() as folder:
            save(folder, {name: self.results[name] for name in systems})
            self.assertEqual(recheck_profiles.recheck(folder), ("OK", {}))

    def test_future_version(self):
        with tempfile.TemporaryDirectory() as folder:
            bad = dict(self.results["bazi"], schema_version=2)
            paths = save(folder, {"bazi": bad, "jyotish": self.results["jyotish"], "hd": self.results["hd"]})
            with self.assertRaisesRegex(RuntimeError, r"_bazi.json: .*schema_version"):
                recheck_profiles.recheck(folder)
            for result in (cli("compat", *paths, *paths, code=2),
                           cli("retro_signals", "--bazi", paths[0], "--jyotish", paths[1], code=2)):
                self.check_header(result, "cli_error")
                self.assertEqual(result["error"]["kind"], "input")
                self.assertIn("schema_version", result["error"]["message"])
            reading = Path(folder) / "reading.md"
            reading.write_text("Проверка", encoding="utf-8")
            for script, args, code in (("bazi_report.py", [paths[0]], 2),
                                       ("infographics.py", [paths[0], "--product", "bazi", "--append-to", str(reading)], 2),
                                       ("fact_check_reading.py", ["--bazi", str(reading), paths[0]], 1)):
                p = call(script, args)
                self.assertEqual(p.returncode, code)
                self.assertIn("schema_version", p.stderr + p.stdout)
                self.assertNotIn("Traceback", p.stderr)
            self.assertEqual(reading.read_text(encoding="utf-8"), "Проверка")

    def test_header_validation(self):
        from json_contract import SchemaError, payload, versioned
        old = {"input": {}}
        tagged = versioned("hd", old)
        self.assertEqual(payload(tagged, "hd"), old)
        self.assertEqual(payload(old, "hd"), old)
        with self.assertRaises(SchemaError):
            payload(old, "hd", allow_legacy=False)
        self.assertEqual(old, {"input": {}})
        self.check_header(tagged, "hd")
        for result in ({"schema": "hd"}, {"schema_version": 1}, versioned("bazi", old),
                       *(dict(tagged, schema_version=v) for v in (None, True, 1.0, "1", 0, 2))):
            with self.subTest(result=result), self.assertRaises(SchemaError):
                payload(result, "hd")
        with self.assertRaises(RuntimeError):
            versioned("hd", tagged)

    def test_comparison(self):
        old = {"rows": [{"n": 1, "note": None}]}
        spec = shape(old)
        self.assertEqual(legacy_view(spec, {"rows": [dict(old["rows"][0], extra=True)]}, "x"), old)
        for row in ({"n": 1}, {"n": False, "note": None}, {"n": 1.0, "note": None}, {"n": 1, "note": {}}):
            with self.assertRaisesRegex(AssertionError, r"x\.rows\[1\]\."):
                legacy_view(spec, {"rows": [old["rows"][0], row]}, "x")
        for broken in ({}, {"rows": []}, {"rows": "text"}, {"rows": [None]}):
            with self.assertRaisesRegex(AssertionError, r"x\.rows"):
                legacy_view(spec, broken, "x")


if __name__ == "__main__":
    if sys.argv[1:] == ["--snapshot"]:
        print(json.dumps(shape(samples()), ensure_ascii=False, indent=2, sort_keys=True))
    else:
        unittest.main()
