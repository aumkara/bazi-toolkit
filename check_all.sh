#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Tim
# check_all.sh — ОДНА кнопка: все самопроверки проекта разом.
# Гонять после ЛЮБОЙ правки кода (и перед выверкой скиллов).
# Состав — см. вызовы run ниже: окружение и скиллы, golden и кросс-тождества движков, --test калькуляторов, отчёт,
# веб, MCP по протоколу, формат ошибок CLI, гейт утечек, внешние оракулы. Оракул без установленной библиотеки
# пропускается с кодом 0. Выход 0 = нет FAIL (возможны SKIP); 1 = есть FAIL; 2 = неверный аргумент.
# Использование:  bash check_all.sh [--jobs N] [--timings] [--network]
#   --jobs N (или BAZI_CHECK_JOBS) — 1…8 шагов одновременно, auto — до 6 по числу процессоров.
#   --jobs 1 — последовательно с прямым выводом.
#   --timings — время выполнения каждого шага и всей батареи.
#   --network (или BAZI_NETWORK_CHECKS=1) — дополнительно три сверки, которые СКАЧИВАЮТ И ВЫПОЛНЯЮТ сторонний код
#   (Ciallo под node, mingpan через npx, Numerologist с GitHub). Без флага они не запускаются вовсе: обычная
#   установка не должна выполнять чужой код без явного согласия.

# окружение: swisseph обязан быть в .venv (issue #6) — иначе движки честно откажутся считать
check_env() {
  [ -x .venv/bin/python ] || { echo "✗ нет .venv — bash setup.sh"; return 1; }
  .venv/bin/python -c "import swisseph, ephem" 2>/dev/null || { echo "✗ в .venv нет pyswisseph/ephem — bash setup.sh"; return 1; }
  echo "✓ .venv: $(.venv/bin/python -c 'import sys,swisseph; print(f"python {sys.version.split()[0]}, swisseph {swisseph.version}")')"
}
# скиллы: вывод skill tool OpenCode обрезается на ~45 КБ — ядро любого скилла держим ≤ 40 КБ (issue #14)
check_skill_sizes() {
  local bad=0 f sz
  local files=(skills/*/SKILL.md)
  [ -f "${files[0]}" ] || { echo "✗ не найдено ни одного skills/*/SKILL.md"; return 1; }
  for f in "${files[@]}"; do
    sz=$(wc -c < "$f") || return 1
    if [ "$sz" -gt 40960 ]; then echo "✗ $f: $sz байт > 40 КБ — вынеси часть в references/"; bad=1; fi
  done
  [ "$bad" = 0 ] && echo "✓ ${#files[@]} SKILL.md, все ≤ 40 КБ"
  return $bad
}

# У grep код 1 означает отсутствие совпадений, код 2 — ошибку чтения.
matches() { grep "$@" || [ "$?" -eq 1 ]; }

# скиллы находят проект только через ${BAZI_DIR:-$HOME/.bazi}: зашитый путь чьей-то машины ломает их у всех остальных
check_skill_paths() {
  local bad=0 hits count expected="\${BAZI_DIR:-\$HOME/.bazi}"
  set -o pipefail
  hits=$(matches -rnF 'BAZI_DIR:-' skills | matches -vF "$expected") || return 1
  [ -z "$hits" ] || { echo "✗ корень проекта задан не через $expected:"; echo "$hits" | cut -c1-160; bad=1; }
  hits=$(matches -rnE '(~|[$]HOME|/Users/[^/ ]+|/home/[^/ ]+)/(Documents|Desktop|Downloads)/' skills) || return 1
  [ -z "$hits" ] || { echo "✗ в скиллах зашит путь в домашней папке:"; echo "$hits" | cut -c1-160; bad=1; }
  count=$(matches -rlF "$expected" skills | wc -l | tr -d ' ') || return 1
  [ "$bad" = 0 ] && echo "✓ $count файлов скиллов берут корень из $expected, зашитых домашних путей нет"
  return $bad
}

# версия и зависимости записаны в двух местах — они обязаны совпадать
check_meta() {
  local v_py v_ch bad=0 dep pins
  v_py=$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -1)
  v_ch=$(sed -n 's/^## \[\([0-9][^]]*\)\].*/\1/p' CHANGELOG.md | head -1)
  if [ -z "$v_py" ] || [ "$v_py" != "$v_ch" ]; then echo "✗ версия: pyproject.toml «${v_py}» ≠ верхняя запись CHANGELOG.md «${v_ch}»"; bad=1; fi
  pins=$(matches -hoE '^[A-Za-z0-9_.-]+==[0-9][^ ]*' requirements.txt requirements-dev.txt) || return 1
  while IFS= read -r dep; do
    [ -n "$dep" ] || continue
    grep -qF "\"$dep\"" pyproject.toml || { echo "✗ $dep есть в requirements*.txt, но в pyproject.toml другая версия или его нет"; bad=1; }
  done <<< "$pins"
  [ "$bad" = 0 ] && echo "✓ версия $v_py: pyproject.toml = CHANGELOG.md; закреплённые зависимости requirements*.txt = pyproject.toml"
  return $bad
}

