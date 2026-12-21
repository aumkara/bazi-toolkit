# SPDX-License-Identifier: AGPL-3.0-or-later
"""Последовательный запуск CLI в отдельном процессе подключения MCP или проверки раскладки."""
import io
import sys
from contextlib import redirect_stderr, redirect_stdout
from importlib import import_module

import cli_errors
from json_worker import serve

# Имя файла, модуль и точка входа задаются проектом. Путь от клиента не исполняется.
_COMMANDS = {
    "bazi.py": ("bazi", "main"),
    "bazi_reverse.py": ("bazi_reverse", "main"),
    "gene_keys.py": ("gene_keys", "_cli"),
    "hd.py": ("hd", "_cli"),
    "jyotish.py": ("jyotish", "_cli"),
    "meihua.py": ("meihua", "main"),
    "qimen.py": ("qimen", "main"),
    "tibetan.py": ("tibetan", "_cli"),
    "ziwei.py": ("ziwei", "main"),
}
_SWITCHES = {
    "bazi": ("TIANYI_VERSION", "YANGREN_YIN", "SHENSHA_BASE", "LATE_ZI_HOUR_STEM"),
    "qimen": ("METHOD", "ZHIRUN_THRESHOLD"),
}


def _calculate(request):
    script, args = request
    module, entry = _COMMANDS[script]
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        raise ValueError("ожидались строковые аргументы калькулятора")
    calculator = import_module(module)
    main = getattr(calculator, entry)
    # В сервере MCP и потоке веб-версии глобальные потоки и argv не меняются.
    # Здесь до полного завершения CLI следующий запрос ещё не читается.
    saved = {k: getattr(calculator, k) for k in _SWITCHES.get(module, ())}
    argv = sys.argv
    with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
        try:
            sys.argv = [script, *args, "--json"]
            cli_errors.run(main)
        except SystemExit as exc:
            return (0 if exc.code is None else exc.code), out.getvalue(), err.getvalue()
        finally:
            sys.argv = argv
            for key, value in saved.items():
                setattr(calculator, key, value)


if __name__ == "__main__":
    if sys.argv[1:] == ["--layouts"]:
        # Отдельный локальный запуск валидатора. У MCP список из девяти команд остаётся прежним.
        _COMMANDS = {name: _COMMANDS[name] for name in
                     ("bazi.py", "hd.py", "jyotish.py", "tibetan.py", "gene_keys.py")}
        _COMMANDS["matrix.py"] = ("matrix", "_cli")
    serve(_calculate, lambda message: (1, "", message))
