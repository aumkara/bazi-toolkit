#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Печать локальных отчётов: один headless Chrome на запуск, отдельный контекст на каждый Markdown."""
import base64
import json
import os
import re
import select
import signal
import subprocess
import sys
import tempfile
from contextlib import AbstractContextManager, suppress
from pathlib import Path
from time import monotonic

import md2html

DEFAULT_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
TIMEOUT = 60


class Chrome(AbstractContextManager):
    """Последовательные команды Chrome DevTools Protocol через две локальные трубы, без TCP."""

    def __init__(self, executable):
        self.executable = executable
        self.process = None
        self.number = 0

    def _start(self):
        self.profile = tempfile.TemporaryDirectory(prefix="md2pdf.")
        self.buffer = bytearray()
        # Chrome читает fd 3, отвечает на fd 4. Переносим туда stdin/stdout только
        # в дочернем процессе. Пути передаются позиционными аргументами, вне кода sh.
        try:
            self.process = subprocess.Popen([
                "/bin/sh", "-c", 'exec "$@" 3<&0 4>&1 </dev/null >/dev/null', "md2pdf",
                self.executable, "--headless", "--disable-gpu", "--no-first-run",
                "--disable-background-networking", "--disable-component-update",
                "--remote-debugging-pipe", f"--user-data-dir={self.profile.name}", "about:blank",
            ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
        except BaseException:
            self.profile.cleanup()
            raise
        os.set_blocking(self.process.stdin.fileno(), False)

    def _remaining(self):
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError(f"Chrome не ответил за {TIMEOUT} с")
        return remaining

    def _read_message(self):
        # Один ответ с PDF может занять много чтений. Ищем разделитель только
        # в новой порции, остаток (например, уведомление) оставляем на следующий вызов.
        reader = self.process.stdout.fileno()
        start = 0
        while (end := self.buffer.find(b"\0", start)) < 0:
            if not select.select([reader], [], [], self._remaining())[0]:
                raise TimeoutError("Chrome не ответил вовремя")
            chunk = os.read(reader, 65536)
            if not chunk:
                raise RuntimeError("Chrome закрыл канал до завершения печати")
            start = len(self.buffer)
            self.buffer.extend(chunk)
        reply = json.loads(self.buffer[:end])
        del self.buffer[:end + 1]
        if not isinstance(reply, dict):
            raise RuntimeError("неверный формат ответа Chrome")
        return reply

    def _call(self, method, session=None, **params):
        self.number += 1
        request = {"id": self.number, "method": method, "params": params}
        if session is not None:
            request["sessionId"] = session
        # Протокол pipe разделяет сообщения нулевым байтом, а не переводом строки.
        data = memoryview(json.dumps(request, ensure_ascii=False).encode() + b"\0")
        writer = self.process.stdin.fileno()
        while data:
            if not select.select([], [writer], [], self._remaining())[1]:
                raise TimeoutError("Chrome не принял команду вовремя")
            data = data[os.write(writer, data):]
        while True:
            reply = self._read_message()
            if "id" not in reply and "method" in reply:  # уведомление браузера
                continue
            if (type(reply.get("id")) is not int or reply["id"] != self.number
                    or reply.get("sessionId") != session):
                raise RuntimeError("ответ Chrome не соответствует команде")
            if "error" in reply:
                raise RuntimeError(f"{method}: {reply['error']['message']}")
            return reply["result"]

    def print_pdf(self, html):
        self.deadline = monotonic() + TIMEOUT
        try:
            if self.process is not None and self.process.poll() is not None:
                self._stop(abort=True)
            if self.process is None:
                self._start()
            ctx = self._call("Target.createBrowserContext", disposeOnDetach=True)["browserContextId"]
            target = self._call("Target.createTarget", url="about:blank", browserContextId=ctx)["targetId"]
            session = self._call("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
            frame = self._call("Page.getFrameTree", session)["frameTree"]["frame"]["id"]
            # В отчётах все CSS и SVG встроены. Не подгружаем файлы и внешние ресурсы.
            self._call("Network.enable", session)
            self._call("Network.setBlockedURLs", session, urls=["http://*", "https://*", "file://*"])
            self._call("Emulation.setScriptExecutionDisabled", session, value=True)
            self._call("Page.setDocumentContent", session, frameId=frame, html=html)
            ready = self._call("Runtime.evaluate", session, awaitPromise=True, returnByValue=True,
                               expression="document.fonts.ready.then(() => document.readyState)")
            if ready["result"].get("value") != "complete":
                raise RuntimeError("Chrome не завершил загрузку документа")
            result = self._call("Page.printToPDF", session, printBackground=True,
                                displayHeaderFooter=False, preferCSSPageSize=True)
            self._call("Target.disposeBrowserContext", browserContextId=ctx)
            return base64.b64decode(result["data"], validate=True)
        except BaseException:
            # После сбоя не переиспользуем канал или профиль; следующий файл начнёт с чистого запуска.
            self._stop(abort=True)
            raise

    def _stop(self, *, abort):
        proc = self.process
        if proc is None:
            return
        try:
            if not abort and proc.poll() is None:
                self.deadline = monotonic() + 2
                with suppress(OSError, RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired):
                    self._call("Browser.close")
                    proc.wait(timeout=2)
        finally:
            if proc.poll() is None:
                # Только собственная группа процессов, созданная start_new_session.
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            proc.stdin.close()
            proc.stdout.close()
            self.process = None
            self.profile.cleanup()

    def __exit__(self, exc_type, exc, tb):
        self._stop(abort=exc_type is not None)


def save_pdf(path, data):
    """Заменять предыдущую версию только после получения и записи целого PDF."""
    tail = re.search(rb"\bstartxref\s+(\d+)\s+%%EOF\s*\Z", data[-2048:])
    if not data.startswith(b"%PDF-") or not tail:
        raise ValueError("PDF неполный/пустой")
    # startxref должен указывать внутрь документа на таблицу либо объект потока ссылок.
    offset = int(tail[1])
    if not re.match(rb"(?:xref\b|\d+\s+\d+\s+obj\b)", data[offset:offset+64]):
        raise ValueError("PDF повреждён: неверный startxref")
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, prefix=".md2pdf-", delete=False)
    try:
        with tmp:
            tmp.write(data)
        os.replace(tmp.name, path)
    except BaseException:
        Path(tmp.name).unlink(missing_ok=True)
        raise


def sources(args):
    for arg in args:
        path = Path(arg)
        if path.is_dir():
            yield from sorted(p for p in path.glob("*.md") if p.is_file())
        elif path.is_file():
            yield path
        else:
            print(f"пропуск (нет такого): {arg}")


def main(args):
    executable = os.environ.get("CHROME") or DEFAULT_CHROME
    if not os.path.isfile(executable) or not os.access(executable, os.X_OK):
        print(f"Нет Google Chrome: {executable} (задай переменную CHROME=путь)")
        return 1
    paths = list(sources(args))
    if not paths:
        print("Использование: md2pdf.sh файл.md ... | папка")
        return 1
    ok = 0
    with Chrome(os.path.abspath(executable)) as chrome:
        for md in paths:
            title = md.name.removesuffix(".md")
            pdf = md.with_name(title + ".pdf")
            try:
                html = md2html.document(md.read_text(encoding="utf-8"), title)
                save_pdf(pdf, chrome.print_pdf(html))
            except Exception as exc:
                print(f"✗ {md.name} ({exc})", flush=True)
                continue
            print(f"✓ {pdf.name}", flush=True)
            ok += 1
    print(f"PDF: ok={ok} fail={len(paths) - ok}")
    return int(ok != len(paths))


def _interrupt(signum, frame):
    # Дать контексту Chrome закрыть дочерние процессы и удалить временный профиль.
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _interrupt)
    signal.signal(signal.SIGHUP, _interrupt)
    sys.exit(main(sys.argv[1:]))
