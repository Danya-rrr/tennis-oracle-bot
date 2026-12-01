#!/usr/bin/env bash
# Щоденний бот на VPS (docs/DEPLOY.md): встановлення, оновлення коду, cron, перевірка, стан. Комплект збирає tools/make_vps_bundle.py.
#
#   bash vps_bot.sh setup  ~/itf_bot_code.tar ~/itf_bot_state.tar.gz   # перше встановлення: код + база, модель, журнали
#   bash vps_bot.sh update ~/itf_bot_code.tar                          # оновити лише код (стара версія -> ~/itf_bot_backups/)
#   bash vps_bot.sh rollback ~/itf_bot_backups/code_<час>.tar          # повернути попередній код
#   bash vps_bot.sh check [--tests]                                    # Python, файли, ключі (лише наявність), preflight, Telegram
#   bash vps_bot.sh cron [--bankroll 100] [--fill-usd 1] [--schedule oddspapi|apify] [--evening on|off] [--remove]   # блок # >>> itf-bot … # <<< itf-bot
#        08:00 результати за вчора (Apify) + огляд прогнозів + прогнози; 20:00 прогнози на завтра (без результатів)
#        --schedule: звідки розклад в обох запусках: oddspapi (за замовч., безкоштовно, лише матчі з лініями) або apify (повний, ≈ $0.3–0.6)
#        --fill-usd: свіжі матчі гравчинь із завтрашніх пар-кандидаток (Apify, стеля $ на запуск) — у вечірньому запуску; з --evening off — у ранковому
#   bash vps_bot.sh status                                             # останні запуски, прогнози, crontab
#
# Ключі (.apify_token, .telegram_token, .telegram_chat, .oddspapi_key, .cito_key) скрипт не читає й не переносить: їх кладеш руками (docs/DEPLOY.md, крок 3).
# Блок cron контуру A (# >>> tracka) цей скрипт не чіпає; обидва працюють під тим самим замком /tmp/itf.lock.
set -euo pipefail
ROOT="${ITF_ROOT:-$HOME/itf_bot}"
BK_DIR="$HOME/itf_bot_backups"
LOCK=/tmp/itf.lock
TS=$(date -u +%Y%m%dT%H%M%SZ)

die() { echo "СТОП: $*" >&2; exit 1; }
need_py() { python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' || die "потрібен Python 3.8+ (є: $(python3 -V 2>&1))"; }
code_backup() {
  mkdir -p "$BK_DIR"
  local bk="$BK_DIR/code_$TS.tar"
  (cd "$ROOT" && tar -cf "$bk" itf_bot.py itfbot $( [ -d tools ] && echo tools ) $( [ -d tests ] && echo tests ) $( [ -d docs ] && echo docs ))
  echo "$bk"
}
unpack_code() {
  tar -xf "$1" -C "$ROOT"
  find "$ROOT/itfbot" "$ROOT/tools" "$ROOT/tests" -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true
  chmod +x "$ROOT/tools/vps_bot.sh" 2>/dev/null || true
}

locked() {        # під замком cron (той самий, що в запусків auto і контуру A): не міняти код посеред запуску
  exec 9>"$LOCK"
  flock -w 1800 9 || die "замок $LOCK зайнятий понад 30 хв (іде запуск?) — повтори пізніше"
  "$@"
  exec 9>&-
}

case "${1:-}" in
setup)
  CODE="${2:-}"; STATE="${3:-}"
  [ -f "$CODE" ] || die "вкажи архів коду: bash vps_bot.sh setup ~/itf_bot_code.tar ~/itf_bot_state.tar.gz"
  need_py
  mkdir -p "$ROOT"
  if [ -f "$ROOT/itf_bot.py" ]; then
    echo "у $ROOT уже є бот: зберігаю старий код і оновлюю лише код"
    echo "резервна копія коду: $(code_backup)"
  fi
  locked unpack_code "$CODE"
  if [ -n "$STATE" ]; then
    [ -f "$STATE" ] || die "немає архіву стану $STATE"
    if [ -f "$ROOT/model.json" ]; then
      echo "model.json уже є — архів стану НЕ розпаковую (щоб не перезаписати журнали). Якщо справді треба: видали model.json і повтори."
    else
      tar -xzf "$STATE" -C "$ROOT"
      echo "базу, модель і журнали розпаковано"
    fi
  fi
  [ -f "$ROOT/model.json" ] || echo "УВАГА: немає model.json — дай архів стану або запусти: cd $ROOT && python3 itf_bot.py build"
  echo "Далі: ключі (docs/DEPLOY.md, крок 3), потім bash $ROOT/tools/vps_bot.sh check"
  ;;
update)
  CODE="${2:-}"; [ -f "$CODE" ] || die "вкажи архів коду: bash vps_bot.sh update ~/itf_bot_code.tar"
  [ -f "$ROOT/itf_bot.py" ] || die "у $ROOT бота немає — спершу setup"
  BK=$(code_backup)
  locked unpack_code "$CODE"
  echo "код оновлено; попередній: $BK (повернути: bash $ROOT/tools/vps_bot.sh rollback $BK)"
  ;;
