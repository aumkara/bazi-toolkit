# SPDX-License-Identifier: AGPL-3.0-or-later
"""Локальные расчёты для MCP и перепроверки архивов. Строка канала — JSON [номер запроса, данные]."""
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, TimeoutError as ReadTimeout
from contextlib import AbstractContextManager, redirect_stdout, suppress
from threading import Lock
from time import monotonic


def serve(calculate, error_reply):
    """Проверить движки один раз, до первого расчёта. stdout занят ответами."""
    try:
        from verify_all import require_pass
        require_pass()
    except (Exception, SystemExit) as exc:
        failure = error_reply(str(exc))
    else:
        failure = None
    for line in sys.stdin.buffer:
        number, data = json.loads(line)
        try:
            with redirect_stdout(sys.stderr):
                result = failure if failure is not None else calculate(data)
        except Exception as exc:
            result = error_reply(str(exc))
        sys.stdout.buffer.write((json.dumps([number, result]) + "\n").encode("ascii"))
        sys.stdout.buffer.flush()
        # Не держать последний запрос и карту в ожидании следующего вызова.
        del line, data, result


def _exchange(process, number, data):
    process.stdin.write(json.dumps([number, data]) + "\n")
    process.stdin.flush()
    try:
        line = process.stdout.readline()
        if not line:
            raise RuntimeError("процесс расчёта завершился без ответа")
        reply = json.loads(line)
    except ValueError as exc:
        raise RuntimeError("повреждён JSON процесса расчёта") from exc
    # Даже правильно оформленная карта с той же схемой может относиться к другому запросу.
    if not (isinstance(reply, list) and len(reply) == 2 and type(reply[0]) is int and reply[0] == number):
        raise RuntimeError("ответ процесса расчёта не соответствует запросу")
    return reply[1]


class JsonWorker(AbstractContextManager):
    """Один процесс на контекст. Сбойный запрос не повторяем; следующий запустит новый процесс."""

    def __init__(self, command, cwd):
        self.command = command
        self.cwd = cwd
        self._process = None
        self._number = 0
        self._lock = Lock()
        self._closed = False
        # Поток обслуживает только канал: лимит охватывает и запись, и чтение.
        self._channel = ThreadPoolExecutor(max_workers=1)

    def _stop(self, *, abort=False):
        process, self._process = self._process, None
        if process is None:
            return
        if abort:
            process.kill()
        with suppress(BrokenPipeError):
            process.stdin.close()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        finally:
            process.stdout.close()

    def request(self, data, timeout, decode):
        # Общий лимит на очередь и расчёт. Ожидающий не должен прерывать чужой запрос.
        deadline = monotonic() + timeout
        if not self._lock.acquire(timeout=timeout):
            raise TimeoutError
        try:
            if self._closed:
                raise RuntimeError("процесс расчёта закрыт")
            if self._process is not None and self._process.poll() is not None:
                self._stop()
            if self._process is None:
                self._process = subprocess.Popen(self.command, cwd=self.cwd, stdin=subprocess.PIPE,
                                                 stdout=subprocess.PIPE, encoding="ascii")
            self._number += 1
            pending = self._channel.submit(_exchange, self._process, self._number, data)
            try:
                reply = pending.result(timeout=deadline - monotonic())
            except ReadTimeout as exc:
                raise TimeoutError from exc  # на Python 3.10 это разные исключения
            return decode(reply)
        except BaseException:
            # После таймаута или повреждения канала нельзя отдать запоздалый ответ другому запросу.
            self._stop(abort=True)
            raise
        finally:
            self._lock.release()

    def __exit__(self, exc_type, exc, tb):
        with self._lock:
            self._closed = True
            self._stop(abort=exc_type is not None)
            self._channel.shutdown()