# check_runner.py загружает функции выше через source, не запуская батарею повторно.
if [[ "${BASH_SOURCE[0]}" != "$0" ]]; then return 0; fi
set -u
cd "$(dirname "$0")" || exit 1
NETWORK="${BAZI_NETWORK_CHECKS:-0}"
JOBS="${BAZI_CHECK_JOBS:-auto}"
TIMINGS=0
check_jobs() {
  case "$1" in
    auto|[1-8]) ;;
    *) echo "ошибка: --jobs / BAZI_CHECK_JOBS — нужно целое число от 1 до 8 или auto" >&2; exit 2 ;;
  esac
}
while [ "$#" -gt 0 ]; do
  case "$1" in
    --network) NETWORK=1 ;;
    --timings) TIMINGS=1 ;;
    --jobs) JOBS="${2:-}"; check_jobs "$JOBS"; shift ;;
    *) echo "неизвестный аргумент: $1 (использование: bash check_all.sh [--jobs N] [--timings] [--network])" >&2; exit 2 ;;
  esac
  shift
done
check_jobs "$JOBS"
export PYTHONDONTWRITEBYTECODE=1
PY=".venv/bin/python"; [ -x "$PY" ] || PY=python3

# Каждый элемент argv передаётся отдельно; перед группой — режим и длина вместе с заголовком.
# run_first: длинные независимые проверки начинаем раньше, сохраняя порядок отчёта.
plan=()
guard()      { plan+=(guard "$#" "$@"); }
run_serial() { plan+=(serial "$#" "$@"); }
run()        { plan+=(local "$#" "$@"); }
run_first()  { plan+=(first "$#" "$@"); }
run_net() {
  if [ "$NETWORK" = 1 ]; then run_serial "$@"; else plan+=(skip 1 "$1"); fi
}

