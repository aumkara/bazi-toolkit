# SPDX-License-Identifier: AGPL-3.0-or-later
"""MCP: один процесс на подключение, равенство с CLI, изоляция запросов и отказы."""
import json
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from threading import Event
from unittest.mock import patch

import mcp_server as server
from check_cli_errors import BAD, GOOD, call
from json_contract import check_header
from json_worker import JsonWorker
from mcp_worker import _COMMANDS

try:
    from mcp import Client, StdioServerParameters
    import anyio
except ImportError:
    Client = None


class WorkerTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.worker = stack.enter_context(JsonWorker([server.PY, "-B", "mcp_worker.py"], server.DIR))
        self.addCleanup(server._worker.reset, server._worker.set(self.worker))

    def test_same_json_as_cli(self):
        tested = set()
        for label, script, args, key in GOOD:
            if script not in _COMMANDS:
                continue
            with self.subTest(label=label):
                if script in ("bazi.py", "tibetan.py", "jyotish.py"):
                    day = "1993-09-02T07:00:00.123456+03:00" if script == "jyotish.py" else "2026-02-10"
                    args = [*args, "--as-of", day]
                expected = call(script, [*args, "--json"])
                self.assertEqual(expected.returncode, 0, expected.stderr)
                data = json.loads(expected.stdout)
                self.assertIn(key, data)
                self.assertEqual(server._run(script, args), data)
                tested.add(script)
        self.assertEqual(tested, set(_COMMANDS))
        self.assertEqual(len(tested), 9)

    def test_each_bad_input_has_its_own_error(self):
        for label, script, args in BAD:
            if script in _COMMANDS:
                with self.subTest(label=label):
                    reply = self.worker.request([script, args], 10, server._decode)
                    self.assertEqual(reply.returncode, 2, reply.stderr)
                    data = json.loads(reply.stdout)
                    check_header(data, "cli_error", allow_legacy=False)
                    self.assertEqual(data["error"]["kind"], "input")
                    self.assertTrue(data["error"]["message"])
        self.assertEqual(server.meihua_cast([17, 29])["ben_gua"]["number"], 44)

    def test_switches_reset_on_success_and_error(self):
        args = ["1990-05-15", "23:30", "М", "UTC+4", "--as-of", "2026-02-10"]
        base = server._run("bazi.py", args)
        changed = [*args, "--tianyi", "huma", "--yangren-yin", "none", "--shensha-base", "year",
                   "--late-zi-hour-stem", "same_day"]
        self.assertNotEqual(base["conventions"], server._run("bazi.py", changed)["conventions"])
        self.assertEqual(server._run("bazi.py", args), base)
        self.assertEqual(server._run("bazi.py", [*changed, "--bad"])["kind"], "input")
        self.assertEqual(server._run("bazi.py", args), base)
        q = ["2026-04-08", "14:30", "UTC+5.5"]
        other = [*q, "--method", "zhirun"]
        default = server._run("qimen.py", q)
        zhirun = server._run("qimen.py", other)
        self.assertNotEqual(zhirun, server._run("qimen.py", [*other, "--zhirun-threshold", "7"]))
        self.assertEqual(server._run("qimen.py", q), default)
        self.assertEqual(server._run("qimen.py", other), zhirun)

    def test_worker_must_return_current_schema(self):
        for code, data in ((0, {}), (0, {"schema": "hd", "schema_version": 1}),
                           (2, {"schema": "cli_error", "schema_version": 2})):
            reply = server._decode([code, json.dumps(data), ""])
            with self.subTest(code=code, data=data), patch.object(self.worker, "request", return_value=reply):
                result = server.meihua_cast([17, 29])
                self.assertEqual(result["kind"], "internal")
                self.assertIn("schema", result["error"])

    def test_restart_after_timeout_or_broken_reply(self):
        for code in ("sys.stdin.read()", "print('null')", "sys.stdout.buffer.write(b'\\xff\\n')", "sys.exit(1)"):
            child = subprocess.Popen([sys.executable, "-c", f"import sys; sys.stdin.readline(); {code}"],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="ascii")
            with (self.subTest(code=code), patch.object(subprocess, "Popen", return_value=child) as start,
                  patch.object(server, "TIMEOUT", 0.1 if "read()" in code else 10)):
                error = server.meihua_cast([17, 29])
                self.assertEqual(error["kind"], "internal")
                self.assertIn("не ответил" if "read()" in code else "сбой процесса", error["error"])
                start.assert_called_once()
                self.assertIsNotNone(child.returncode)
                self.assertTrue(child.stdout.closed and child.stdin.closed)
        self.assertEqual(server.meihua_cast([17, 29])["ben_gua"]["number"], 44)

    def test_duplicate_response_cannot_reach_another_request(self):
        code = """
import json, sys
number, _ = json.loads(sys.stdin.readline())
out = json.dumps({"schema": "meihua", "schema_version": 1, "marker": "первая"})
for _ in range(2):
    print(json.dumps([number, [0, out, ""]]), flush=True)
sys.stdin.read()
"""
        child = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 encoding="ascii")
        with patch.object(subprocess, "Popen", return_value=child):
            self.assertEqual(server.meihua_cast([17, 29])["marker"], "первая")
            second = server.meihua_cast([10, 22])
            self.assertEqual(second["kind"], "internal")
            self.assertIn("не соответствует запросу", second["error"])
            self.assertIsNotNone(child.returncode)
        self.assertIn("ben_gua", server.meihua_cast([10, 22]))

    def test_timeout_in_queue_does_not_stop_active_request(self):
        entered, release = Event(), Event()
        request = ["meihua.py", ["--numbers", "17", "29"]]

        def decode(reply):
            entered.set()
            release.wait(10)
            return server._decode(reply)

        with patch.object(subprocess, "Popen", wraps=subprocess.Popen) as start, ThreadPoolExecutor(1) as pool:
            active = pool.submit(self.worker.request, request, 10, decode)
            try:
                self.assertTrue(entered.wait(10))
                with self.assertRaises(TimeoutError):
                    self.worker.request(request, 0.01, server._decode)
            finally:
                release.set()
            self.assertEqual(json.loads(active.result().stdout), server.meihua_cast([17, 29]))
            start.assert_called_once()


