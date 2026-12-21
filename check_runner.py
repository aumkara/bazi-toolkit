# SPDX-License-Identifier: AGPL-3.0-or-later
"""Исполнитель check_all.sh. Список команд и разрешение сетевых проверок остаются в Bash."""
import os
import signal
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from itertools import groupby
from threading import Condition
from time import monotonic


@dataclass
class Step:
    mode: str
    title: str
    command: list[str]


@dataclass
class Result:
    code: int
    note: str
    seconds: float
    out: bytes = b""
    err: bytes = b""


def steps(args):
    """Режим, количество аргументов, заголовок, команда с аргументами."""
    i = 0
    while i < len(args):
        mode, size = args[i:i+2]
        end = i + 2 + int(size)
        if mode not in ("guard", "local", "first", "serial", "skip") or end > len(args) or end <= i + 2:
            raise ValueError("неверный список проверок")
        yield Step(mode, args[i+2], args[i+3:end])
        i = end


def available_cpus():
    if hasattr(os, "process_cpu_count"):  # Python 3.13+
        cpus = os.process_cpu_count()
    elif hasattr(os, "sched_getaffinity"):
        cpus = len(os.sched_getaffinity(0))
    else:
        cpus = os.cpu_count()
    return cpus or 1


def auto_jobs():
    return min(6, available_cpus())


class Runner:
    @classmethod
    def main(cls, argv):
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, interrupt)
        jobs, timings, *plan = argv
        limit = auto_jobs() if jobs == "auto" else int(jobs)
        return cls(limit, timings == "1").run(steps(plan))

    def __init__(self, jobs, timings):
        self.jobs = jobs
        self.timings = timings
        self.counts = Counter()
        self.details = []
        self.active = set()
        self.lock = Condition()
        self.stopping = False
        self.merged = os.path.samestat(os.fstat(1), os.fstat(2))

    def execute(self, step, capture):
        if step.mode == "skip":
            return Result(0, "SKIP загрузка и запуск стороннего кода отключены (нужен --network)", 0)
        start = monotonic()
        env = os.environ.copy()
        if step.mode == "guard":
            cmd = ["bash", "-uc", 'source ./check_all.sh; "$@"', "check", *step.command]
        else:
            # Свой fd 3 для check_status.py у каждого процесса. Передаём открытый
            # файл через stdin и переносим дескриптор лишь в дочерней оболочке.
            env["BAZI_CHECK_STEP"] = step.command[1]
            # Вложенные проверки учитывают фактический лимит, включая --jobs 1.
            env["BAZI_CHECK_JOBS"] = str(self.jobs)
            cmd = ["/bin/sh", "-c", 'exec "$@" 3<&0 </dev/null', "check", *step.command]
        output = subprocess.PIPE if capture else None
        errors = subprocess.STDOUT if capture and self.merged else output
        with tempfile.TemporaryFile() as note:
            with self.lock:
                if self.stopping:
                    raise InterruptedError
                proc = subprocess.Popen(cmd, stdin=note, stdout=output, stderr=errors,
                                        env=env, start_new_session=True)
                self.active.add(proc)
            try:
                out, err = proc.communicate()
            finally:
                with self.lock:
                    self.active.remove(proc)
                    self.lock.notify_all()
            code = proc.returncode
            note.seek(0)
            return Result(code if code >= 0 else 128 - code, note.read().decode().rstrip("\n"),
                          monotonic() - start, out or b"", err or b"")

    def report(self, step, future):
        try:
            result = future.result()
        except (OSError, UnicodeError) as exc:
            result = Result(1, "", 0, err=f"Ошибка запуска: {exc}\n".encode())
        if step.mode == "skip":
            print("~ не запускалась: сверка скачивает и выполняет сторонний код — включается флагом --network")
        for stream, data in ((sys.stdout, result.out), (sys.stderr, result.err)):
            if data:
                stream.buffer.write(data)
                stream.flush()
        name = step.title.partition(" — ")[0]
        if result.code:
            print(f"✗ FAIL: {' '.join(step.command)} (код {result.code})")
            self.details.append(f"FAIL: {name} — код {result.code}")
            status = "FAIL"
        elif result.note.startswith("SKIP "):
            self.details.append(f"SKIP: {name} — {result.note[5:]}")
            status = "SKIP"
        else:
            status = "PASS"
        self.counts[status] += 1
        if result.note.startswith("PARTIAL "):
            self.details.append(f"Частично: {name} — {result.note[8:]}")
        if self.timings:
            duration = "не запускалась" if step.mode == "skip" else f"{result.seconds:.3f} с"
            print(f"Время шага: {duration} [{status}] {name}", flush=True)

    def stop(self):
        # Прерываем только свои группы. Даём тестам завершить очистку временных файлов.
        with self.lock:
            self.stopping = True
            for proc in self.active:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGTERM)
            if not self.lock.wait_for(lambda: not self.active, timeout=2):
                for proc in self.active:
                    with suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGKILL)

    def run(self, plan):
        start = monotonic()
        with ThreadPoolExecutor(max_workers=self.jobs) as pool:
            try:
                for parallel, group in groupby(plan, lambda s: s.mode in ("first", "local")):
                    batch = list(group)
                    pending = {}
                    if parallel and self.jobs > 1:
                        order = sorted(range(len(batch)), key=lambda i: batch[i].mode != "first")
                        pending = {i: pool.submit(self.execute, batch[i], True) for i in order}
                    # При прямом выводе заголовок должен появиться раньше старта команды.
                    for i, step in enumerate(batch):
                        print(f"\n──────── {step.title}", flush=True)
                        future = pending.pop(i, None) or pool.submit(self.execute, step, False)
                        self.report(step, future)
            finally:
                self.stop()
        c = self.counts
        if self.timings:
            print(f"Время всей проверки: {monotonic() - start:.3f} с (лимит: {self.jobs})")
        print("\n" + "═" * 48)
        for detail in self.details:
            print(f"  {detail}")
        print(f"CHECK_ALL: {c['PASS']} PASS / {c['FAIL']} FAIL / {c['SKIP']} SKIP (всего шагов: {sum(c.values())})")
        return int(c["FAIL"] > 0)


def interrupt(signum, frame):
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    sys.exit(Runner.main(sys.argv[1:]))