guard "окружение — .venv с pyswisseph и ephem"                        check_env
guard "версия и зависимости — pyproject.toml = CHANGELOG.md = requirements*.txt" check_meta
guard "размер скиллов — SKILL.md ≤ 40 КБ (обрезка skill tool)"        check_skill_sizes
guard "пути в скиллах — корень только через BAZI_DIR или ~/.bazi"     check_skill_paths
run_serial "verify_all — чистый тест движков (golden + кросс-тождества)"   "$PY" verify_all.py
run "Дата, местная минута и смещение UTC в калькуляторах"         "$PY" test_chart_input.py
run "Солнечные месяцы, столпы удачи и смена терминов Ци Мэнь"     "$PY" test_solar_terms.py
run "Эфемериды, конвенции узлов и сверка окна с полными картами"    "$PY" test_ephem_usage.py
run "Ба Цзы — полночь, солнечные термины, перевод часов и повтор стволов" "$PY" test_bazi.py
run "Границы календаря, обратный поиск, время Ци Мэнь и подпериоды Джйотиш" "$PY" test_calculations.py
run "Mingpan и Numerologist — форматы, кеш и обработка ошибок без сети" "$PY" test_oracles.py
run_first "check_all — счётчики, причины пропусков и коды выхода без сети" "$PY" test_check_all.py
run "timezones --test — исторические оффсеты (якоря Wikipedia/IANA)" "$PY" timezones.py --test
run "time_window --test — устойчивость показателей к минуте рождения" "$PY" time_window.py --test
run "retro_signals --test — кандидаты вопросов о прошлом с основаниями из JSON" "$PY" retro_signals.py --test
run "recheck_profiles --test — проверка персистов на синтетических данных" "$PY" recheck_profiles.py --test
run "Пакетная перепроверка архива — штампы, Лосар, ошибки и изоляция" "$PY" test_recheck_profiles.py
run "MCP, подмена карт в совместимости и пересчёт архива пяти карт" "$PY" test_profile_checks.py
run "Профиль и пара — один процесс, проверка движков, изоляция и совпадение с CLI" "$PY" test_profile_charts.py
run "Контракты JSON v1 — поля и типы v0.2.1, MCP, старые карты и отказы" "$PY" test_json_contracts.py
run "compat --selftest — инварианты совместимости"     "$PY" compat.py --selftest
run "infographics --test — все генераторы графиков"    "$PY" infographics.py --test
run "Графики профиля — повтор, изоляция, ошибки SVG"     "$PY" test_infographics.py
run "validate_layouts — раскладка SVG на 8 рождениях"  "$PY" validate_layouts.py --check-only
run "validate_synthesis --test — линтер синтеза (ложные HARD + протечки)" "$PY" validate_synthesis.py --test
run "bazi_report --test — .md-отчёт по карте: разделы, оговорки, таблицы, графики" "$PY" bazi_report.py --test
run "Печать PDF — изоляция, таймаут, сохранность файлов (имитатор Chrome)" "$PY" test_md2pdf.py
run "web --selftest — локальная веб-версия: карта = bazi.py --json, отказы, только localhost" "$PY" web.py --selftest
run "fact_check_reading --test — сверка фактов чтения с JSON (самопроверка)" "$PY" fact_check_reading.py --test
run "mcp_server --selftest — инструменты MCP: функции, протокол в памяти и по stdio (isError, схемы)" "$PY" mcp_server.py --selftest
run_first "Процесс MCP — совпадение с CLI, параллельные запросы, отказы и перезапуск" "$PY" test_mcp_worker.py
run "verify_honesty_map — карта honesty-полей скилла = фактический вывод движков" "$PY" verify_honesty_map.py
run "check_public --test — самопроверка поиска утечек" "$PY" check_public.py --test
run "check_public — проверка дерева: пути, email, токены, личные чтения" "$PY" check_public.py
# внешние оракулы (issue #17): пропуск, если библиотека не установлена; FAIL только на настоящих расхождениях
run "verify_vs_lunar — оракул lunar-python: 4 столпа Ба Цзы (пропуск, если не установлен)" "$PY" verify_vs_lunar.py 120
run "verify_vs_iztro — оракул x-iztro: карта 紫微 (пропуск, если не установлен)"     "$PY" verify_vs_iztro.py 40
run "verify_vs_pyhd — оракул pyhd: карта Дизайна Человека (пропуск, если не установлен)" "$PY" verify_vs_pyhd.py 40
run "verify_vs_caltib — оракул caltib: таблица Лосара (пропуск, если не установлен)"    "$PY" verify_vs_caltib.py
run_first "check_cli_errors — единый формат ошибок CLI: код 2, сообщение в stderr, JSON-конверт" "$PY" check_cli_errors.py
run "ziwei --test — 命宫, 身宫, 五行局, 安紫微 на известных случаях"                 "$PY" ziwei.py --test
run "qimen --test — 置闰: известные случаи + инварианты 2020–2025"                 "$PY" qimen.py --test
run "meihua --test — 64 гексаграммы = таблица скилла, 互/变/错/综, 体用, 卦气"      "$PY" meihua.py --test
run "verify_meihua_table — 64 гексаграммы против Wikipedia (офлайн-фикстура)"       "$PY" verify_meihua_table.py
run "bazi_reverse --test — обратный поиск дат по столпам (ректификация)"            "$PY" bazi_reverse.py --test
run "geju --test — структура 格局 по 月令 и школа 子平真诠 вторым взглядом на 用神"      "$PY" geju.py
run "verify_vs_kinqimen — оракул kinqimen: доска 奇门 拆补 (пропуск, если не установлен)" "$PY" verify_vs_kinqimen.py 40
run "verify_vs_kinqimen --method zhirun — доска 置闰 (局 kinqimen — эвристика, информативно)" "$PY" verify_vs_kinqimen.py 30 --method zhirun
run_net "verify_vs_ciallo — оракул Ciallo (node): 置闰 局/元/闰 + доска (пропуск без node/сети)"  "$PY" verify_vs_ciallo.py 40
# В полных задачах GitHub Actions пропуск этих сверок тоже должен завершиться ошибкой.
ci_require=""
if [ "${GITHUB_ACTIONS:-}" = true ]; then ci_require=--require; fi
run_net "verify_vs_mingpan — оракул mingpan (MCP, npx): 梅花 起卦 + 奇门 拆补" "$PY" verify_vs_mingpan.py 20 $ci_require
run_net "verify_vs_numerologist — 2-й оракул 紫微 без iztro (ziwei_cli.py)" "$PY" verify_vs_numerologist.py 30 $ci_require
run "verify_vs_dashaflow — оракул dashaflow: Лагна/грахи/накшатра/маха- и антардаша (пропуск, если не установлен)" "$PY" verify_vs_dashaflow.py 30

exec "$PY" check_runner.py "$JOBS" "$TIMINGS" "${plan[@]}"
