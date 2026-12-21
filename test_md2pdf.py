# SPDX-License-Identifier: AGPL-3.0-or-later
"""Печать отчётов: настоящий CLI и канал Chrome, локальный имитатор браузера без сети."""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import md2html
import md2pdf

ROOT = Path(__file__).resolve().parent


def sample(payload):
    """Заглушка с метками начала, таблицы и конца. Вёрстку проверяем отдельно с Chrome."""
    data = b"%PDF-1.4\n" + payload + b"\n"
    return data + b"xref\n0 1\n0000000000 65535 f \ntrailer\n<</Size 1>>\nstartxref\n%d\n%%%%EOF\n" % len(data)


def fake_chrome():
    assert "--remote-debugging-pipe" in sys.argv
    assert not any(a.startswith("--remote-debugging-port") for a in sys.argv)
    profile = next(a.split("=", 1)[1] for a in sys.argv if a.startswith("--user-data-dir="))
    assert Path(profile).is_dir()
    ctx = None
    buf = bytearray()
    with (os.fdopen(3, "rb") as src, os.fdopen(4, "wb") as dst,
          open(os.environ["PDF_LOG"], "a", encoding="utf-8") as log):
        print(profile, file=log, flush=True)
        while True:
            while 0 not in buf:
                packet = src.read1(65536)
                if not packet:
                    return
                buf.extend(packet)
            raw, _, buf[:] = buf.partition(b"\0")
            req = json.loads(raw)
            method, params = req["method"], req["params"]
            result = {}
            reply = {"id": req["id"], "result": result}
            if "sessionId" in req:
                assert req["sessionId"] == ctx
                reply["sessionId"] = ctx
            if method == "Target.createBrowserContext":
                assert ctx is None and params["disposeOnDetach"]
                ctx = f"doc-{req['id']}"
                result["browserContextId"] = ctx
                html = None
                blocked = scripts_off = ready = False
            elif method == "Target.createTarget":
                assert params == {"browserContextId": ctx, "url": "about:blank"}
                result["targetId"] = ctx
            elif method == "Target.attachToTarget":
                assert params["targetId"] == ctx
                result["sessionId"] = ctx
            elif method == "Page.getFrameTree":
                result["frameTree"] = {"frame": {"id": ctx}}
            elif method == "Network.setBlockedURLs":
                blocked = set(params["urls"]) >= {"http://*", "https://*", "file://*"}
            elif method == "Emulation.setScriptExecutionDisabled":
                scripts_off = params["value"]
            elif method == "Page.setDocumentContent":
                assert blocked and scripts_off and html is None and params["frameId"] == ctx
                html = params["html"]
            elif method == "Runtime.evaluate":
                assert params["awaitPromise"] and "document.fonts.ready" in params["expression"]
                ready = "<title>loading</title>" not in html
                result["result"] = {"value": "complete" if ready else "loading"}
            elif method == "Page.printToPDF":
                assert ready and params["printBackground"] and not params["displayHeaderFooter"]
                if "<title>crash</title>" in html:
                    return
                if "<title>hang</title>" in html:
                    src.read()  # ждём закрытия канала
                    return
                if "<title>wrong</title>" in html:
                    reply["sessionId"] = "другой документ"
                if "<title>duplicate</title>" in html:
                    reply["id"] -= 1
                data = sample(html.encode())
                if "<title>short</title>" in html:
                    data = data[:-10]
                result["data"] = base64.b64encode(data).decode("ascii")
            elif method == "Target.disposeBrowserContext":
                assert params["browserContextId"] == ctx
                ctx = None
            # Уведомления и ответы могут прийти в одном чтении либо в нескольких.
            dst.write(b'{"method":"Target.event"}\0' + json.dumps(reply).encode() + b"\0")
            dst.flush()
            if method == "Browser.close":
                assert ctx is None
                return


class PDFTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.docs = self.root / "Отчёты и таблицы"
        self.docs.mkdir()
        self.log = self.root / "starts"
        self.browser = self.root / "тест Chrome"
        self.browser.write_text('#!/bin/sh\nexec "$PDF_PY" -B "$PDF_TEST" --chrome "$@"\n')
        self.browser.chmod(0o700)
        self.env = dict(CHROME=str(self.browser), TMPDIR=str(self.root), PDF_LOG=str(self.log),
                        PDF_PY=sys.executable, PDF_TEST=str(ROOT / "test_md2pdf.py"))

    def cli(self, *args, status=0):
        r = subprocess.run(["bash", ROOT / "md2pdf.sh", *args], cwd=self.root, text=True,
                           env={**os.environ, **self.env}, capture_output=True, timeout=15)
        self.assertEqual(r.returncode, status, r.stdout + r.stderr)
        self.assertEqual(r.stderr, "")
        self.assertFalse(list(self.root.rglob(".md2pdf-*")))
        self.assertFalse(list(self.root.glob("md2pdf.*")))
        return r.stdout

    def test_folder_one_start_independent_documents_and_large_reply(self):
        text = "# 八字 ✅\n\n`а < б` и **текст**\n\n```svg\n<svg/>\n```\n"
        (self.docs / "2.md").write_text(text * 2500, encoding="utf-8")
        (self.docs / "1 & 甲.md").write_text(text, encoding="utf-8")
        (self.docs / "3.txt").write_text("пропустить")
        (self.docs / "подпапка").mkdir()
        (self.docs / "подпапка/4.md").write_text("пропустить")
        self.assertEqual(self.cli(self.docs), "✓ 1 & 甲.pdf\n✓ 2.pdf\nPDF: ok=2 fail=0\n")
        self.assertEqual(len(self.log.read_text().splitlines()), 1)
        self.assertEqual(len(list(self.docs.rglob("*.pdf"))), 2)
        for title, body in (("1 & 甲", text), ("2", text * 2500)):
            path = self.docs / (title + ".md")
            html = subprocess.check_output([sys.executable, "-B", ROOT / "md2html.py", path, title])
            self.assertIn("<h1>八字 ✓</h1>".encode(), html)
            self.assertIn(b'<figure class="ig"><svg/></figure>', html)
            if "&" in title:
                self.assertIn("<title>1 &amp; 甲</title>".encode(), html)
            self.assertEqual(path.read_text(encoding="utf-8"), body)
            pdf = path.with_suffix(".pdf")
            self.assertEqual(pdf.read_bytes(), sample(html))
            self.assertEqual(pdf.stat().st_mode & 0o077, 0)

    def test_bad_text_and_short_pdf_keep_existing_files(self):
        for name in ("bad", "short", "ok"):
            (self.docs / (name + ".md")).write_bytes(b"\xff" if name == "bad" else b"text")
            (self.docs / (name + ".pdf")).write_bytes(b"old")
        log = self.cli("missing.md", self.docs / "bad.md", self.docs / "short.md", self.docs / "ok.md", status=1)
        self.assertIn("пропуск (нет такого): missing.md", log)
        self.assertIn("PDF: ok=1 fail=2", log)
        for name in ("bad", "short"):
            self.assertEqual((self.docs / (name + ".pdf")).read_bytes(), b"old")
        self.assertEqual((self.docs / "ok.pdf").read_bytes(), sample(md2html.document("text", "ok").encode()))

    def test_broken_channel_restarts_for_next_file(self):
        files = [self.docs / (s + ".md") for s in ("duplicate", "wrong", "crash", "good")]
        for path in files:
            path.write_text("# Пример", encoding="utf-8")
        log = self.cli(*files, status=1)
        self.assertIn("PDF: ok=1 fail=3", log)
        self.assertEqual(log.count("не соответствует команде"), 2)
        self.assertEqual(list(self.docs.glob("*.pdf")), [self.docs / "good.pdf"])
        self.assertEqual(len(set(self.log.read_text().splitlines())), 4)

    def test_timeout_and_recovery(self):
        with patch.dict(os.environ, self.env), md2pdf.Chrome(str(self.browser)) as chrome:
            self.assertEqual(chrome.print_pdf("текст"), sample("текст".encode()))
            with patch.object(md2pdf, "TIMEOUT", 0.4), self.assertRaises(TimeoutError):
                chrome.print_pdf("<title>hang</title>")
            self.assertIsNone(chrome.process)
            self.assertFalse(Path(chrome.profile.name).exists())
            self.assertEqual(chrome.print_pdf("текст"), sample("текст".encode()))
        self.assertFalse(Path(chrome.profile.name).exists())

    def test_incomplete_page_does_not_replace_previous_pdf(self):
        md = self.docs / "loading.md"
        md.write_text("test")
        pdf = md.with_suffix(".pdf")
        pdf.write_bytes(b"old")
        result = self.cli(md, status=1)
        self.assertIn("не завершил загрузку", result)
        self.assertIn("PDF: ok=0 fail=1", result)
        self.assertEqual(pdf.read_bytes(), b"old")

    def test_invalid_metadata_and_failed_replace_keep_previous_pdf(self):
        target = self.docs / "ок.pdf"
        target.write_bytes(b"old")
        data = sample(b"new")
        for bad in (b"", data[1:], data[:-5], data + b"oops", data.replace(b"startxref\n", b"startxref\n999")):
            with self.assertRaises(ValueError):
                md2pdf.save_pdf(target, bad)
            self.assertEqual(target.read_bytes(), b"old")
        with patch.object(os, "replace", side_effect=PermissionError), self.assertRaises(PermissionError):
            md2pdf.save_pdf(target, data)
        self.assertEqual(list(self.docs.iterdir()), [target])
        self.assertEqual(target.read_bytes(), b"old")

    def test_empty_folder_and_unavailable_chrome(self):
        self.assertIn("Использование:", self.cli(self.docs, status=1))
        md = self.docs / "one.md"
        md.write_text("test")
        self.env["CHROME"] = str(self.root / "нет")
        self.assertIn("Нет Google Chrome:", self.cli(md, status=1))
        self.assertFalse(self.log.exists())
        self.assertFalse(md.with_suffix(".pdf").exists())


if __name__ == "__main__":
    if sys.argv[1:2] == ["--chrome"]:
        fake_chrome()
    else:
        unittest.main()
