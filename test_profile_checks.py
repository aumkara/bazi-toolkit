# SPDX-License-Identifier: AGPL-3.0-or-later
"""Синтетические карты: ошибки инструментов, подмена человека, пересчёт архива."""
import json
import tempfile
import unittest
from pathlib import Path

import mcp_server as mcp
import recheck_profiles
from check_cli_errors import call
from chart_input import match_birth


class ProfileChecks(unittest.TestCase):
    def test_fractional_offset(self):
        date, time, offset = "1990-05-15", "14:30", 4.123456
        b = mcp.bazi_chart(date, time, gender="М", utc_offset=offset)
        j = mcp.jyotish_chart(date, time, 55.75, 37.6, offset)
        h = mcp.human_design_chart(date, time, offset)
        self.assertEqual(match_birth(b, jyotish=j, hd=h)[1], offset)

    def test_mcp_rejects_bad_inputs(self):
        for moment in ("abc def", "2026-04-08 1430", "2026-02-31 14:30", "--json --json"):
            with self.subTest(moment=moment):
                self.assertEqual(mcp.qimen_board(moment, 3)["kind"], "input")
        for response in (
            mcp.bazi_chart("1990-05-15", "1430", gender="М", utc_offset=4),
            mcp.historical_utc_offset("Москва", "1990-05-15", "14:30", 99),
            mcp.jyotish_chart("1990-05-15", "14:30", 155.75, 37.6, 4),
            mcp.jyotish_chart("1990-05-15", "14:30", 55.75, None, 4),
            mcp.meihua_cast(datetime_local="2026-04-08 29:70", lunar=[2026, 2, 21]),
            mcp.meihua_cast(numbers=[17, 29], month=0),
        ):
            self.assertEqual(response.get("kind"), "input")

    @staticmethod
    def cards(day, gender):
        return [
            mcp.bazi_chart(day, "14:30", gender=gender, city="Москва"),
            mcp.jyotish_chart(day, "14:30", city="Москва", as_of="1993-09-02T07:00:00+03:00"),
            mcp.human_design_chart(day, "14:30", city="Москва"),
        ]

    def test_compat_rejects_swapped_cards(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            cards = self.cards("1990-05-15", "М") + self.cards("1990-05-17", "Ж")
            for i, card in enumerate(cards):
                path = Path(tmp) / f"{i}.json"
                path.write_text(json.dumps(card), encoding="utf-8")
                paths.append(str(path))
            result = call("compat.py", [*paths, "--json"])
            result.check_returncode()
            self.assertEqual(float(json.loads(result.stdout)["jyotish"]["total_display"]), 26.5)
            for i in (1, 2, 4, 5):
                wrong = paths.copy()
                wrong[i] = paths[(i + 3) % 6]
                result = call("compat.py", [*wrong, "--json"])
                self.assertEqual(result.returncode, 2)
                error = json.loads(result.stdout)["error"]
                self.assertEqual(error["kind"], "input")
                self.assertIn("Карты A" if i < 3 else "Карты B", error["message"])
            for local in ("1990-05-15 14:30 UTC+3", "1990-05-15 13:04 UTC+4", None):
                cards[2]["input"]["birth_local"] = local
                Path(paths[2]).write_text(json.dumps(cards[2]), encoding="utf-8")
                self.assertEqual(call("compat.py", [*paths, "--json"]).returncode, 2)

    def test_archive_missing_fields_and_replay(self):
        # 04:00 UTC — уже новая махадаша, в 00:00 UTC ещё старая.
        b, j, h = self.cards("1990-05-15", "М")
        self.assertEqual(j["dasha_as_of_utc"], "1993-09-02T04:00:00+00:00")
        self.assertEqual(j["maha_dasha"]["lord"], "Луна")
        original = {"_bazi.json": b, "_jyotish.json": j, "_hd.json": h,
                    "_gene_keys.json": mcp.gene_keys_profile("1990-05-15", "14:30", city="Москва"),
                    "_tibetan.json": mcp.tibetan_year("1990-05-15")}
        with tempfile.TemporaryDirectory() as tmp:
            def save():
                for name, card in original.items():
                    (Path(tmp) / name).write_text(json.dumps(card), encoding="utf-8")
            save()
            self.assertEqual(recheck_profiles.recheck(tmp), ("OK", {}))
            missing = {"_bazi.json": "geju", "_jyotish.json": "tropical", "_hd.json": "phs"}
            for name, key in missing.items():
                del original[name][key]
            save()
            status, diff = recheck_profiles.recheck(tmp)
            self.assertEqual(status, "CHANGED")
            self.assertEqual(diff, {name: ["+" + key] for name, key in missing.items()})
            j["antar_dasha"] = None
            b["input"]["time"] = "13:03"
            save()
            _, diff = recheck_profiles.recheck(tmp)
            self.assertTrue(any("antar_dasha" in row for row in diff["_jyotish.json"]))
            self.assertTrue(any("input.time" in row for row in diff["_bazi.json"]))


if __name__ == "__main__":
    unittest.main()
