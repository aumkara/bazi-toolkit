# SPDX-License-Identifier: AGPL-3.0-or-later
"""Пропуски в check_all.sh. Обычный запуск скриптов сохраняет свои коды выхода."""
import os
import sys
from typing import NoReturn


def report_skip(reason: str, *, partial: bool = False) -> None:
    """По отдельному каналу сообщает только сам шаг, не вызванные из него скрипты."""
    if os.environ.get("BAZI_CHECK_STEP") == os.path.basename(sys.argv[0]):
        kind = "PARTIAL" if partial else "SKIP"
        os.write(3, f"{kind} {' '.join(reason.split())}\n".encode())


def skip_oracle(reason: str, install: str = "") -> NoReturn:
    """Отсутствие обязательного оракула остаётся ошибкой даже внутри check_all."""
    name = os.path.splitext(os.path.basename(sys.argv[0]))[0]
    hint = f" ({install})" if install else ""
    if "--require" in sys.argv:
        print(f"{name}: {reason}{hint} — оракул обязателен, exit 2")
        sys.exit(2)
    print(f"{name}: {reason} — оракул пропущен{hint}")
    report_skip(reason)
    sys.exit(0)
