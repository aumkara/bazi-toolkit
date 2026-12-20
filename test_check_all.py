# SPDX-License-Identifier: AGPL-3.0-or-later
"""Проверка сводки целого check_all.sh во временной папке, без доступа к сети."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent
NETWORK = ("verify_vs_ciallo", "verify_vs_mingpan", "verify_vs_numerologist")


class CheckAllTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for name in ("check_all.sh", "check_status.py", "pyproject.toml", "CHANGELOG.md",
                     "requirements.txt", "requirements-dev.txt"):
            shutil.copyfile(ROOT / name, self.root / name)
        skill = self.root / "skills/demo/SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("${BAZI_DIR:-$HOME/.bazi}\n")
        # Запускаем только явно добавленные ниже примеры, без пакетов site и рекурсии.
        python = self.root / ".venv/bin/python"
        python.parent.mkdir(parents=True)
        python.write_text("""#!/bin/sh
echo "вызов: $*"
if [ -f "$1" ]; then exec "$TEST_PYTHON" -S "$@"; fi
""")
        python.chmod(0o700)

    def battery(self, *args, **env):
        return subprocess.run(
            ["bash", "check_all.sh", *args], cwd=self.root, capture_output=True, text=True, timeout=30,
            env={"PATH": os.environ["PATH"], "TEST_PYTHON": sys.executable, "PYTHONUTF8": "1",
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
        result = self.battery(BAZI_NETWORK_CHECKS="1")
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
        details = self.summary(self.battery(), fail=2, skip=3)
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

    def test_invalid_argument(self):
        result = self.battery("--unknown")
        self.assertEqual(result.returncode, 2)
        self.assertIn("неизвестный аргумент", result.stderr)
        self.assertNotIn("вызов:", result.stdout)


if __name__ == "__main__":
    unittest.main()
