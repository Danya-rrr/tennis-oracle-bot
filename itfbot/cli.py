"""
ITF value bot, v0.6.4 Core Engine  (тільки stdlib, Python 3.8+)

ЩОДЕННА РОБОТА (методологія "сильна проти слабкої", жіночі ITF, тотал геймів «менше»):
  auto      - ЩОДЕННА КОМАНДА: результати -> огляд учорашніх прогнозів -> розклад -> прогнози на сьогодні/завтра:
              імовірність «менше» 13.5–18.5 з поправкою (itfbot/calibration.py) і чесний кеф; --telegram надсилає все в чат.
              Без коштів на Apify результати пропускаються, а розклад береться з OddsPapi (--schedule-source oddspapi — одразу)
  pred-review   - огляд прогнозів (predictions.csv) проти факту: за день (учора) і накопичена калібровка
  core      - те саме по вже збереженому розкладу (schedule.json), без Apify; --odds файл.csv для кефів пачкою
  card      - картка одного матчу: профілі, PSR, оцінка по 10 категоріях, прогноз з поправкою; --quote — кефи кількох контор
  analyze       - заключення по матчу без ставок: ймовірності, ринок без маржі, EV з похибкою, мінімальний кеф, умови відмови
  core-review   - журнал відбору core_log.csv проти факту (відібрані й відхилені)
  backtest-core - перевірка гіпотези на історії: навчання / підбір порогів / незалежний тест
  pos           - записати РЕАЛЬНУ позицію (тотал, фора, 1-й сет): прогноз моделі фіксується, ризик на матч і день перевіряється
  pos-result    - закрити позицію за фактом (вручну або --auto з бази); pos-review - гроші, Brier, log loss, просадка, ризик
  tg-test       - перевірити Telegram
  cito          - результати ITF Women з Cito API (безкоштовно, до 90 днів назад); auto робить це щодня, якщо є ключ .cito_key
  fill          - свіжі матчі гравчинь-кандидаток (Apify sports-odds-lab) разом з історією кефів на тотал; auto --fill-usd 1 робить це щодня
  odds-test     - перевірити ключ OddsPapi; auto/core/card --oddspapi беруть кефи Superbet для кандидатів
  recheck       - ще раз запитати кефи кандидатів, що стартують у найближчі години (для cron щогодини)
  preflight     - готовність без мережі: ключі (лише наявність), база, модель, журнали, список неперевіреного

БАЗА Й МОДЕЛЬ:
  download  - качає відкриті дані Jeff Sackmann (WTA/ITF)
  build     - Elo, PSR, профілі й розподіли геймів -> model.json
  import-flashscore - додати свіжі результати зі скрапера (з кваліфікацією) у базу
  backfill      - поповнити базу результатами за період (Apify crawlplant; джерело з 11.2026 не відповідає); без --yes лише кошторис
  find      - шукає гравчиню за частиною імені;  alias - прив'язати написання з букмекера до імені в базі
  backtest, backtest-totals, simulate, tune - walk-forward перевірки Elo і тоталів на історії

ПЕРЕВІРКА ДОСТОВІРНОСТІ ТА ЕКСПЕРИМЕНТ КОНТУРУ A (docs/TRACK_A_IMPLEMENTATION_PLAN.md):
  qa-status/start/stop/permit/ack/recover, qa-collect/settle/close/verify/report/offline - контур A (qa-start — лише за окремим рішенням власника)
  model-register/build/verify/freeze/list - реєстр версій моделі (models/, model_registry.jsonl)
  b5-collect/b5-settle/b5-clv/b5-report/b5-verify - B5: прогнози до старту в b5_log.jsonl, кефи Superbet, факти, метрики
  comp-start/comp-decide/comp-add/comp-settle/comp-report/comp-verify - Competition Mode: журнал прогнозів з хеш-ланцюгом
  walkforward, data-audit, data-snapshot/rollback/import, odds-log/import/report, odds-hist-import, ledger-anchor/verify, report
  identity-scan/apply/confirm/reject/undo/status/compare/export/wfdiff - реєстр ідентичностей гравчинь (docs/IDENTITY.md)

Бот НЕ робить ставок: тільки оцінює.
ПОДАТОК (PZBuk): 12% зі ставки, тобто виплата = ставка × 0.88 × кеф. За замовч. --tax 0.12.
Якщо виплата з одного купона понад 2 280 zł, з неї знімають ще 10%: Core Engine показує стелю ставки для кожного кефа.

Приклади:
  python3 itf_bot.py auto --telegram
  python3 itf_bot.py pred-review
  python3 itf_bot.py card "Blinkova" "Heddar" --surface Hard --lines "15.5=2.11 14.5=1.90"
  python3 itf_bot.py analyze "Blinkova" "Heddar" --lines "16.5=1.95" --over "16.5=1.85" --level 25
"""
import argparse, os, sys

from .analysis import analyze_cmd
from .auto import auto_cmd
from .backtest_core import backtest_core_cmd
from .preflight import preflight_cmd
from .dataquality import dq_status_cmd
from .dq_walkforward import dq_walkforward_cmd
from .gapresearch import gap_research_cmd
from .recovery import data_coverage_cmd
from .identity_cmds import (identity_apply_cmd, identity_compare_cmd, identity_confirm_cmd, identity_export_cmd, identity_reject_cmd, identity_scan_cmd,
                            identity_status_cmd, identity_undo_cmd, identity_wfdiff_cmd)
from .report import report_cmd
from .oddsbook import odds_import_cmd, odds_log_cmd, odds_report_cmd
from .dataaudit import data_audit_cmd, data_import_cmd, data_rollback_cmd, data_snapshot_cmd
from .walkforward import walkforward_cmd
from .competition import comp_add_cmd, comp_report_cmd, comp_settle_cmd, comp_start_cmd, comp_verify_cmd
from .paper import comp_decide_cmd
from .anchor import anchor_cmd, ledger_verify_cmd
from .oddshist import odds_hist_import_cmd
from .b5 import b5_clv_cmd, b5_collect_cmd, b5_report_cmd, b5_settle_cmd, b5_verify_cmd
from .backtests import backtest, backtest_totals, simulate_cmd, tune_cmd
from .basic_cmds import find
from .config import CITO_RUN_CREDITS, CORE_MIN_SCORE, CORE_MIN_SHARE, DEFAULT_TAX, FILL_MIN_SHARE, FILL_STALE_DAYS, TENDENCY_K
from .core_cmds import card_cmd, core_cmd
from .data import download
from .integrations.apify import backfill_cmd, fill_cmd
from .integrations.cito import cito_cmd
from .integrations.flashscore import import_flashscore_cmd
from .integrations.oddspapi import OP_BOOKS, OP_MAX, OP_MONTH_CAP, odds_test_cmd, recheck_cmd
from .integrations.telegram import tg_test_cmd
from .journals.core_log import core_review_cmd
from .journals.predictions import pred_review_cmd
from .journals.positions import pos_cmd, pos_result_cmd, pos_review_cmd
from .model import build
from .players import alias_cmd


