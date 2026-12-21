# SPDX-License-Identifier: AGPL-3.0-or-later
"""Проверка сводки целого check_all.sh во временной папке, без доступа к сети."""
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from threading import Barrier, Event, Lock
from unittest.mock import patch

import check_cli_errors as cli
from check_runner import Result, Runner, Step, auto_jobs


ROOT = Path(__file__).resolve().parent
NETWORK = ("verify_vs_ciallo", "verify_vs_mingpan", "verify_vs_numerologist")

# Только во временном проекте. Для отсутствующего скрипта воспроизводим вывод
# shell-заглушки. Все файлы сценариев, проверки Bash и SKIP обрабатывает Runner.
FIXTURE_RUNNER = r"""
import os
import sys
from check_runner import Result, Runner

class FixtureRunner(Runner):
    def execute(self, step, capture):
        cmd = step.command
        if (len(cmd) >= 2 and cmd[0] == ".venv/bin/python"
                and cmd[1].endswith(".py") and not os.path.isfile(cmd[1])):
            return Result(0, "", 0, out=("вызов: " + " ".join(cmd[1:]) + "\n").encode())
        return super().execute(step, capture)

sys.exit(FixtureRunner.main(sys.argv[1:]))
"""


class CheckAllTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for name in ("check_all.sh", "check_runner.py", "check_status.py", "pyproject.toml", "CHANGELOG.md",
                     "requirements.txt", "requirements-dev.txt"):
            shutil.copyfile(ROOT / name, self.root / name)
        skill = self.root / "skills/demo/SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("${BAZI_DIR:-$HOME/.bazi}\n")
        # Запускаем только явно добавленные ниже примеры, без пакетов site и рекурсии.
        (self.root / "fixture_runner.py").write_text(FIXTURE_RUNNER)
        python = self.root / ".venv/bin/python"
        python.parent.mkdir(parents=True)
        python.write_text("""#!/bin/sh
if [ "$1" = check_runner.py ]; then shift; exec "$TEST_PYTHON" -S "$TEST_RUNNER" "$@"; fi
echo "вызов: $*"
if [ -f "$1" ]; then exec "$TEST_PYTHON" -S "$@"; fi
if [ "$1" != -c ] && [ "$TEST_RUNNER" != check_runner.py ]; then
    echo "Лишний процесс для пустой заглушки: $1" >&2
    exit 1
fi
""")
        python.chmod(0o700)

    def battery(self, *args, full=False, **env):
        return subprocess.run(
            ["bash", "check_all.sh", *args], cwd=self.root, capture_output=True, text=True, timeout=30,
            env={"PATH": os.environ["PATH"], "TEST_PYTHON": sys.executable, "PYTHONUTF8": "1",
                 "TEST_RUNNER": "check_runner.py" if full else "fixture_runner.py",
                 "GIT_CEILING_DIRECTORIES": str(self.root.parent), **env})

    def summary(self, result, *, fail=0, skip=0):
        self.assertEqual(result.returncode, int(fail > 0), result.stdout + result.stderr)
        log, separator, details = result.stdout.rpartition("════════\n")
        self.assertTrue(separator, result.stdout)
        total = log.count("──────── ")
        self.assertGreater(total, 0)
        self.assertEqual(details.splitlines()[-1],
                         f"CHECK_ALL: {total - fail - skip} PASS / {fail} FAIL / {skip} SKIP (всего шагов: {total})")
        self.assertEqual(details.count("  SKIP: "), skip)
        self.assertEqual(details.count("  FAIL: "), fail)
        return details

    def test_missing_packages_offline_and_archive(self):
        for name in ("lunar", "iztro", "pyhd", "caltib", "kinqimen", "dashaflow"):
            shutil.copy(ROOT / f"verify_vs_{name}.py", self.root)
        shutil.copy(ROOT / "check_public.py", self.root)
        result = self.battery()
        details = self.summary(result, skip=11)  # семь сверок без пакетов, три сетевых, нет .git
        self.assertIn("SKIP: check_public — это не git-репозиторий", details)
        self.assertIn("SKIP: verify_vs_kinqimen — kinqimen/sxtwl", details)
        self.assertIn("SKIP: verify_vs_kinqimen --method zhirun — kinqimen/sxtwl", details)
        for name in NETWORK:
            self.assertNotIn(f"вызов: {name}.py", result.stdout)
            self.assertIn(f"SKIP: {name} — ", details)
        self.assertEqual(details.count("--network"), 3)

    def test_all_pass_and_unrelated_output(self):
        (self.root / "verify_all.py").write_text(
            "import sys\nprint('оракул пропущен')\nprint('[SKIP] пример', file=sys.stderr)\n")
        # Один сквозной прогон всех команд, включая пустые заглушки, служит эталоном.
        result = self.battery(full=True, BAZI_NETWORK_CHECKS="1")
        fast = self.battery(BAZI_NETWORK_CHECKS="1")
        self.assertEqual((fast.returncode, fast.stdout, fast.stderr),
                         (result.returncode, result.stdout, result.stderr))
        self.summary(result)
        self.assertIn("оракул пропущен", result.stdout)
        self.assertIn("[SKIP] пример", result.stderr)
        for name in NETWORK:
            self.assertIn(f"вызов: {name}.py", result.stdout)

    def test_failure_wins_and_partial_is_not_an_extra_step(self):
        (self.root / "CHANGELOG.md").write_text("## [0.0.0]\n")
        (self.root / "verify_all.py").write_text(
            "from check_status import report_skip\nreport_skip('пропуск')\nraise SystemExit(7)\n")
        (self.root / "meihua.py").write_text(
            "from check_status import report_skip\nreport_skip('нет лунного календаря', partial=True)\n")
        result = self.battery("--timings", BAZI_CHECK_JOBS="2")
        details = self.summary(result, fail=2, skip=3)
        self.assertIn("✗ версия: pyproject.toml «", result.stdout)
        self.assertIn("«0.0.0»", result.stdout)
        self.assertEqual(result.stdout.count("Время шага: "), result.stdout.count("──────── "))
        self.assertEqual(result.stdout.count("Время шага: не запускалась [SKIP]"), 3)
        self.assertRegex(result.stdout, r"Время всей проверки: \d+\.\d{3} с \(лимит: 2\)")
        self.assertIn("FAIL: версия и зависимости — код 1", details)
        self.assertIn("FAIL: verify_all — код 7", details)
        self.assertIn("Частично: meihua --test — нет лунного календаря", details)

    def test_network_opt_in_and_required_oracles(self):
        for name in NETWORK:
            (self.root / f"{name}.py").write_text(
                "from check_status import skip_oracle\nskip_oracle('нет связи')\n")
        optional = self.summary(self.battery("--network"), skip=3)
        self.assertEqual(optional.count("нет связи"), 3)
        required = self.summary(self.battery("--network", GITHUB_ACTIONS="true"), fail=2, skip=1)
        self.assertIn("SKIP: verify_vs_ciallo — нет связи", required)
        for name in NETWORK[1:]:
            self.assertIn(f"FAIL: {name} — код 2", required)

    def test_missing_files_fail_before_the_local_batch(self):
        (self.root / "skills").rename(self.root / "no-skills")
        (self.root / "requirements-dev.txt").rename(self.root / "no-dependencies")
        result = self.battery("--jobs", "2", "--timings", BAZI_CHECK_JOBS="1")
        details = self.summary(result, fail=3, skip=3)
        for name in ("версия и зависимости", "размер скиллов", "пути в скиллах"):
            self.assertIn(f"FAIL: {name} — код 1", details)
        self.assertIn("вызов: verify_vs_dashaflow.py", result.stdout)
        self.assertIn("(лимит: 2)", result.stdout)

    def test_auto_jobs(self):
        for cpus, expected in ((None, 1), (1, 1), (3, 3), (6, 6), (64, 6)):
            with patch.object(os, "process_cpu_count", create=True, return_value=cpus):
                self.assertEqual(auto_jobs(), expected)

    def test_invalid_argument(self):
        result = self.battery("--unknown")
        self.assertEqual(result.returncode, 2)
        self.assertIn("неизвестный аргумент", result.stderr)
        self.assertNotIn("вызов:", result.stdout)
        for value in ([], ["0"], ["9"], ["-2"], ["2.5"], ["--network"]):
            with self.subTest(value=value):
                result = self.battery("--jobs", *value)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
        self.assertEqual(self.battery(BAZI_CHECK_JOBS="oops").returncode, 2)

    def test_serial_and_parallel_output_and_status_channels(self):
        # Второй скрипт попадает в очередь раньше первого. Оба канала больше буфера pipe.
        (self.root / "test_chart_input.py").write_text(
            "import sys\nfrom check_status import report_skip\n"
            "print('A' * 150000)\nprint('1' * 150000, file=sys.stderr)\n"
            "report_skip('часть A', partial=True)\n")
        (self.root / "check_cli_errors.py").write_text(
            "import os, sys\nfrom check_status import report_skip\n"
            "assert os.environ['BAZI_CHECK_JOBS'] == os.environ['EXPECTED_JOBS']\n"
            "print('B' * 150000)\nprint('2' * 150000, file=sys.stderr)\n"
            "report_skip('весь B')\n")
        (self.root / "test_mcp_worker.py").write_text(
            "from check_status import report_skip\nreport_skip('ложный пропуск')\nraise SystemExit(13)\n")
        serial = self.battery("--jobs", "1", BAZI_CHECK_JOBS="4", EXPECTED_JOBS="1")
        parallel = self.battery("--jobs", "4", BAZI_CHECK_JOBS="1", EXPECTED_JOBS="4")
        self.assertEqual(serial.stdout, parallel.stdout)
        self.assertEqual(serial.stderr, parallel.stderr)
        self.assertEqual(parallel.stderr, "1" * 150000 + "\n" + "2" * 150000 + "\n")
        self.assertLess(parallel.stdout.index("A" * 150000), parallel.stdout.index("B" * 150000))
        details = self.summary(parallel, fail=1, skip=4)
        self.assertIn("Частично: Дата, местная минута и смещение UTC в калькуляторах — часть A", details)
        self.assertIn("SKIP: check_cli_errors — весь B", details)
        self.assertIn("FAIL: Процесс MCP — код 13", details)
        self.assertNotIn("ложный пропуск", details)

    def test_bounded_parallelism_and_serial_barriers(self):
        # Встреча пар детерминирована; скорость машины и длительность тестов не сравниваем.
        rendezvous, lock = Barrier(2, timeout=5), Lock()
        active, peak, finished = 0, 0, []

        def execute(step, capture):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(active, peak)
                if step.mode == "serial":
                    self.assertFalse(capture)
                    self.assertEqual(active, 1)
                    self.assertEqual(len(finished), 0 if step.title == "начало" else 5)
                else:
                    self.assertTrue(capture)
                    self.assertEqual(finished[0], "начало")
            if step.mode != "serial":
                rendezvous.wait()
            with lock:
                finished.append(step.title)
                active -= 1
            return Result(0, "", 0)

        runner = Runner(2, False)
        runner.execute = execute
        plan = [Step("serial", "начало", []), *(Step("local", str(i), []) for i in range(4)),
                Step("serial", "конец", [])]
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(runner.run(plan), 0)
        self.assertEqual(peak, 2)
        self.assertEqual(finished[-1], "конец")
        self.assertIn("6 PASS / 0 FAIL / 0 SKIP", out.getvalue())


