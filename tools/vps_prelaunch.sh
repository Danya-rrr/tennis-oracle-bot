#!/usr/bin/env bash
# Контур A на VPS: розгортання, перевірки, запуск і cron (docs/TRACK_A_PRELAUNCH.md). qa-start — лише launch з --owner-permission.
#
#   bash vps_prelaunch.sh deploy  ~/tracka_code.tar      # резервна копія поточного коду -> розпакування нового (під замком cron)
#   bash vps_prelaunch.sh check                           # SHA, qa-status, протокол, кошторис сухого прогону (безкоштовно)
#   bash vps_prelaunch.sh check --rebuild                 # те саме + rebuild_crosscheck (умова 7; 21.11.2026 власник відмовився)
#   bash vps_prelaunch.sh check --fetch                   # те саме + сухий прогін і обсяг: 1 платний запит OddsPapi
#   bash vps_prelaunch.sh check --tests                   # те саме + повний набір тестів на Linux (на 2 ядрах ≈ 10–15 хв)
#   bash vps_prelaunch.sh rollback ~/itf_bot_code_backup_<час>.tar
#   bash vps_prelaunch.sh launch --t0 2026-11-30 --reason "рішення власника …" --owner-permission
#                                                         # СТАН: M0 з файлів комплекту, щотижнева версія, qa-start, якір у Telegram
#   bash vps_prelaunch.sh cron --t0 2026-11-30 --collect 3   # блок cron контуру A (копія crontab); --remove — прибрати блок
#
# Не чіпає data/, журнали, model.json, dq.json, токени, oddspapi_usage.json (крім 1 запиту з --fetch через облік квоти).
# deploy/check/rollback не реєструють моделей і не запускають експеримент; результати check — у /tmp/tracka_prelaunch_<час>/.
set -euo pipefail
ROOT="${ITF_ROOT:-$HOME/itf_bot}"
LOCK=/tmp/itf.lock
TS=$(date -u +%Y%m%dT%H%M%SZ)
PROTOCOL_SHA=015043bd6a73de107fe6dfd48a19900d0e69e5412aee6288f4b377d4c5f73f69

die() { echo "СТОП: $*" >&2; exit 1; }
[ -f "$ROOT/itf_bot.py" ] || die "немає $ROOT/itf_bot.py (вкажи ITF_ROOT=шлях_до_бота)"

case "${1:-}" in
deploy)
  TAR="${2:-}"; [ -f "$TAR" ] || die "вкажи архів коду: bash vps_prelaunch.sh deploy ~/tracka_code.tar"
  BK="$HOME/itf_bot_code_backup_$TS.tar"
  cd "$ROOT"
  flock "$LOCK" bash -c "
    set -e
    tar -cf '$BK' itf_bot.py itfbot \$( [ -d tools ] && echo tools ) \$( [ -d tests ] && echo tests ) \
        \$( [ -f docs/TRACK_A_PROTOCOL.md ] && echo docs/TRACK_A_PROTOCOL.md )
    tar -xf '$TAR' -C '$ROOT'
    find '$ROOT/itfbot' '$ROOT/tools' '$ROOT/tests' -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true
  " || die "резервна копія або розпакування не вдались; код не змінено, якщо не вдалась копія"
  echo "резервна копія попереднього коду: $BK"
  echo "новий код розпаковано в $ROOT; далі: bash $0 check"
  ;;
rollback)
  BK="${2:-}"; [ -f "$BK" ] || die "вкажи резервну копію: bash vps_prelaunch.sh rollback ~/itf_bot_code_backup_<час>.tar"
  cd "$ROOT" && flock "$LOCK" tar -xf "$BK" -C "$ROOT"
  echo "код відновлено з $BK (нові файли, яких не було в копії, лишились — вони без експерименту не діють)"
  ;;
