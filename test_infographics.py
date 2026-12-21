# SPDX-License-Identifier: AGPL-3.0-or-later
"""Шаг 4.5 и валидатор SVG на нейтральных картах. Запись только во временные папки."""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

import infographics as ig
import validate_layouts as layouts
from check_cli_errors import call
from json_contract import check_header


FILES = {"bazi": "1_bazi.md", "jyotish": "2_jyotish.md", "hd": "3_human_design.md"}
TEXT = "# Чтение\r\n\r\n## Тень\r\nТекст.\r\n".encode()


class ProfileGraphics(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        r = call("profile_charts.py", ["2024-11-03", "01:30", "Ж", "Нью-Йорк", "--offset", "-4",
                                       "--scratch", tmp.name, "--as-of", "2026-02-10"])
        if r.returncode:
            raise RuntimeError(r.stderr)
        cls.inputs = {k: (Path(r.stdout.strip()) / f"{k}.json").read_bytes() for k in FILES}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="графики ")
        self.addCleanup(tmp.cleanup)
        self.src, self.out = Path(tmp.name) / "карты", Path(tmp.name) / "три чтения"
        self.src.mkdir()
        self.out.mkdir()
        for key, raw in self.inputs.items():
            (self.src / f"{key}.json").write_bytes(raw)
        for file in (*FILES.values(), "4_synthesis.md"):
            (self.out / file).write_bytes(TEXT)

    def batch(self):
        return call("infographics.py", ["--profile", self.src, self.out])

    def test_batch_same_as_products_and_retry(self):
        result = self.batch()
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        retry = self.batch()
        self.assertEqual(retry.returncode, 0)
        self.assertEqual(retry.stderr.count("не дублирую"), 3)
        for name, file in FILES.items():
            src = self.src / f"{name}.json"
            self.assertEqual(src.read_bytes(), self.inputs[name])
            r = call("infographics.py", [src, "--product", name])
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.count("```svg"), 11 if name == "bazi" else 2)
            self.assertEqual((self.out / file).read_bytes(), TEXT + r.stdout.encode())
        self.assertEqual((self.out / "4_synthesis.md").read_bytes(), TEXT)

    def test_demo_uses_chart_year_before_lichun(self):
        result = call("bazi.py", ["2010-02-03", "11:30", "Ж", "--city", "Москва",
                                  "--as-of", "2026-01-15", "--json"])
        self.assertEqual(result.returncode, 0, result.stderr)
        card = json.loads(result.stdout)
        self.assertEqual(card["current_year"]["year"], 2025)
        path = self.src / "demo.json"
        path.write_text(result.stdout, encoding="utf-8")
        demo = call("infographics.py", [path, "--demo-md"])
        self.assertEqual(demo.returncode, 0, demo.stderr)
        self.assertIn("## А конкретно 2025 (流年)", demo.stdout)
        self.assertIn("ветвь 2025 (流年)", demo.stdout)
        self.assertIn(f"стихию Хозяина Дня — **{card['day_master']['element']}**", demo.stdout)
        self.assertEqual(demo.stdout.count("```svg"), 13)

    @unittest.skipUnless(os.name == "posix", "flock доступен на POSIX")
    def test_concurrent_retries(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.batch(), range(4)))
        self.assertEqual([r.returncode for r in results], [0] * 4)
        self.assertEqual(sum(r.stderr.count("не дублирую") for r in results), 9)
        for name, file in FILES.items():
            expected = ig.product_section(name, json.loads(self.inputs[name]))
            self.assertEqual((self.out / file).read_bytes(), TEXT + (expected + "\n").encode())

    def test_wrong_minute_or_repeated_hour_blocks_all_writes(self):
        for local in ("2024-11-03 01:31 UTC-4", "2024-11-03 01:30 UTC-5"):
            card = json.loads(self.inputs["hd"])
            card["input"]["birth_local"] = local
            (self.src / "hd.json").write_text(json.dumps(card), encoding="utf-8")
            r = self.batch()
            self.assertEqual(r.returncode, 2)
            self.assertIn("разные", r.stderr)
            self.assertTrue(all(path.read_bytes() == TEXT for path in self.out.iterdir()))

    def test_existing_unrelated_section_blocks_writes_even_in_last_file(self):
        target = self.out / "3_human_design.md"
        target.write_text("# Чтение\n## Графики к чтению\nИное содержимое\n", encoding="utf-8")
        before = {p: p.read_bytes() for p in self.out.iterdir()}
        result = self.batch()
        self.assertEqual(result.returncode, 2)
        self.assertIn("графики отличаются", result.stderr)
        self.assertEqual(before, {p: p.read_bytes() for p in self.out.iterdir()})

    def test_single_product_skips_read_only_completed_file(self):
        target = self.out / "1_bazi.md"
        args = [self.src / "bazi.json", "--product", "bazi", "--append-to", target]
        self.assertEqual(call("infographics.py", args).returncode, 0)
        before = target.read_bytes()
        target.chmod(0o400)
        result = call("infographics.py", args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("не дублирую", result.stderr)
        self.assertEqual(target.read_bytes(), before)

    def test_bad_card_and_missing_text_do_not_prevent_other_sections(self):
        bad = dict(json.loads(self.inputs["jyotish"]), schema_version=2)
        (self.src / "jyotish.json").write_text(json.dumps(bad), encoding="utf-8")
        (self.out / "1_bazi.md").rename(self.out / "исходник")
        r = self.batch()
        self.assertEqual(r.returncode, 2)
        self.assertIn("schema_version", r.stderr)
        self.assertIn("1_bazi.md", r.stderr)
        self.assertFalse((self.out / "1_bazi.md").exists())
        self.assertEqual((self.out / "2_jyotish.md").read_bytes(), TEXT)
        self.assertIn("```svg", (self.out / "3_human_design.md").read_text(encoding="utf-8"))
        (self.out / "исходник").rename(self.out / "1_bazi.md")
        (self.src / "jyotish.json").write_bytes(self.inputs["jyotish"])
        retry = self.batch()
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual(retry.stderr.count("не дублирую"), 1)

    def test_missing_bazi_still_checks_other_maps(self):
        (self.src / "bazi.json").rename(self.src / "нет карты")
        hd = json.loads(self.inputs["hd"])
        hd["input"]["birth_local"] = "2024-11-03 01:30 UTC-5"
        (self.src / "hd.json").write_text(json.dumps(hd), encoding="utf-8")
        self.assertIn("разные", self.batch().stderr)
        self.assertTrue(all(path.read_bytes() == TEXT for path in self.out.iterdir()))
        (self.src / "hd.json").write_bytes(self.inputs["hd"])
        self.assertEqual(self.batch().returncode, 2)
        for name in ("jyotish", "hd"):
            self.assertIn("```svg", (self.out / FILES[name]).read_text(encoding="utf-8"))

    def test_generator_failure_does_not_append_partial_section(self):
        broken = json.loads(self.inputs["bazi"])
        del broken["element_balance"]
        (self.src / "bazi.json").write_text(json.dumps(broken), encoding="utf-8")
        r = self.batch()
        self.assertEqual(r.returncode, 1)
        self.assertIn("графиков bazi", r.stderr)
        self.assertEqual((self.out / "1_bazi.md").read_bytes(), TEXT)
        self.assertIn("```svg", (self.out / "2_jyotish.md").read_text(encoding="utf-8"))

    def test_bodygraph_geometry_does_not_keep_labels_or_state(self):
        channel = {"centers": "Голова↔Аджна", "gates": "A<&>"}
        reverse = {"centers": "Аджна↔Голова", "defined": False}
        first = {"all_channels": [channel, reverse], "defined_centers": ["Аджна"],
                 "convention_warnings": [{"defined_centers_alt": ["Голова"]}]}
        svg = ig.bodygraph_svg(first)
        ElementTree.fromstring(svg)
        self.assertIn("A&lt;&amp;&gt;", svg)
        self.assertIn("Аджна?", svg)
        self.assertLess(svg.index('x1="176.0"'), svg.index('x1="170.0"'))
        second = ig.bodygraph_svg({"defined_channels": [dict(channel, gates="B")]})
        self.assertIn(">B</text>", second)
        self.assertNotIn("A&lt;", second)
        self.assertNotIn("Аджна?", second)
        self.assertEqual(ig.bodygraph_svg(first), svg)


class Layouts(unittest.TestCase):
    def test_one_worker_no_temp_files(self):
        with (patch.object(sys, "argv", ["validate_layouts.py", "--check-only"]),
              patch.object(subprocess, "Popen", wraps=subprocess.Popen) as launch,
              patch.object(layouts.tempfile, "mkdtemp") as create, redirect_stdout(io.StringIO()) as out):
            self.assertEqual(layouts.main(), 0, out.getvalue())
        self.assertIn("184/184", out.getvalue())
        create.assert_not_called()
        launch.assert_called_once()
        self.assertIn("--layouts", launch.call_args.args[0])

    def test_diagnostic_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = call("validate_layouts.py", [], env={"TMPDIR": tmp})
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            folder = Path(r.stdout.split("JSON-ы рождений: ")[1].strip())
            self.assertEqual(folder.parent.resolve(), Path(tmp).resolve())
            self.assertEqual(len(list(folder.glob("*/*.json"))), 48)
            for path in folder.glob("*/*.json"):
                check_header(json.loads(path.read_bytes()), path.stem, allow_legacy=False)

    def test_boundaries_and_xml_text(self):
        def issues(body):
            return layouts.overflow(f'<svg viewBox="0 0 100 50">{body}</svg>')

        self.assertFalse(issues('<text x="100" y="12" text-anchor="end"><tspan>&amp;</tspan></text>'))
        self.assertFalse(issues('<text x="95" y="12">&amp;</text>'))
        for body in ('<circle cx="99" cy="12" r="6"/>', '<polygon points="0,0 1,54 4,0"/>',
                     '<rect x="50" width="54"/>', '<line x2="-4"/>', '<text y="54">x</text>',
                     '<text x="11" text-anchor="end"><tspan>длинно</tspan></text>'):
            self.assertTrue(issues(body), body)

    def test_incomplete_or_broken_layout_is_failure(self):
        for charts, svg in (({}, None), ({"hd": {}}, RuntimeError("сбой")),
                            ({"hd": {}}, "<svg>"), ({"hd": {}}, "<svg/>"),
                            ({"hd": {}}, '<svg viewBox="0 0 20 20"><line y1="50"/></svg>')):
            with (self.subTest(svg=svg), patch.object(layouts, "BIRTHS", layouts.BIRTHS[:1]),
                  patch.object(layouts, "CHARTS", {"hd": ["bodygraph_svg"]}),
                  patch.object(layouts, "run_calcs", return_value=charts),
                  patch.object(ig, "bodygraph_svg", side_effect=[svg]), redirect_stdout(io.StringIO())):
                self.assertEqual(layouts.validate(None, None), 1)

    def test_cli_must_succeed_and_return_matching_schema(self):
        good = '{"schema": "hd", "schema_version": 1}'
        for reply in ([1, good, "сбой"], [0, "{}", ""], [0, "не JSON", ""],
                      [0, good.replace("hd", "bazi"), ""], [0, good.replace("1", "2"), ""]):
            with self.assertRaises((ValueError, RuntimeError)):
                layouts._decode(reply, "hd")


if __name__ == "__main__":
    unittest.main()
