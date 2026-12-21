#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Tim
# md2pdf.sh — Markdown → PDF через headless Google Chrome (без pandoc/LaTeX).
# Рендерит кириллицу, китайские иероглифы (八字) и таблицы; цветные эмодзи
# конвертер заранее заменяет на моно-символы (headless Chrome их не встраивает).
#
# Использование:
#   ./md2pdf.sh файл.md [файл2.md ...]   — конкретные файлы
#   ./md2pdf.sh путь/к/папке             — все *.md в папке (без рекурсии)
# Рядом с каждым X.md создаётся X.pdf. Переопределить браузер: CHROME=... ./md2pdf.sh
set -eu
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec python3 -B "$SCRIPT_DIR/md2pdf.py" "$@"