check)
  shift; FETCH=0; TESTS=0; REBUILD=0
  for x in "$@"; do case "$x" in --fetch) FETCH=1;; --tests) TESTS=1;; --rebuild) REBUILD=1;; *) die "невідомий параметр $x";; esac; done
  OUT="/tmp/tracka_prelaunch_$TS"; mkdir -p "$OUT"; cd "$ROOT"
  {
    echo "== 1. SHA зафіксованих файлів"
    sha256sum -c - <<EOF
77cb707a3d28a4e9884e778d62f86474e803d9cfbd7bb990bd4142647f32f4a3 *tools/coverage_sim.py
85874adda2c29eb913e4b12663bacfdf916e174b6d486deeb24ef774bff9fac3 *itfbot/quality.py
118b8b42c99508c102ea9520d622ab2466edf409fecb0c94a234ffbb7a8e660b *itfbot/qstats.py
$PROTOCOL_SHA *docs/TRACK_A_PROTOCOL.md
EOF
    echo "== 2. Стан експерименту (лише читання; очікується INACTIVE)"
    python3 itf_bot.py qa-status | tee "$OUT/qa_status.txt"
    grep -q INACTIVE "$OUT/qa_status.txt" || echo "УВАГА: стан не INACTIVE — далі нічого не запускати, розібратися"
    echo "== 3. Протокол (та сама перевірка, що qa-report, + SHA компонентів)"
    python3 -B tools/tracka_protocol.py check || true
    if [ "$REBUILD" = 1 ]; then
    echo "== 4. Умова 7: перехресна перебудова (лише файли B3, тимчасова тека)"
    rm -rf /tmp/b3data && mkdir -p /tmp/b3data
    awk 'NF>=2 && $1 !~ /^#/ {print $2}' docs/audit/b3_data_manifest.sha256.txt | while read -r f; do
      [ -f "data/$f" ] && cp "data/$f" /tmp/b3data/ || echo "у data/ немає $f"; done
    flock "$LOCK" python3 -B tools/rebuild_crosscheck.py --data-dir /tmp/b3data --json "$OUT/rebuild_check_vps.json" || true
    fi
    echo "== 5. Умови 4–5: сухий прогін і обсяг"
    if [ "$FETCH" = 1 ]; then
      flock "$LOCK" python3 -B tools/tracka_dryrun.py --fetch --days 7 --out "$OUT/dryrun" --yes || true
    else
      python3 -B tools/tracka_dryrun.py --fetch --days 7 --out "$OUT/dryrun"
    fi
    if [ "$TESTS" = 1 ]; then
      echo "== 6. Повний набір тестів на Linux"
      python3 -m unittest discover -s tests -b 2>&1 | tail -5 || true
    fi
  } 2>&1 | tee "$OUT/summary.txt"
  echo
  echo "Усе збережено в $OUT (надіслати summary.txt, rebuild_check_vps.json і dryrun/dryrun.md)."
  ;;
launch)
  shift; T0=""; REASON=""; PERM=0
  while [ $# -gt 0 ]; do case "$1" in
    --t0) T0="$2"; shift 2;; --reason) REASON="$2"; shift 2;; --owner-permission) PERM=1; shift;;
    *) die "невідомий параметр $1";; esac; done
  [ "$PERM" = 1 ] || die "launch створює стан експерименту: лише з --owner-permission (окремий дозвіл власника на qa-start)"
  [ -n "$REASON" ] || die "потрібна --reason (рішення власника, дата)"
  [ "$(date -u -d "$T0" +%u 2>/dev/null)" = 1 ] || die "--t0 має бути понеділком РРРР-ММ-ДД"
  [ "$(date -u -d "$T0" +%s)" -ge "$(date -u -d "$(date -u +%F)" +%s)" ] || die "--t0 не раніше сьогодні (UTC)"
  BUNDLE="$(cd "$(dirname "$0")" && pwd)"
  OUT="/tmp/tracka_launch_$TS"; mkdir -p "$OUT"; cd "$ROOT"
  echo "== 1. SHA коду й протоколу"
  sha256sum -c - <<EOF || die "SHA не збігаються: спершу deploy"
77cb707a3d28a4e9884e778d62f86474e803d9cfbd7bb990bd4142647f32f4a3 *tools/coverage_sim.py
85874adda2c29eb913e4b12663bacfdf916e174b6d486deeb24ef774bff9fac3 *itfbot/quality.py
118b8b42c99508c102ea9520d622ab2466edf409fecb0c94a234ffbb7a8e660b *itfbot/qstats.py
$PROTOCOL_SHA *docs/TRACK_A_PROTOCOL.md
EOF
  python3 -B tools/tracka_protocol.py check || die "протокол не пройшов check"
  python3 itf_bot.py qa-status | tee "$OUT/qa_status_before.txt"
  grep -q INACTIVE "$OUT/qa_status_before.txt" || die "стан не INACTIVE"
  echo "== 2. Тінь M0 — з файлів комплекту, не з model.json бота"
  (cd "$BUNDLE" && sha256sum -c - <<EOF) || die "файли M0 у $BUNDLE не ті"
