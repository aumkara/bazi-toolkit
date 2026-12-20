# SPDX-License-Identifier: AGPL-3.0-or-later
"""Регрессии внешних сверок. Без сети, npm и запуска скачанного кода."""
import contextlib
import hashlib
import io
import subprocess
import sys
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

import verify_vs_mingpan as mingpan
import verify_vs_numerologist as numerologist
from check_status import report_skip


class MingpanTests(unittest.TestCase):
    BOARD = """**陰遁6局** | 時盤 | 轉盤式 | 下元 | 拆補法
| 坎1 | 癸 | 壬 | 景門 | 天芮 | 玄武 |
| 坤2 | 壬 | 辛 | 生門 | 天沖 | 值符 |
| 震3 | 辛 | 戊 | 驚門 | 天心 | 六合 |
| 巽4 | 庚 | 癸 | 開門 | 天蓬 | 太陰 |
| 乾6 | 戊 | 丁 | 杜門 | 天英 | 九地 |
| 兌7 | 乙 | 庚 | 傷門 | 天輔 | 九天 |
| 艮8 | 丙 | 乙 | 死門 | 天柱 | 白虎 |
| 離9 | 丁 | 丙 | 休門 | 天任 | 騰蛇 |"""

    def test_both_scripts(self):
        old = self.BOARD.translate(str.maketrans("陰時盤轉補門沖驚開兌傷輔離騰", "阴时盘转补门冲惊开兑伤辅离腾"))
        ju, rows = mingpan.checked_qimen(self.BOARD)
        self.assertEqual((ju, rows), mingpan.checked_qimen(old))
        self.assertEqual(ju, ("阴", 6, "下元"))
        self.assertEqual(rows["离"]["spirit"], "腾蛇")
        self.assertEqual(rows["坤"]["star"], "天冲")
        self.assertEqual(rows["兑"]["gate"], "伤门")
        self.assertEqual(mingpan.checked_qimen(old.replace("阴遁", "阳遁"))[0], ("阳", 6, "下元"))

    def test_wrong_board_or_incomplete_table(self):
        for board in (self.BOARD.replace("時盤", "日盤"), self.BOARD.replace("轉盤式", "飛盤式"),
                      self.BOARD.splitlines()[0], self.BOARD.replace("巽4", "兌7"), self.BOARD.replace("巽4", "缺4")):
            with self.subTest(board=board), self.assertRaises(ValueError):
                mingpan.checked_qimen(board)

    def test_mcp_result(self):
        if not find_spec("mcp"):
            reason = "для проверки ответа MCP нужен Python SDK MCP 2.x"
            report_skip(reason, partial=True)
            self.skipTest(reason)
        from mcp.types import CallToolResult

        content = [{"type": "text", "text": line} for line in self.BOARD.splitlines()]
        ok = CallToolResult.model_validate({"content": content, "isError": False})
        self.assertEqual(mingpan.mcp_text("qimen_basic", ok), self.BOARD)
        error = CallToolResult.model_validate({"content": content, "isError": True})
        with self.assertRaisesRegex(RuntimeError, "qimen_basic"):
            mingpan.mcp_text("qimen_basic", error)

    def test_runtime_failure_is_not_an_optional_skip(self):
        # Подменяем только запуск сценария, не требуя установленного MCP.
        with patch.dict(sys.modules, {"mcp": object()}), patch.object(mingpan.shutil, "which", return_value="npx"), \
             patch.object(sys, "argv", ["verify_vs_mingpan.py", "1"]), \
             patch.object(mingpan, "main_async", side_effect=RuntimeError("MCP failure")):
            with self.assertRaisesRegex(RuntimeError, "MCP failure"):
                mingpan.main()


class NumerologistTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cache = self.root / "cache"
        self.scripts = {
            "calendar_core.py": b"VALUE = 42\n",
            "ziwei_cli.py": (b"import json, sys, pathlib, calendar_core\n"
                             b"doc = json.loads(pathlib.Path(sys.argv[2]).read_text())\n"
                             b"chart = {'n': calendar_core.VALUE, 'gender': doc['gender']}\n"
                             b"pathlib.Path(sys.argv[4]).write_text(json.dumps({'chart': chart}))\n"),
        }
        digests = {name: hashlib.sha256(raw).hexdigest() for name, raw in self.scripts.items()}
        for p in (patch.object(numerologist, "CACHE", self.cache),
                  patch.object(numerologist, "SHA256", digests),
                  patch.object(numerologist.urllib.request, "urlopen", side_effect=self.download)):
            p.start()
            self.addCleanup(p.stop)

    def download(self, url, timeout):
        self.assertIn(f"/{numerologist.REVISION}/", url)
        return io.BytesIO(self.scripts[url.rsplit("/", 1)[1]])

    def test_clean_install_and_cached_pair(self):
        for i in range(2):
            folder = self.root / str(i)
            folder.mkdir()
            with patch.object(subprocess, "run"):  # Только предварительный импорт lunar_python.
                cli = numerologist.ensure(folder)
            self.assertEqual(numerologist.theirs(cli, 1990, 4, 15, 13, True), {"n": 42, "gender": "male"})
        self.assertEqual(numerologist.urllib.request.urlopen.call_count, 2)

    def test_reject_modified_download_and_cache(self):
        name = "calendar_core.py"
        self.scripts[name] = b"unexpected"
        with self.assertRaisesRegex(RuntimeError, "SHA-256"):
            numerologist.source(name)
        self.assertFalse((self.cache / name).exists())
        self.cache.mkdir(exist_ok=True)
        (self.cache / name).write_bytes(b"corrupted")
        with self.assertRaisesRegex(RuntimeError, "SHA-256"):
            numerologist.source(name)

    def test_unavailable_source_required(self):
        numerologist.urllib.request.urlopen.side_effect = OSError("offline")
        for args, code in (([], 0), (["--require"], 2)):
            with patch.object(sys, "argv", ["verify_vs_numerologist.py", *args]), \
                 contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as exc:
                numerologist.source("ziwei_cli.py")
            self.assertEqual(exc.exception.code, code)

    def test_cli_failure_stops_on_first_case(self):
        # Отсутствие результата, ошибка импорта и зависание — дефекты запуска для любой даты.
        for response, text in ((subprocess.CompletedProcess([], 1, "", "missing calendar_core"), "missing calendar_core"),
                               (subprocess.CompletedProcess([], 0, "", ""), "FileNotFoundError"),
                               (subprocess.TimeoutExpired("ziwei_cli.py", 15), "TimeoutExpired")):
            err = io.StringIO()
            with patch.object(sys, "argv", ["verify_vs_numerologist.py", "30"]), \
                 patch.object(numerologist, "ensure", return_value="ziwei_cli.py"), \
                 patch.object(subprocess, "run", side_effect=[response, SystemExit("повтор")]) as run, \
                 contextlib.redirect_stderr(err):
                self.assertEqual(numerologist.main(), 1)
            self.assertIn(text, err.getvalue())
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.kwargs["timeout"], numerologist.CLI_TIMEOUT)


if __name__ == "__main__":
    unittest.main()