@unittest.skipIf(Client is None, "нет SDK MCP")
class ProtocolTests(unittest.TestCase):
    def test_two_connections_and_parallel_calls(self):
        app = server.build_server()
        children = []
        start = subprocess.Popen

        def launch(command, **kwargs):
            child = start(command, **kwargs)
            children.append(child)
            return child

        async def check(client, minute):
            clock = f"14:{minute:02}"
            r = await client.call_tool("qimen_board", {"datetime_local": "2026-04-08 " + clock,
                                                       "utc_offset": 5.5, "method": "zhirun" if minute % 2 else "chaibu"})
            self.assertFalse(r.is_error, r.content[0].text[:100])
            self.assertEqual(r.structured_content["input"]["time"], clock)
            self.assertEqual(r.structured_content["meta"]["chaojie"] is not None, bool(minute % 2))

        async def run():
            async with Client(app) as first:
                async with Client(app) as second:
                    await first.call_tool("historical_utc_offset", {"city": "Москва", "date": "1990-05-15"})
                    self.assertFalse(children)
                    await check(first, 0)
                    await check(second, 1)
                    async with anyio.create_task_group() as group:
                        for i in range(24):
                            group.start_soon(check, first if i < 12 else second, i)
                    self.assertEqual(len(children), 2)
                    self.assertIsNone(server._worker.get())
                self.assertEqual([p.poll() for p in children], [None, 0])
                await check(first, 24)
            self.assertEqual([p.returncode for p in children], [0, 0])
            self.assertTrue(all(p.stdin.closed and p.stdout.closed for p in children))

        with patch.object(subprocess, "Popen", side_effect=launch):
            anyio.run(run)

    def test_stdio_uses_one_worker(self):
        # Отдельный транспорт: SDK может запускать обработчики вне контекста lifespan.
        # Сохраняем только имена запущенных скриптов, без аргументов калькуляторов.
        code = """
import sys, pathlib, mcp_server
def record(event, args):
    if event == 'subprocess.Popen':
        for arg in args[1]:
            if str(arg).endswith('.py'):
                with open(sys.argv[1], 'a') as log:
                    print(pathlib.Path(arg).name, file=log)
sys.addaudithook(record)
sys.exit(mcp_server.main())
"""

        async def run(path):
            params = StdioServerParameters(command=sys.executable, args=["-B", "-c", code, str(path)], cwd=server.DIR)
            async with Client(params) as client:
                await client.list_tools()
                self.assertFalse(path.exists())
                for month in (1, 13, 12):
                    r = await client.call_tool("meihua_cast", {"numbers": [17, 29], "month": month})
                    self.assertEqual(r.is_error, month == 13)
                r = await client.call_tool("bazi_chart", {"date": "1990-05-15", "gender": "М", "city": "Москва"})
                self.assertEqual(r.structured_content["schema"], "bazi")
                self.assertEqual(path.read_text().splitlines(), ["mcp_worker.py"])

        with tempfile.TemporaryDirectory() as tmp:
            anyio.run(run, Path(tmp) / "scripts")


if __name__ == "__main__":
    if Client is None:
        from check_status import report_skip
        report_skip("пакет mcp недоступен — пропущены проверки подключений и stdio", partial=True)
    unittest.main()