454e8a005ebd545f2e51d091ed90c4062024ed28d6edfccf3659b6eb990944bb *m0_model.json
7fa83b70e8f11c2080becda3d50d9b135fc2a19f6e472ce6e3c9b05a29db5218 *m0_dq.json
EOF
  if python3 -c "import sys; sys.path.insert(0, '.'); from itfbot import modelreg as R; sys.exit(0 if R.find('M0') else 1)"; then
    echo "M0 уже в реєстрі — пропускаю"
  else
    flock -w 1800 "$LOCK" python3 itf_bot.py model-register --label M0 --model "$BUNDLE/m0_model.json" --dq "$BUNDLE/m0_dq.json" --reason "$REASON"
  fi
  echo "== 3. Щотижнева версія моделі"
  flock -w 1800 "$LOCK" python3 itf_bot.py model-build --weekly | tee "$OUT/model_build.txt"
  echo "== 4. qa-start, T0 = ${T0}T00:00:00Z"
  python3 itf_bot.py qa-start --t0 "${T0}T00:00:00Z" --protocol-sha256 "$PROTOCOL_SHA" --reason "$REASON" | tee "$OUT/qa_start.txt"
  python3 itf_bot.py qa-status | tee "$OUT/qa_status_after.txt"
  grep -q ACTIVE "$OUT/qa_status_after.txt" || die "після qa-start стан не ACTIVE — див. $OUT"
  echo "== 5. Зовнішній якір журналів у Telegram"
  python3 itf_bot.py ledger-anchor --ledger b5a --ledger model_registry --telegram | tee "$OUT/anchor.txt" || true
  python3 -B tools/tracka_notify.py daily || true
  echo
  echo "Експеримент запущено (T0 ${T0}). Далі: bash $0 cron --t0 $T0 --collect 3   (або --collect 2). Усе — у $OUT"
  ;;
cron)
  shift; T0=""; NC=""; REMOVE=0
  while [ $# -gt 0 ]; do case "$1" in
    --t0) T0="$2"; shift 2;; --collect) NC="$2"; shift 2;; --remove) REMOVE=1; shift;;
    *) die "невідомий параметр $1";; esac; done
  CUR="$(crontab -l 2>/dev/null || true)"
  printf '%s\n' "$CUR" > "$HOME/crontab_backup_$TS.txt"
  BASE="$(printf '%s\n' "$CUR" | awk '/^# >>> tracka/{skip=1} !skip{print} /^# <<< tracka/{skip=0}')"
  if [ "$REMOVE" = 1 ]; then
    printf '%s\n' "$BASE" | crontab -
    echo "блок контуру A прибрано; попередній crontab: $HOME/crontab_backup_$TS.txt"; exit 0
  fi
  [ "$NC" = 2 ] || [ "$NC" = 3 ] || die "--collect 2 або 3"
  [ "$(date -u -d "$T0" +%u 2>/dev/null)" = 1 ] || die "--t0 має бути понеділком РРРР-ММ-ДД (той самий, що в qa-start)"
  FROM=$(( $(date -u -d "$T0" +%s) - 86400 ))        # прогнози починаються за добу до T0 (горизонт 30 год)
  R="cd $ROOT &&"; L="flock -w 1800 $LOCK"; N="python3 -B tools/tracka_notify.py"; G="[ \"\$(date -u +\%s)\" -ge $FROM ] &&"
  BLOCK="# >>> tracka (контур A; vps_prelaunch.sh cron, $TS; T0 $T0)
CRON_TZ=Europe/Warsaw
0 3   * * 0 $R $L $N run model-build --weekly >> tracka.log 2>&1
0 7   * * * $R $G $L $N run qa-collect >> tracka.log 2>&1"
  if [ "$NC" = 3 ]; then
    BLOCK="$BLOCK
0 14  * * * $R $G $L $N run qa-collect >> tracka.log 2>&1
0 21  * * * $R $G $L $N run qa-collect >> tracka.log 2>&1"
  else
    BLOCK="$BLOCK
0 15  * * * $R $G $L $N run qa-collect >> tracka.log 2>&1"
  fi
  BLOCK="$BLOCK
30 9  * * * $R $L $N run qa-settle >> tracka.log 2>&1
0 10  * * * $R $L $N run qa-close --max 60 >> tracka.log 2>&1
45 10 * * * $R $N run qa-verify >> tracka.log 2>&1
0 11  * * * $R $L python3 itf_bot.py ledger-anchor --ledger b5a --ledger model_registry --ledger imports --telegram >> tracka.log 2>&1
5 11  * * * $R $N daily >> tracka.log 2>&1
0 12  * * 1 $R $L $N run --send qa-report --look interim >> tracka.log 2>&1
# <<< tracka"
  printf '%s\n%s\n' "$BASE" "$BLOCK" | crontab -
  echo "cron встановлено; попередній crontab: $HOME/crontab_backup_$TS.txt"; crontab -l | sed -n '/^# >>> tracka/,/^# <<< tracka/p'
  ;;
*)
  sed -n '2,15p' "$0"; exit 1 ;;
esac