class CLIErrorChecks(unittest.TestCase):
    def test_worker_limit_inside_and_outside_battery(self):
        for cpus, jobs, direct, nested in (
            (1, "auto", 1, 1), (4, "auto", 4, 1), (12, "auto", 6, 2),
            (8, "1", 1, 1), (8, "4", 4, 2), (8, "8", 8, 1),
        ):
            with (self.subTest(cpus=cpus, jobs=jobs),
                  patch("check_runner.available_cpus", return_value=cpus),
                  patch.dict(os.environ, BAZI_CHECK_JOBS=jobs, BAZI_CHECK_STEP="")):
                self.assertEqual(cli._workers(), direct)
                os.environ["BAZI_CHECK_STEP"] = "check_cli_errors.py"
                self.assertEqual(cli._workers(), nested)

    def test_invalid_limit_fails_before_first_command(self):
        with (patch.dict(os.environ, BAZI_CHECK_JOBS="0"), patch.object(cli, "call") as call,
              patch("sys.stderr", new_callable=io.StringIO) as err):
            self.assertEqual(cli.main(), 2)
            self.assertIn("BAZI_CHECK_JOBS", err.getvalue())
            call.assert_not_called()

    def test_out_of_order_results_and_failures(self):
        # Первый ответ ждёт второго. После сбоев следующий результат должен попасть в отчёт.
        text_ready = Event()

        def run(script, args):
            if script == "bad.py":
                if "--json" in args:
                    self.assertTrue(text_ready.wait(5))
                    body = ('{"schema":"cli_error","schema_version":1,'
                            '"error":{"kind":"input","message":"ошибка"}}')
                else:
                    body = ""
                    text_ready.set()
                return subprocess.CompletedProcess(args, 2, body, "ошибка")
            if script == "timeout.py":
                raise subprocess.TimeoutExpired(script, 120)
            if script == "missing.py":
                raise FileNotFoundError(script)
            body = '{"key":1}' if script == "ok.py" else '["key"]'
            return subprocess.CompletedProcess(args, 0, body, "")

        good = [(name, name + ".py", [], "key") for name in ("timeout", "missing", "wrong", "ok")]
        with (patch.object(cli, "BAD", [("bad", "bad.py", [])]), patch.object(cli, "GOOD", good),
              patch.object(cli, "call", run)):
            results = list(cli._results(2))
            self.assertEqual(results, list(cli._results(1)))
        self.assertEqual([(ok, title) for ok, title, _ in results], [
            (True, "отказ: bad"), (True, "отказ без --json: bad"), (False, "результат: timeout"),
            (False, "результат: missing"), (False, "результат: wrong"), (True, "результат: ok"),
        ])


if __name__ == "__main__":
    unittest.main()