rollback)
  BK="${2:-}"; [ -f "$BK" ] || die "вкажи копію: ls $BK_DIR"
  locked tar -xf "$BK" -C "$ROOT"
  echo "код відновлено з $BK"
  ;;
check)
  need_py; cd "$ROOT"
  echo "== Python: $(python3 -V 2>&1)"
  for f in itf_bot.py model.json dq.json; do [ -f "$f" ] && echo "   є $f" || echo "   НЕМАЄ $f"; done
  echo "   файлів бази в data/: $(ls data/*.csv 2>/dev/null | wc -l)"
  for f in .apify_token .telegram_token .telegram_chat .oddspapi_key .cito_key; do [ -s "$f" ] && echo "   ключ $f: є" || echo "   ключ $f: НЕМАЄ"; done
  echo "== preflight"
  python3 itf_bot.py preflight || true
  echo "== Telegram"
  python3 itf_bot.py tg-test || true
  if [ "${2:-}" = "--tests" ]; then
    echo "== тести (на 2 ядрах ≈ 10 хв)"
    python3 -m unittest discover -s tests -b 2>&1 | tail -4 || true
  fi
  ;;
cron)
  shift; EVENING=on; SCHED=oddspapi; REMOVE=0; BANK=""; FILL=""
  while [ $# -gt 0 ]; do case "$1" in
    --evening) EVENING="$2"; shift 2;; --remove) REMOVE=1; shift;;
    --schedule) SCHED="$2"; shift 2;;
    --bankroll) BANK="$2"; shift 2; [[ "$BANK" =~ ^[0-9]+([.][0-9]+)?$ ]] || die "--bankroll: число, напр. 100";;
    --fill-usd) FILL="$2"; shift 2; [[ "$FILL" =~ ^[0-9]+([.][0-9]+)?$ ]] || die "--fill-usd: число доларів, напр. 1";;
    *) die "невідомий параметр $1";; esac; done
  case "$EVENING" in apify|oddspapi) SCHED="$EVENING"; EVENING=on;; on|off) ;; *) die "--evening on | off";; esac   # старий запис --evening apify|oddspapi
  case "$SCHED" in oddspapi|apify) ;; *) die "--schedule oddspapi | apify";; esac
  mkdir -p "$BK_DIR"
  CUR="$(crontab -l 2>/dev/null || true)"
  printf '%s
' "$CUR" > "$BK_DIR/crontab_$TS.txt"
  BASE="$(printf '%s
' "$CUR" | awk '/^# >>> itf-bot/{skip=1} !skip{print} /^# <<< itf-bot/{skip=0}')"
  if [ "$REMOVE" = 1 ]; then
    printf '%s
' "$BASE" | crontab -
    echo "блок бота прибрано; попередній crontab: $BK_DIR/crontab_$TS.txt"; exit 0
  fi
  R="cd $ROOT &&"; L="flock -w 1800 $LOCK"; P="python3 itf_bot.py"; B="${BANK:+ --bankroll $BANK}"; FU="${FILL:+ --fill-usd $FILL}"
  S=""; [ "$SCHED" = oddspapi ] && S=" --schedule-source oddspapi"
  FM=""; FE="$FU"; [ "$EVENING" = off ] && { FM="$FU"; FE=""; }
  BLOCK="# >>> itf-bot (vps_bot.sh cron, $TS)
CRON_TZ=Europe/Warsaw
0 8   * * * $R $L $P auto --oddspapi$S$FM$B --telegram >> auto.log 2>&1"
  [ "$EVENING" = on ] && BLOCK="$BLOCK
0 20  * * * $R $L $P auto --no-results --days tomorrow$S$FE$B --telegram >> auto.log 2>&1"
  BLOCK="$BLOCK
0 6   * * 1 $R tar czf $BK_DIR/state_\$(date +\%F).tgz \$(ls predictions.csv core_log.csv core_runs.csv positions.csv aliases.csv identity_log.jsonl model.json 2>/dev/null) && find $BK_DIR -name 'state_*.tgz' -mtime +60 -delete
5 6   * * 1 $R [ \$(stat -c\%s auto.log 2>/dev/null || echo 0) -gt 20000000 ] && mv -f auto.log auto.log.1
# <<< itf-bot"
  printf '%s\n%s\n' "$BASE" "$BLOCK" | crontab -
  echo "cron встановлено; попередній crontab: $BK_DIR/crontab_$TS.txt"
  crontab -l | sed -n '/^# >>> itf-bot/,/^# <<< itf-bot/p'
  ;;
status)
  cd "$ROOT"
  echo "== crontab"; crontab -l 2>/dev/null | sed -n '/^# >>> itf-bot/,/^# <<< itf-bot/p' || true
  echo "== останні запуски (auto.log)"; grep -E "^(1/3|3/3|Витрачено|Core Engine: розклад|=== ПРОГНОЗИ|⚠ Результати|СТОП)" auto.log 2>/dev/null | tail -12 || echo "   auto.log ще немає"
  if [ -f predictions.csv ]; then
    echo "== predictions.csv: рядків $(($(wc -l < predictions.csv) - 1)), з результатом $(awk -F, 'NR>1 && $(NF-3) ~ /^[0-9]+$/' predictions.csv | wc -l)"
  fi
  ;;
*)
  sed -n '2,12p' "$0"; exit 1 ;;
esac