def _tg_lines(lines):
    from .integrations.telegram import tg_send
    return tg_send(chr(10).join(lines))


def _off():
    from . import offline
    return offline


def _ql():
    from . import quality
    return quality


def _ta():
    from . import tracka
    return tracka


def _mr():
    from . import modelreg
    return modelreg


def _build_cmd(a):
    """build робочої моделі: при заморожуванні (ON / INCONSISTENT) — зупинка з поясненням (план §3.6, п. 1)."""
    from .model import ModelFrozen
    try:
        build(a.tendency_k, a.shift_scale)
    except ModelFrozen as e:
        raise SystemExit(f"{e}. Робочу модель не перебудовано; версії контуру A — model-build")


def _guarded(action, a, fn):
    """Команда, що змінює захищений вхід контуру A: дозвіл (expguard.permit_scope) і зрозуміла відмова замість traceback."""
    from . import expguard as G
    return G.run_guarded(lambda: _permitted(G, action, a, fn))


def _permitted(G, action, a, fn):
    """Команда, що змінює захищений вхід: поза експериментом — як раніше; під час експерименту — лише з --permit (expguard.permit_scope).
    Команди-«звіти» без змін (data-rollback без --yes, data-import без --apply, identity-apply без --yes) дозволу не витрачають."""
    dry = (action == "data-rollback" and not (getattr(a, "name", None) and getattr(a, "yes", False))) or           (action == "data-import" and not getattr(a, "apply", False)) or (action == "identity-apply" and not getattr(a, "yes", False))
    if dry:
        return fn()
    with G.permit_scope(action, getattr(a, "permit", None)):
        return fn()


