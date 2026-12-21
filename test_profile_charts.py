# SPDX-License-Identifier: AGPL-3.0-or-later
"""Шаг 2 профиля: нейтральные данные, совместимость с CLI и изоляция запусков."""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import bazi
import cli_errors
import profile_charts as runner
import recheck_profiles
from chart_input import match_birth
from check_cli_errors import call
from json_contract import check_header


PERSON = ["1990-05-15", "14:30", "М", "Москва"]
FOLD = ["2024-11-03", "01:30", "Ж", "Нью-Йорк"]
CORE = ("bazi", "jyotish", "hd")


def load(folder, name):
    return json.loads((folder / f"{name}.json").read_bytes())


class ProfileCharts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="шаг 2 ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.scratch = ["--scratch", str(self.root)]

    def calculate(self, *args):
        result = call("profile_charts.py", [*args, *self.scratch])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        folder = Path(result.stdout.strip())
        self.assertEqual(folder.parent, self.root)
        self.assertTrue(folder.is_dir())
        self.assertEqual(folder.stat().st_mode & 0o077, 0)
        for path in folder.iterdir():
            self.assertEqual(path.stat().st_mode & 0o077, 0)
        return folder

    def test_same_seven_files_as_separate_cli_and_archive(self):
        day, clock, gender, city = PERSON
        at = "1993-09-02"
        moment = at + "T07:00:00.123456+03:00"
        folder = self.calculate(*PERSON, "--offset", "4", "--as-of", at, "--dasha-as-of", moment,
                                "--years", "2", "--span", "51")
        commands = {
            "bazi": [day, clock, gender, "--city", city, "UTC4", "--as-of", at],
            "jyotish": [day, clock, "55.75", "37.6", "4", "--as-of", moment],
            "hd": [day, clock, "4"],
            "gene_keys": [day, clock, "4"],
            "tibetan": [day, "--as-of", at],
            "time_window": [day, clock, "55.75", "37.6", "4", "--span", "51"],
            "retro_signals": ["--bazi", folder / "bazi.json", "--jyotish", folder / "jyotish.json",
                              "--years", "2", "--as-of", at],
        }
        self.assertEqual({p.name for p in folder.iterdir()}, {f"{name}.json" for name in commands})
        archive = self.root / "archive"
        archive.mkdir()
        for name, args in commands.items():
            with self.subTest(name=name):
                result = call(name + ".py", [*args, "--json"])
                self.assertEqual(result.returncode, 0, result.stderr)
                data = (folder / f"{name}.json").read_bytes()
                self.assertEqual(data, result.stdout.encode())
                check_header(json.loads(data), name, allow_legacy=False)
                (archive / f"_{name}.json").write_bytes(data)
        jy = load(folder, "jyotish")
        self.assertEqual(jy["dasha_as_of_utc"], at + "T04:00:00.123456+00:00")
        self.assertEqual(jy["maha_dasha"]["lord"], "Луна")
        self.assertEqual(recheck_profiles.recheck(str(archive)), ("OK", {}))

    def test_pair_keeps_both_occurrences_of_wall_minute(self):
        folder = self.calculate(*FOLD, "--offset", "-4", "--second", *FOLD[:2], "М", FOLD[3],
                                "--second-offset", "-5")
        paths = [folder / f"{tag}_{name}.json" for tag in "AB" for name in CORE]
        self.assertEqual(set(folder.iterdir()), set(paths))
        for tag, offset, gender in (("A", -4, "женский"), ("B", -5, "мужской")):
            cards = {key: load(folder, f"{tag}_{key}") for key in CORE}
            for key, card in cards.items():
                check_header(card, key, allow_legacy=False)
            self.assertEqual(match_birth(**cards), (datetime(2024, 11, 3, 1, 30), offset))
            self.assertEqual(cards["bazi"]["input"]["gender"], gender)
            self.assertEqual(cards["bazi"]["input"]["utc_offset_options"], [-4, -5])
        self.assertEqual(load(folder, "A_jyotish")["dasha_as_of_utc"], load(folder, "B_jyotish")["dasha_as_of_utc"])
        result = call("compat.py", [*paths, "--json"])
        self.assertEqual(result.returncode, 0, result.stderr)
        check_header(json.loads(result.stdout), "compat", allow_legacy=False)

    def test_one_process_one_check_per_run(self):
        moment = datetime(2026, 2, 4, 0, 0, 0, 123456, tzinfo=timezone.utc)
        folders = []
        with (patch("subprocess.Popen", side_effect=AssertionError("лишний процесс")) as process,
              patch.object(runner.verify_all, "main", wraps=runner.verify_all.main) as verify,
              patch.object(runner, "datetime", wraps=datetime) as clock):
            clock.now.return_value = moment
            for _ in range(2):
                with redirect_stdout(io.StringIO()) as out:
                    runner.run(*runner.parse_args(["1955-02-01", "00:01", "Ж", "Сеул", *self.scratch]))
                folders.append(Path(out.getvalue().strip()))
            process.assert_not_called()
            self.assertEqual(verify.call_count, 2)
            self.assertEqual(clock.now.call_count, 2)
        self.assertNotEqual(*folders)
        for folder in folders:
            local = moment.astimezone().date().isoformat()
            b = load(folder, "bazi")
            self.assertEqual(b["current_year"]["year_boundary"]["as_of"], local)
            self.assertEqual(load(folder, "tibetan")["obstacle_year"]["year_boundary"]["as_of"], local)
            self.assertEqual(load(folder, "retro_signals")["input"]["as_of"], local)
            self.assertEqual(load(folder, "jyotish")["dasha_as_of_utc"], moment.isoformat())
            self.assertEqual(b["input"]["utc_offset"], 8.5)
            self.assertEqual(load(folder, "hd")["input"]["birth_local"], "1955-02-01 00:01 UTC+8.5")

    def test_reject_bad_inputs_without_output(self):
        for args in (
            PERSON, [*PERSON, "--scratch", "."], [*PERSON, *self.scratch, "--offset", "3"],
            [*PERSON, *self.scratch, "--offset", "4", "--offset", "4"],
            [*PERSON, *self.scratch, "--second-offset", "3"], [*PERSON, *self.scratch, "--span", "9"],
            [*PERSON, *self.scratch, "--years", "101"], [*PERSON, *self.scratch, "--as-of", "3004-01-01"],
            [*PERSON, *self.scratch, "--dasha-as-of", "2026-02-30T00:00:00Z"],
            [*FOLD, *self.scratch], ["2024-03-10", "02:30", *FOLD[2:], *self.scratch],
            [*PERSON, *self.scratch, "--second", *FOLD], [*PERSON, *self.scratch, "--second", *PERSON, "--span", "50"],
            [*PERSON, *self.scratch, "--second", *PERSON[:3], "Нетакого"],
            [PERSON[0], "24:00", *PERSON[2:], *self.scratch], [*PERSON[:2], "?", PERSON[3], *self.scratch],
        ):
            with self.subTest(args=args):
                result = call("profile_charts.py", args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertIn("ОШИБКА:", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual(list(self.root.iterdir()), [])

    def internal_failure(self):
        with (patch.object(sys, "argv", ["profile_charts.py", *PERSON, *self.scratch]),
              redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err,
              self.assertRaises(SystemExit) as exit_code):
            cli_errors.run(runner.main)
        self.assertEqual(exit_code.exception.code, 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("ОШИБКА:", err.getvalue())
        return err.getvalue()

    def test_gate_stops_before_charts(self):
        with patch.object(runner.verify_all, "main", return_value=1), patch.object(runner, "_charts") as charts:
            self.assertIn("verify_all", self.internal_failure())
            charts.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_failure_does_not_leave_partial_files_or_touch_previous_run(self):
        folder = self.calculate(*PERSON)
        original = {p.name: p.read_bytes() for p in folder.iterdir()}
        with patch.object(runner.time_window, "build_window", side_effect=ValueError("сбой окна")):
            self.assertIn("сбой окна", self.internal_failure())
        with patch.object(runner, "emit", side_effect=[None, OSError("сбой записи")]):
            self.assertIn("сбой записи", self.internal_failure())
        self.assertEqual(list(self.root.iterdir()), [folder])
        self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, original)

    def test_triad_labels_follow_original_cli_order(self):
        for group, label in enumerate(("申子辰", "卯亥未", "寅戌午", "酉巳丑")):
            for branch in bazi.TRIADS[group]:
                others = [(i, "Натал") for i in bazi.TRIADS[group] if i != branch]
                text = bazi.find_branch_interactions(branch, "大运", others)
                self.assertTrue(text[-1].startswith(f"三合 {label} → "), text)


if __name__ == "__main__":
    unittest.main()