def main():
    for s_ in (sys.stdout, sys.stderr):      # вивід у файл або стара консоль Windows: не падати на символах поза кодуванням
        try:
            if s_.isatty():
                s_.reconfigure(errors="replace")
            else:
                s_.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description="ITF value bot v0.6 (Core Engine)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("download"); d.add_argument("--from-year", type=int, default=2010); d.add_argument("--to-year", type=int, default=2026); d.add_argument("--permit", help="ID одноразового дозволу (qa-permit) під час експерименту контуру A")
    bd = sub.add_parser("build"); bd.add_argument("--tendency-k", type=float, default=64.0, dest="tendency_k"); bd.add_argument("--shift-scale", type=float, default=0.75, dest="shift_scale")    # ті самі значення, з якими модель перебудовує auto
    for nm in ("backtest", "backtest-totals"):
        s = sub.add_parser(nm); s.add_argument("--test-fraction", type=float, default=0.2)
    for nm in ("simulate", "tune"):
        s_ = sub.add_parser(nm)
        s_.add_argument("--eval-from", type=int, dest="eval_from", help="дата початку тесту YYYYMMDD, напр. 20240101")
        s_.add_argument("--test-fraction", type=float, default=0.2, dest="test_fraction")
        s_.add_argument("--margin", type=float, default=0.06); s_.add_argument("--tax", type=float, default=DEFAULT_TAX)
        s_.add_argument("--thr", type=float, default=0.03, help="мінімальний edge для ставки")
        s_.add_argument("--tendency-k", type=float, default=TENDENCY_K, dest="tendency_k")
        s_.add_argument("--shift-scale", type=float, default=1.0, dest="shift_scale")
        s_.add_argument("--book", choices=["base", "elo"], default="elo", help="який 'букмекер' для порівняння")
        s_.add_argument("--offsets", default="-1,0,1", help="зсуви ліній від основної; 0 = тільки основна лінія")
        s_.add_argument("--ks", default="32,64,128"); s_.add_argument("--scales", default="0.5,0.75,1.0")
    fd = sub.add_parser("find"); fd.add_argument("query")
    imp = sub.add_parser("import-flashscore"); imp.add_argument("file", help="JSON або CSV з Apify (tagadanar/tennis-live-scores)")
    au = sub.add_parser("auto", help="сам тягне результати й розклад з Apify і дає прогнози на Under")
    au.add_argument("--days", nargs="+", default=["today", "tomorrow"]); au.add_argument("--results-days", nargs="+", default=["yesterday", "today"], dest="results_days")
    au.add_argument("--no-results", action="store_true", dest="no_results", help="не тягнути результати (дешевше, але база не оновиться)")
    au.add_argument("--no-cito", action="store_true", dest="no_cito", help="не брати результати з Cito API (за замовч. беруться, якщо є ключ .cito_key)")
    au.add_argument("--no-build", action="store_true", dest="no_build", help="не перебудовувати model.json після нових результатів (план §3.6)")
    au.add_argument("--max-results", type=int, default=400, dest="max_results")
    au.add_argument("--schedule-source", choices=["apify", "oddspapi"], default="apify", dest="schedule_source",
                    help="apify = повний розклад Flashscore ($0.004 за матч; якщо Apify недоступний, сам переходить на OddsPapi); "
                         "oddspapi = 1 безкоштовний запит, але не всі турніри")
    au.add_argument("--fill-usd", type=float, default=0.0, dest="fill_usd",
                    help="підтягнути свіжі матчі гравчинь із пар з розривом, потім із застарілими даними, не більше стільки $ за запуск (напр. 1.0)")
    au.add_argument("--fill-min-share", type=float, default=FILL_MIN_SHARE, dest="fill_min_share",
                    help=f"підтягувати лише пари, де фаворитці очікувано не менше цієї частки геймів (за замовч. {FILL_MIN_SHARE})")
    au.add_argument("--fill-stale-days", type=int, default=FILL_STALE_DAYS, dest="fill_stale_days",
                    help=f"на залишок бюджету fill: гравчині, чий останній матч у базі старший за стільки днів або з < 10 матчами, "
                         f"з пар, що можуть стати кандидатами (за замовч. {FILL_STALE_DAYS}; 0 = вимкнути)")
    ci = sub.add_parser("cito", help="результати ITF Women з Cito API за період (безкоштовний ключ: 500 кредитів на місяць, до 90 днів назад)")
    ci.add_argument("--from", dest="frm", help="РРРР-ММ-ДД, за замовч. 3 дні до --to"); ci.add_argument("--to", help="РРРР-ММ-ДД, за замовч. учора")
    ci.add_argument("--max-credits", type=int, default=CITO_RUN_CREDITS, dest="max_credits", help=f"стеля кредитів на запуск (за замовч. {CITO_RUN_CREDITS})")
    ci.add_argument("--no-build", action="store_true", dest="no_build")
    ci.add_argument("--tendency-k", type=float, default=64.0, dest="tendency_k"); ci.add_argument("--shift-scale", type=float, default=0.75, dest="shift_scale")
    fl = sub.add_parser("fill", help="свіжі матчі гравчинь (Apify sports-odds-lab, $0.005 за матч, разом із кефами на тотал); без --yes лише кошторис")
    fl.add_argument("names", nargs="*", help="імена як у розкладі: \"Bosio V.\" \"Konishi Silva J.\"; без імен - пари з розривом із schedule.json")
    fl.add_argument("--file", help="JSON розкладу (за замовч. schedule.json)"); fl.add_argument("--usd", type=float, default=1.0, help="стеля витрат за запуск, $")
    fl.add_argument("--years", nargs="+", help="сезони, за замовч. поточний"); fl.add_argument("--fresh-days", type=int, default=21, dest="fresh_days")
    fl.add_argument("--min-share", type=float, default=FILL_MIN_SHARE, dest="min_share", help="без імен: лише пари, де фаворитці очікувано не менше цієї частки геймів")
    fl.add_argument("--stale-days", type=int, default=FILL_STALE_DAYS, dest="stale_days",
                    help=f"без імен: на залишок бюджету гравчині із застарілими (старші за N днів) чи тонкими даними (за замовч. {FILL_STALE_DAYS}; 0 = вимкнути)")
    fl.add_argument("--yes", action="store_true"); fl.add_argument("--no-build", action="store_true", dest="no_build")
    fl.add_argument("--tendency-k", type=float, default=64.0, dest="tendency_k"); fl.add_argument("--shift-scale", type=float, default=0.75, dest="shift_scale")
    bf = sub.add_parser("backfill", help="поповнити базу результатами за період (Apify crawlplant); без --yes лише кошторис")
    bf.add_argument("--from", dest="date_from", help="РРРР-ММ-ДД або -30; за замовч. тиждень до кінця бази")
    bf.add_argument("--to", dest="date_to", help="РРРР-ММ-ДД; за замовч. сьогодні")
    bf.add_argument("--tours", nargs="+", choices=["itf-women", "wta", "challenger-women"], help="за замовч. усі три жіночі")
    bf.add_argument("--max", type=int, help="стеля матчів у запуску"); bf.add_argument("--yes", action="store_true", help="так, запустити (з витратами)")
    bf.add_argument("--sample", action="store_true", help="пробний запуск на 30 матчів (≈$0.03), у базу не пише")
    bf.add_argument("--file", help="імпорт уже завантаженого JSON/CSV з цього актора"); bf.add_argument("--run", help="дочитати результат запуску Apify за номером")
    bf.add_argument("--no-build", action="store_true", dest="no_build")
    bf.add_argument("--tendency-k", type=float, default=64.0, dest="tendency_k"); bf.add_argument("--shift-scale", type=float, default=0.75, dest="shift_scale")
    au.add_argument("--tendency-k", type=float, default=64.0, dest="tendency_k"); au.add_argument("--shift-scale", type=float, default=0.75, dest="shift_scale")
    for p_ in (au,):
        p_.add_argument("--tour", choices=["W", "M", "ALL"], default="W"); p_.add_argument("--min-share", type=float, default=0.64, dest="min_share")
        p_.add_argument("--min-matches", type=int, default=10, dest="min_matches"); p_.add_argument("--show-unknown", type=int, default=10, dest="show_unknown")
        p_.add_argument("--qual-only", action="store_true", dest="qual_only", help="лише кваліфікація"); p_.add_argument("--tax", type=float, default=DEFAULT_TAX)
    al = sub.add_parser("alias"); al.add_argument("alias"); al.add_argument("name"); al.add_argument("--permit", help="ID одноразового дозволу (qa-permit) під час експерименту контуру A")
    au.add_argument("--min-score", type=float, default=CORE_MIN_SCORE, dest="min_score"); au.add_argument("--cards", type=int, default=3, help="скільки повних карток показати")
    au.add_argument("--bankroll", type=float); au.add_argument("--odds", help="CSV з кефами: p1,p2,odds1,odds2,u13.5,...,u18.5")
    for p__ in (au,):
        p__.add_argument("--oddspapi", action="store_true", help="підтягнути кефи з OddsPapi для матчів, що пройшли відбір")
        p__.add_argument("--oddspapi-books", default=OP_BOOKS, dest="oddspapi_books", help="контори через кому, за порядком переваги")
        p__.add_argument("--oddspapi-max", type=int, default=OP_MAX, dest="oddspapi_max", help="стеля запитів на кефи за один запуск")
        p__.add_argument("--oddspapi-month-cap", type=int, default=OP_MONTH_CAP, dest="oddspapi_month_cap", help="стеля запитів на місяць (безкоштовний ключ: 250)")
    co = sub.add_parser("core", help="Core Engine по збереженому розкладу")
    co.add_argument("file", nargs="?", help="JSON розкладу; за замовчуванням schedule.json від останнього auto")
    co.add_argument("--odds", help="CSV з кефами: p1,p2,odds1,odds2,u13.5,...,u18.5"); co.add_argument("--bankroll", type=float)
    co.add_argument("--min-share", type=float, default=CORE_MIN_SHARE, dest="min_share"); co.add_argument("--min-score", type=float, default=CORE_MIN_SCORE, dest="min_score")
    co.add_argument("--cards", type=int, default=3); co.add_argument("--show-unknown", type=int, default=10, dest="show_unknown")
    co.add_argument("--tax", type=float, default=DEFAULT_TAX); co.add_argument("--no-log", action="store_true", dest="no_log")
    co.add_argument("--oddspapi", action="store_true"); co.add_argument("--oddspapi-books", default=OP_BOOKS, dest="oddspapi_books")
    co.add_argument("--oddspapi-max", type=int, default=OP_MAX, dest="oddspapi_max")
    co.add_argument("--oddspapi-month-cap", type=int, default=OP_MONTH_CAP, dest="oddspapi_month_cap")
    ot = sub.add_parser("odds-test", help="перевірка ключа OddsPapi"); ot.add_argument("--oddspapi-books", default=OP_BOOKS, dest="oddspapi_books")
    ot.add_argument("--oddspapi-month-cap", type=int, default=OP_MONTH_CAP, dest="oddspapi_month_cap")
    rc = sub.add_parser("recheck", help="ще раз запитати кефи для кандидатів, що скоро стартують (для cron щогодини)")
    rc.add_argument("--hours", type=float, default=3.0, help="перевіряти матчі, що стартують у найближчі N годин")
    rc.add_argument("--oddspapi-books", default=OP_BOOKS, dest="oddspapi_books"); rc.add_argument("--oddspapi-max", type=int, default=6, dest="oddspapi_max")
    rc.add_argument("--oddspapi-month-cap", type=int, default=OP_MONTH_CAP, dest="oddspapi_month_cap")
    rc.add_argument("--bankroll", type=float); rc.add_argument("--tax", type=float, default=DEFAULT_TAX)
    rc.add_argument("--min-share", type=float, default=CORE_MIN_SHARE, dest="min_share"); rc.add_argument("--min-score", type=float, default=CORE_MIN_SCORE, dest="min_score")
    rc.add_argument("--telegram", action="store_true", help="надіслати знайдені ставки в Telegram")
    cd = sub.add_parser("card", help="картка одного матчу за методологією")
    cd.add_argument("--oddspapi", action="store_true"); cd.add_argument("--oddspapi-books", default=OP_BOOKS, dest="oddspapi_books")
    cd.add_argument("--oddspapi-max", type=int, default=OP_MAX, dest="oddspapi_max")
    cd.add_argument("--oddspapi-month-cap", type=int, default=OP_MONTH_CAP, dest="oddspapi_month_cap")
    cd.add_argument("p1"); cd.add_argument("p2"); cd.add_argument("--surface", default=""); cd.add_argument("--date", default="", help="день матчу РРРР-ММ-ДД (за замовч. сьогодні)")
    cd.add_argument("--qual", action="store_true", help="матч кваліфікації"); cd.add_argument("--tournament", default="", help="назва турніру, напр. \"W15 Antalya\": рівень W15…W100 модель враховує")
    cd.add_argument("--odds1", type=float, help="кеф на перемогу першої"); cd.add_argument("--odds2", type=float, help="кеф на перемогу другої")
    cd.add_argument("--lines", default="", help='тотали менше: "15.5=2.11 14.5=1.90"'); cd.add_argument("--hcp", default="", help='фора фаворитки по геймах: "8.5=2.11 9.5=1.90"')
    cd.add_argument("--s1", default="", help='точний рахунок 1-го сету: "6-0=2.66"')
    cd.add_argument("--results1", help="матчі першої, яких немає в базі: '1-6 2-6 / 6-4 3-6 2-6' (з її боку, від старих до нових)"); cd.add_argument("--results2")
    cd.add_argument("--bankroll", type=float); cd.add_argument("--tax", type=float, default=DEFAULT_TAX)
    cd.add_argument("--min-share", type=float, default=CORE_MIN_SHARE, dest="min_share"); cd.add_argument("--min-score", type=float, default=CORE_MIN_SCORE, dest="min_score")
    cd.add_argument("--no-log", action="store_true", dest="no_log")
    cd.add_argument("--quote", action="append", help='кефи однієї контори (повторюється): "betclic 16.5=2.02 h8.5=1.90 tax=0.06"; контори: superbet, efortuna, betclic')
    bc = sub.add_parser("backtest-core", help="перевірка гіпотези Core Engine на історії")
    bc.add_argument("--tune-from", type=int, dest="tune_from", help="початок відрізка для підбору порогів, YYYYMMDD"); bc.add_argument("--eval-from", type=int, dest="eval_from", help="початок незалежного тесту, YYYYMMDD")
    bc.add_argument("--min-share", type=float, default=CORE_MIN_SHARE, dest="min_share"); bc.add_argument("--min-score", type=float, default=CORE_MIN_SCORE, dest="min_score")
    bc.add_argument("--tax", type=float, default=DEFAULT_TAX)
    prv = sub.add_parser("pred-review", help="прогнози з predictions.csv проти факту: за день (учора) і накопичена калібровка")
    prv.add_argument("--day", help="РРРР-ММ-ДД, за замовч. учора"); prv.add_argument("--all", action="store_true", help="усі матчі, не лише кандидати")
    prv.add_argument("--telegram", action="store_true")
    crv = sub.add_parser("core-review", help="прогноз проти факту за журналом Core Engine"); crv.add_argument("--tax", type=float, default=DEFAULT_TAX)
    au.add_argument("--telegram", action="store_true", help="надіслати відбір (або причину збою) в Telegram")
    co.add_argument("--telegram", action="store_true", help="надіслати відбір у Telegram")
    ps = sub.add_parser("pos", help="записати реальну позицію: тотал, фора або рахунок 1-го сету")
    ps.add_argument("p1"); ps.add_argument("p2")
    ps.add_argument("--market", required=True, help="u15.5 = тотал менше 15.5; h8.5 = фора фаворитки −8.5; s6-0 = 1-й сет 6:0")
    ps.add_argument("--odds", type=float, required=True); ps.add_argument("--stake", type=float, required=True)
    ps.add_argument("--date", default="", help="день матчу РРРР-ММ-ДД (за замовч. сьогодні; ? = невідомо)")
    ps.add_argument("--surface", default=""); ps.add_argument("--qual", action="store_true"); ps.add_argument("--tournament", default="")
    ps.add_argument("--book", default="PZBuk"); ps.add_argument("--tax", type=float, default=DEFAULT_TAX); ps.add_argument("--bankroll", type=float)
    ps.add_argument("--result", choices=["W", "L", "V", "w", "l", "v"], help="якщо позиція вже розрахована"); ps.add_argument("--payout", type=float, help="фактична виплата з купона")
    ps.add_argument("--note", default=""); ps.add_argument("--results1"); ps.add_argument("--results2")
    prs = sub.add_parser("pos-result", help="закрити позицію за фактом матчу")
    prs.add_argument("id", nargs="?", type=int); prs.add_argument("--auto", action="store_true", help="розрахувати всі відкриті за результатами з бази")
    prs.add_argument("--total", type=float, help="усього геймів у матчі"); prs.add_argument("--margin", type=float, help="на скільки геймів фаворитка виграла (мінус, якщо програла)")
    prs.add_argument("--set1", help="рахунок 1-го сету з боку фаворитки, напр. 6-1")
    prs.add_argument("--won", action="store_true"); prs.add_argument("--lost", action="store_true"); prs.add_argument("--void", action="store_true")
    prs.add_argument("--payout", type=float, help="фактична виплата з купона"); prs.add_argument("--close", type=float, help="кеф закриття (для CLV)")
    prv = sub.add_parser("pos-review", help="підсумок позицій: гроші, точність моделі, ризик"); prv.add_argument("--bankroll", type=float)
    tg = sub.add_parser("tg-test", help="перевірити Telegram"); tg.add_argument("--find-chat", action="store_true", dest="find_chat")
    def analyze_args(an):
        an.add_argument("p1"); an.add_argument("p2"); an.add_argument("--surface", default=""); an.add_argument("--date", default="", help="день матчу РРРР-ММ-ДД (за замовч. сьогодні)")
        an.add_argument("--qual", action="store_true"); an.add_argument("--odds1", type=float); an.add_argument("--odds2", type=float)
        an.add_argument("--lines", default="", help='тотали менше: "15.5=2.11 16=1.80"'); an.add_argument("--hcp", default="", help='фора фаворитки: "8.5=2.11"')
        an.add_argument("--over", default="", help='кефи на «більше» для тих самих ліній: "15.5=1.65": дає ринкову ймовірність без маржі (інформація)')
        an.add_argument("--s1", default="", help='рахунок 1-го сету: "6-0=2.66"'); an.add_argument("--bankroll", type=float); an.add_argument("--tax", type=float, default=DEFAULT_TAX)
        an.add_argument("--odds-age-min", type=float, dest="odds_age_min", help="скільки хвилин тому отримано кефи (без цього ставка заборонена)")
        an.add_argument("--dq-strict", action="store_true", dest="dq_strict", help="CAUTION за якістю даних теж забороняє ставку (за замовч. лише INSUFFICIENT_DATA)")
        an.add_argument("--start", help="початок матчу UTC, 2026-11-14T09:00:00: після старту ставка заборонена"); an.add_argument("--json", action="store_true")
        an.add_argument("--level", type=int, choices=[15, 25, 35, 40, 50, 60, 75, 80, 100], help="категорія турніру (W15…W100); без неї застосовується поправка найгіршого випадку")
    an_ = sub.add_parser("analyze", help="аналітичне заключення по матчу без ставок: перевага, достовірність, умови відмови")
    analyze_args(an_)
    an_.add_argument("--quote", action="append", help='кефи однієї контори (повторюється): "betclic 16.5=2.02 h8.5=1.90 tax=0.06"; контори: superbet, efortuna, betclic')
    cs = sub.add_parser("comp-start", help="Competition Mode: розпочати змагання (правила фіксуються назавжди)")
    cs.add_argument("--bankroll", type=float, required=True); cs.add_argument("--book", default="superbet.pl", help="слаг контори як у джерелі кефів (OddsPapi: superbet.pl); за ним зв'язуються закриття й CLV"); cs.add_argument("--tax", type=float, default=DEFAULT_TAX)
    cs.add_argument("--push-refund", choices=["after_tax", "full"], default="after_tax", dest="push_refund", help="повернення на цілій лінії: ставка після податку (обережно) або уся ставка")
    cs.add_argument("--name", default="ITF Challenge"); cs.add_argument("--from", dest="date_from", default=""); cs.add_argument("--to", dest="date_to", default="")
    cdc = sub.add_parser("comp-decide", help="аналіз + ризик-контроль + фіксація прогнозу в журналі змагання (до матчу)")
    analyze_args(cdc)
    cdc.add_argument("--model", default="itfbot"); cdc.add_argument("--dry", action="store_true", help="лише показати, нічого не записувати")
    cdc.add_argument("--allow-manual-odds", action="store_true", dest="allow_manual_odds", help="ДІАГНОСТИКА: дозволити ручний кеф; запис без ставки й поза статистикою Paper Trading (типово без кефа Superbet з книги рішення пропускається)")
    cdc.add_argument("--require-book-odds", action="store_true", dest="require_book_odds", help="(тепер типова поведінка; лишено для сумісності) записувати лише якщо кеф однозначно є в книзі кефів (інакше не записується)")
    cdc.add_argument("--draw", choices=["main", "qualifying", "unknown"], default="unknown", help="клас сітки: у журнал Paper Trading потрапляє лише main (ти підтверджуєш, що це основна сітка ITF Women)")
    cad = sub.add_parser("comp-add", help="прогноз іншої моделі (суперника) у тому самому журналі")
    cad.add_argument("--draw", choices=["main", "qualifying", "unknown"], default="unknown", help="клас сітки: лише main потрапляє в журнал")
    cad.add_argument("--allow-manual-odds", action="store_true", dest="allow_manual_odds", help="ДІАГНОСТИКА: кеф сторонньої моделі вводиться вручну і не є котируванням Superbet; запис без ставки, поза статистикою (без прапорця comp-add відмовляє)")
    cad.add_argument("p1"); cad.add_argument("p2"); cad.add_argument("--model", required=True); cad.add_argument("--market", required=True, help="u16.5 / h8.5 / s6-0")
    cad.add_argument("--p", type=float, required=True, help="імовірність виграшу ставки"); cad.add_argument("--push", type=float, default=0.0)
    cad.add_argument("--odds", type=float, required=True); cad.add_argument("--odds-age-min", type=float, dest="odds_age_min")
    cad.add_argument("--start", required=True, help="початок матчу UTC 2026-11-14T09:00:00"); cad.add_argument("--stake", type=float, default=0.0)
    cad.add_argument("--fav", help="для форі і рахунку сету: гравчиня, з боку якої ринок"); cad.add_argument("--dry", action="store_true")
    cst = sub.add_parser("comp-settle", help="розрахувати прогнози: --auto з бази або вручну за номером")
    cst.add_argument("seq", nargs="?", type=int); cst.add_argument("--auto", action="store_true"); cst.add_argument("--total", type=float)
    cst.add_argument("--margin", type=float); cst.add_argument("--set1"); cst.add_argument("--void", action="store_true"); cst.add_argument("--close", type=float, help="кеф закриття (для CLV)")
    pf = sub.add_parser("preflight", help="готовність до живих матчів: ключі (лише наявність), база, модель, журнали; нічого не імітує")
    pf.add_argument("--probe-odds", action="store_true", dest="probe_odds"); pf.add_argument("--probe-tg", action="store_true", dest="probe_tg")
    wf = sub.add_parser("walkforward", help="walk-forward перевірка моделі: фолди, конфігурації, Brier/log loss/ECE з довірчими інтервалами (production не змінює)")
    wf.add_argument("--data-dir", dest="data_dir"); wf.add_argument("--start", type=int, default=20220101); wf.add_argument("--end", type=int, default=20260701)
    wf.add_argument("--step-months", type=int, default=6, dest="step_months"); wf.add_argument("--with-tour", action="store_true", dest="with_tour"); wf.add_argument("--out"); wf.add_argument("--identity-log", dest="identity_log", help="застосувати реєстр ідентичностей з цього журналу (за замовч. з кореня проєкту, якщо є; 'none' = вимкнути)")
    da = sub.add_parser("data-audit", help="аудит історичної бази: повнота, дублікати, ідентифікація, часові мітки (нічого не змінює)")
    da.add_argument("--data-dir", dest="data_dir"); da.add_argument("--out"); da.add_argument("--identity-log", dest="identity_log", help="показати стан ПІСЛЯ застосування реєстру ідентичностей")
    ds = sub.add_parser("data-snapshot", help="знімок data/ з контрольними сумами"); ds.add_argument("--note", default="")
    dr = sub.add_parser("data-rollback", help="без аргументів: список знімків; з назвою і --yes: відкат (поточний стан зберігається)")
    dr.add_argument("name", nargs="?"); dr.add_argument("--yes", action="store_true"); dr.add_argument("--permit", help="ID одноразового дозволу (qa-permit) під час експерименту контуру A")
    di = sub.add_parser("data-import", help="поетапне додавання CSV з іншої папки: за замовч. лише звіт; --apply робить знімок і додає")
    di.add_argument("src"); di.add_argument("--permit", help="ID одноразового дозволу (qa-permit) під час експерименту контуру A"); di.add_argument("--apply", action="store_true"); di.add_argument("--source", help="назва джерела (обов'язкова для --apply)"); di.add_argument("--license", help="ліцензія джерела (обов'язкова для --apply)"); di.add_argument("--url"); di.add_argument("--force", action="store_true", help="дозволити заміну, що втрачає рядки")
    ol = sub.add_parser("odds-log", help="записати спостереження кефа в книгу кефів (initial/closing визначаються з рядів)")
    ol.add_argument("p1"); ol.add_argument("p2"); ol.add_argument("--book", required=True); ol.add_argument("--market", required=True, help="ML | u16.5 | h8.5 | s6-0")
    ol.add_argument("--sel", default="p1", help="для ML: p1 або p2"); ol.add_argument("--odds", type=float, required=True); ol.add_argument("--day", default="")
    ol.add_argument("--start", help="початок матчу UTC 2026-11-14T09:00:00 (потрібен для достовірного закриття)"); ol.add_argument("--age-min", type=float, dest="age_min", help="кефу стільки хвилин")
    oi = sub.add_parser("odds-import", help="перенести спостереження з odds_oddspapi.csv у книгу кефів (ідемпотентно)"); oi.add_argument("file", nargs="?")
    sub.add_parser("odds-report", help="книга кефів: ряди, рух, перевірка коректності, CLV")
    rp = sub.add_parser("report", help="єдиний звіт: повнота даних, walk-forward, CLV, ROI з інтервалами, просадка, проблеми")
    rp.add_argument("--wf-json", dest="wf_json"); rp.add_argument("--data-dir", dest="data_dir"); rp.add_argument("--out")
    def _idargs(p, data=True):
        p.add_argument("--log", help="шлях до identity_log.jsonl (за замовч. у корені проєкту)"); p.add_argument("--cand", help="файл кандидатів (за замовч. identity_candidates.json)")
        p.add_argument("--permit", help="ID одноразового дозволу (qa-permit) під час експерименту контуру A")
        if data:
            p.add_argument("--data-dir", dest="data_dir")
        return p
    s_ = _idargs(sub.add_parser("identity-scan", help="кандидати на злиття/розділення гравчинь з балами й поясненнями (нічого не змінює)")); s_.add_argument("--limit", type=int, default=12)
    s_ = _idargs(sub.add_parser("identity-apply", help="записати рішення високої впевненості (merge) і явних тезок (split) у журнал ідентичностей")); s_.add_argument("--yes", action="store_true")
    s_ = _idargs(sub.add_parser("identity-confirm", help="підтвердити злиття пари ID вручну"), False); s_.add_argument("id1"); s_.add_argument("id2"); s_.add_argument("--force", action="store_true")
    s_ = _idargs(sub.add_parser("identity-reject", help="позначити пару ID як різних гравчинь"), False); s_.add_argument("id1"); s_.add_argument("id2")
    s_ = _idargs(sub.add_parser("identity-undo", help="скасувати рішення за номером запису"), False); s_.add_argument("seq", type=int)
    s_ = _idargs(sub.add_parser("identity-status", help="журнал, активні рішення, очікують підтвердження, конфлікти")); s_.add_argument("--limit", type=int, default=15)
    s_ = _idargs(sub.add_parser("identity-compare", help="до/після: гравчині, злиті профілі, розподіл за кількістю матчів")); s_.add_argument("--out")
    s_ = _idargs(sub.add_parser("identity-export", help="таблиці canonical_players.csv і player_aliases.csv")); s_.add_argument("out")
    s_ = sub.add_parser("identity-wfdiff", help="порівняти два JSON walkforward (до/після виправлення ідентичностей)"); s_.add_argument("before"); s_.add_argument("after")
    gr = sub.add_parser("gap-research", help="чому модель завищує слабку малознайому: залежність зсуву від повноти історії + експеримент із вилученням даних")
    gr.add_argument("--data-dir", dest="data_dir"); gr.add_argument("--identity-log", dest="identity_log"); gr.add_argument("--out")
    gr.add_argument("--start", type=int, default=20220101); gr.add_argument("--end", type=int, default=20260701); gr.add_argument("--no-intervention", action="store_true", dest="no_intervention")
    dc = sub.add_parser("data-coverage", help="повнота ITF: основна сітка/кваліфікація за роками, рівнями, країнами; гравчині з пробілами")
    dc.add_argument("--data-dir", dest="data_dir"); dc.add_argument("--identity-log", dest="identity_log"); dc.add_argument("--year", type=int, default=2026); dc.add_argument("--month", type=int, default=6)
    dw = sub.add_parser("dq-walkforward", help="walk-forward Data-Aware Decision Engine: варіанти фільтрації, контролі, групи за статусом")
    dw.add_argument("--data-dir", dest="data_dir"); dw.add_argument("--identity-log", dest="identity_log"); dw.add_argument("--out")
    dw.add_argument("--start", type=int, default=20220101); dw.add_argument("--end", type=int, default=20260701)
    dqs = sub.add_parser("data-quality", help="покриття бази за місяцями й оцінка історії гравчинь (Data-Aware Engine; потрібен dq.json від build)")
    dqs.add_argument("--player", action="append"); dqs.add_argument("--date", default="", help="РРРРММДД, за замовч. кінець бази")
    sub.add_parser("comp-report", help="ROI, Yield, Brier, просадка, за ринками, порівняння моделей")
    cv = sub.add_parser("comp-verify", help="перевірити цілісність журналу змагання (ланцюг хешів і якорі)")
    cv.add_argument("--anchors", action="append", help="файл із рядками ITF-ANCHOR, скопійованими ПОЗА машиною (можна кілька)")
    oh = sub.add_parser("odds-hist-import", help="закриття з безкоштовного /v4/historical-odds у книгу кефів (лише передматчеві записи; без --fetch нічого не запитує)")
    oh.add_argument("--fixture", action="append", help="fixtureId (за замовчуванням: завершені матчі змагання)"); oh.add_argument("--file", help="збережена відповідь historical-odds (потребує рівно одного --fixture)")
    oh.add_argument("--fetch", action="store_true", help="звернутись до API (безкоштовний ендпоінт, потрібен ключ)"); oh.add_argument("--dry", action="store_true")
    oh.add_argument("--books", help="контори через кому (за замовч. superbet.pl,pinnacle)"); oh.add_argument("--lines", help="лінії «менше» через кому (за замовч.: з прогнозів змагання)")
    la = sub.add_parser("ledger-anchor", help="зовнішній якір головного хеша журналів: рядок для копіювання ПОЗА машину, опційно Telegram/RFC 3161")
    la.add_argument("--ledger", action="append", help="competition | odds_book | identity | provenance (за замовч. усі наявні)"); la.add_argument("--telegram", action="store_true")
    la.add_argument("--tsa", help="URL безкоштовної служби часу RFC 3161 (надсилається лише SHA-256), напр. https://freetsa.org/tsr")
    lv = sub.add_parser("ledger-verify", help="перевірка журналів: ланцюг, відрізаний хвіст, переписана історія (проти локальних і зовнішніх якорів)")
    lv.add_argument("--anchors", action="append", help="файл із рядками ITF-ANCHOR (можна вставити будь-який текст, рядки знаходяться за форматом)")
    b5c = sub.add_parser("b5-collect", help="B5 (діагностика): розклад OddsPapi -> прогнози до старту -> кефи Superbet у b5_log.jsonl (не Paper Trading)")
    b5c.add_argument("--horizon-h", dest="horizon_h", type=float, default=30.0, help="матчі з плановим стартом у найближчі N год")
    b5c.add_argument("--max-odds", dest="max_odds", type=int, default=6, help="стеля платних запитів кефів за запуск")
    b5c.add_argument("--no-odds", dest="no_odds", action="store_true"); b5c.add_argument("--fixtures-file", dest="fixtures_file", help="збережений розклад замість запиту")
    b5s = sub.add_parser("b5-settle", help="B5: факти завершених матчів (база, OddsPapi /v4/scores для WTA або вручну)")
    b5s.add_argument("--base", action="store_true", help="шукати факт у data/ (після штатного оновлення бази)")
    b5s.add_argument("--oddspapi", action="store_true", help="/v4/scores (1 запит квоти на матч; ITF Women фактів не має)")
    b5s.add_argument("--include-itf", dest="include_itf", action="store_true"); b5s.add_argument("--max", type=int, default=10)
    b5s.add_argument("--pred"); b5s.add_argument("--score"); b5s.add_argument("--winner"); b5s.add_argument("--ret", action="store_true")
    b5s.add_argument("--void", action="store_true"); b5s.add_argument("--note"); b5s.add_argument("--fix", action="store_true", help="виправлення вже записаного факту (окремим записом)")
    b5l = sub.add_parser("b5-clv", help="B5: закриття Superbet/Pinnacle з безкоштовного /v4/historical-odds (лише з --fetch)")
    b5l.add_argument("--fetch", action="store_true"); b5l.add_argument("--max", type=int, default=10)
    b5r = sub.add_parser("b5-report", help="B5: accuracy, Brier, log loss, калібровка, за турнірами/DQ, ROI стратегії, CLV")
    b5r.add_argument("--json")
    sub.add_parser("b5-verify", help="B5: цілісність журналу і сирих відповідей")
    # ---- контур A: стан експерименту і захист входів (expguard.py; план §3.10) ----
    sub.add_parser("qa-status", help="контур A: стан експерименту (журнал b5a_log.jsonl, кеш, маркер, якорі) і звірка входів")
    qs = sub.add_parser("qa-start", help="контур A: запуск експерименту (лише після хешування протоколу й окремого рішення власника)")
    qs.add_argument("--t0", required=True, help="понеділок 00:00:00 UTC, напр. 2026-12-07T00:00:00Z"); qs.add_argument("--protocol-sha256", dest="protocol_sha256", required=True)
    qs.add_argument("--reason", required=True); qs.add_argument("--after-loss", dest="after_loss", action="store_true")
    qp = sub.add_parser("qa-stop", help="контур A: зупинка експерименту"); qp.add_argument("--reason", required=True)
    qm = sub.add_parser("qa-permit", help="контур A: одноразовий дозвіл на зміну захищеного входу")
    qm.add_argument("--action", required=True, choices=["download", "data-rollback", "data-import", "identity-apply", "identity-confirm", "identity-reject", "identity-undo", "alias"])
    qm.add_argument("--reason", required=True); qm.add_argument("--hours", type=float, default=24.0)
    qk = sub.add_parser("qa-ack", help="контур A: визнати невизнані зміни входів (межа сегмента)"); qk.add_argument("--reason", required=True)
    qr = sub.add_parser("qa-recover", help="контур A: відновлення після збою (обірваний запис, втрачений кеш/маркер)")
    qr.add_argument("--reason", required=True); qr.add_argument("--abandon", action="store_true", help="журнал втрачено: позначити експеримент втраченим")
    # ---- контур A: збирання прогнозів, факти, перевірка (tracka.py; план §3.8) ----
    qc = sub.add_parser("qa-collect", help="контур A: прогнози основної моделі (реєстр) і тіні M0 до старту; розклад /v4/fixtures (платний, з обліком квоти)")
    qc.add_argument("--horizon", type=float, default=30.0, help="годин уперед"); qc.add_argument("--fixtures", help="JSON розкладу замість запиту (відтворення)")
    sub.add_parser("qa-settle", help="контур A: факти K4 з data/ (лише файли маніфесту запуску), повторна звірка зафіксованих фактів")
    sub.add_parser("qa-verify", help="контур A: ланцюг журналу і registered_at < запис прогнозу < старт")
    qcl = sub.add_parser("qa-close", help="контур A: закриття Pinnacle з безкоштовного /v4/historical-odds (каталог ринків лише для читання), довідка")
    qcl.add_argument("--max", type=int, default=10)
    qo = sub.add_parser("qa-offline", help="контур A: M1cut проти M0 без витоку на спільній вибірці (лише моделі з реєстру), описово")
    qo.add_argument("--models", default="M0,M1cut"); qo.add_argument("--from", required=True, dest="from"); qo.add_argument("--to", required=True)
    qo.add_argument("--out")
    qrp = sub.add_parser("qa-report", help="контур A: звіт якості за правилами §3.9 (interim / final12 / ext24 / ext36), відтворюваний JSON §4.2a")
    qrp.add_argument("--look", default="interim", choices=["interim", "final12", "ext24", "ext36"]); qrp.add_argument("--out")
    qrp.add_argument("--anchors", help="файл зовнішніх якорів (обов'язковий для final12/ext24/ext36)"); qrp.add_argument("--verify", help="перерахувати збережений JSON і порівняти побайтно")
    # ---- контур A: реєстр версій моделі і заморожування (modelreg.py; план §3.2, §3.4) ----
    mr = sub.add_parser("model-register", help="контур A: зареєструвати наявні model.json + dq.json (M0: блок походження §3.2)")
    mr.add_argument("--label", required=True); mr.add_argument("--model"); mr.add_argument("--dq"); mr.add_argument("--reason")
    mb = sub.add_parser("model-build", help="контур A: версія моделі зі знімка data/ у models/ (model.json не змінюється)")
    mb.add_argument("--weekly", action="store_true", help="щотижнева версія (відсічка = момент збірки; без --until)")
    mb.add_argument("--until", help="ретроспективна версія: перший заборонений день РРРР-ММ-ДД (класи §3.3)")
    mb.add_argument("--label"); mb.add_argument("--permit-ref", dest="permit_ref", help="посилання на дозвіл при зміні наявних файлів")
    mb.add_argument("--tendency-k", type=float, default=64.0, dest="tendency_k"); mb.add_argument("--shift-scale", type=float, default=0.75, dest="shift_scale")
    mv = sub.add_parser("model-verify", help="контур A: перевірка реєстру, файлів версій, сиріт, заморожування; --rebuild L — перебудова")
    mv.add_argument("--rebuild", help="мітка версії для rebuild_check")
    mz = sub.add_parser("model-freeze", help="контур A: заморожування робочої моделі (RA4: не вмикати без рішення власника)")
    mz.add_argument("--on", help="мітка зареєстрованої версії, що збігається з model.json/dq.json"); mz.add_argument("--off", action="store_true")
    mz.add_argument("--reason")
    sub.add_parser("model-list", help="контур A: версії моделі в реєстрі")
    a = ap.parse_args()
    from . import anchor as _anchor, expguard as G
    _anchor._SENDER[0] = _tg_lines             # якір — нижній шар; Telegram підключає cli
    for _k in ("out", "json", "cand"):          # M5: вихідний файл будь-якої команди не може бути захищеним входом чи файлом стану
        if isinstance(getattr(a, _k, None), str):
            G.check_out_path(getattr(a, _k), "--" + _k)
    {"qa-status": lambda: G.run_guarded(lambda: G.qa_status_cmd(a)), "qa-start": lambda: G.run_guarded(lambda: G.qa_start_cmd(a)),
     "qa-stop": lambda: G.run_guarded(lambda: G.qa_stop_cmd(a)), "qa-permit": lambda: G.run_guarded(lambda: G.qa_permit_cmd(a)),
     "qa-ack": lambda: G.run_guarded(lambda: G.qa_ack_cmd(a)), "qa-recover": lambda: G.run_guarded(lambda: G.qa_recover_cmd(a)),
     "qa-collect": lambda: _ta()._run(lambda: _ta().qa_collect_cmd(a)), "qa-settle": lambda: _ta()._run(lambda: _ta().qa_settle_cmd(a)),
     "qa-verify": lambda: _ta()._run(lambda: _ta().qa_verify_cmd(a)), "qa-report": lambda: _ta()._run(lambda: _ql().qa_report_cmd(a)), "qa-close": lambda: _ta()._run(lambda: _ta().qa_close_cmd(a)), "qa-offline": lambda: _ta()._run(lambda: _off().qa_offline_cmd(a)),
     "model-register": lambda: _mr().model_register_cmd(a), "model-build": lambda: _mr().model_build_cmd(a),
     "model-verify": lambda: _mr().model_verify_cmd(a), "model-freeze": lambda: _mr().model_freeze_cmd(a), "model-list": lambda: _mr().model_list_cmd(a),
     "b5-collect": lambda: b5_collect_cmd(a), "b5-settle": lambda: b5_settle_cmd(a), "b5-clv": lambda: b5_clv_cmd(a), "b5-report": lambda: b5_report_cmd(a), "b5-verify": lambda: b5_verify_cmd(a),
     "download": lambda: _guarded("download", a, lambda: download(range(a.from_year, a.to_year + 1))), "build": lambda: _build_cmd(a), "simulate": lambda: simulate_cmd(a), "tune": lambda: tune_cmd(a),
     "backtest": lambda: backtest(a.test_fraction), "backtest-totals": lambda: backtest_totals(a.test_fraction),
     "find": lambda: find(a.query), 
     "alias": lambda: _guarded("alias", a, lambda: alias_cmd(a)), "import-flashscore": lambda: import_flashscore_cmd(a), "auto": lambda: auto_cmd(a), "core": lambda: core_cmd(a), "card": lambda: card_cmd(a), "backtest-core": lambda: backtest_core_cmd(a), "core-review": lambda: core_review_cmd(a), "pred-review": lambda: pred_review_cmd(a),
     "odds-test": lambda: odds_test_cmd(a), "recheck": lambda: recheck_cmd(a), "backfill": lambda: backfill_cmd(a), "fill": lambda: fill_cmd(a), "cito": lambda: cito_cmd(a), "pos": lambda: pos_cmd(a), "pos-result": lambda: pos_result_cmd(a), "pos-review": lambda: pos_review_cmd(a), "tg-test": lambda: tg_test_cmd(a), "analyze": lambda: analyze_cmd(a),
     "comp-start": lambda: comp_start_cmd(a), "comp-decide": lambda: comp_decide_cmd(a), "comp-add": lambda: comp_add_cmd(a), "comp-settle": lambda: comp_settle_cmd(a),
     "comp-report": lambda: comp_report_cmd(a), "data-quality": lambda: dq_status_cmd(a), "dq-walkforward": lambda: dq_walkforward_cmd(a), "gap-research": lambda: gap_research_cmd(a), "data-coverage": lambda: data_coverage_cmd(a), "identity-scan": lambda: identity_scan_cmd(a), "identity-apply": lambda: _guarded("identity-apply", a, lambda: identity_apply_cmd(a)), "identity-confirm": lambda: _guarded("identity-confirm", a, lambda: identity_confirm_cmd(a)), "identity-reject": lambda: _guarded("identity-reject", a, lambda: identity_reject_cmd(a)), "identity-undo": lambda: _guarded("identity-undo", a, lambda: identity_undo_cmd(a)), "identity-status": lambda: identity_status_cmd(a), "identity-compare": lambda: identity_compare_cmd(a), "identity-export": lambda: identity_export_cmd(a), "identity-wfdiff": lambda: identity_wfdiff_cmd(a), "report": lambda: report_cmd(a), "odds-log": lambda: odds_log_cmd(a), "odds-import": lambda: odds_import_cmd(a), "odds-report": lambda: odds_report_cmd(a), "data-audit": lambda: data_audit_cmd(a), "data-snapshot": lambda: data_snapshot_cmd(a), "data-rollback": lambda: _guarded("data-rollback", a, lambda: data_rollback_cmd(a)), "data-import": lambda: _guarded("data-import", a, lambda: data_import_cmd(a)), "walkforward": lambda: walkforward_cmd(a), "preflight": lambda: preflight_cmd(a), "comp-verify": lambda: comp_verify_cmd(a), "odds-hist-import": lambda: odds_hist_import_cmd(a), "ledger-anchor": lambda: anchor_cmd(a), "ledger-verify": lambda: ledger_verify_cmd(a)}[a.cmd]()


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except OSError:
            pass
        sys.exit(1)
