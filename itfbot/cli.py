"""
ITF value bot (тільки stdlib, Python 3.12+). Бот НЕ робить ставок: тільки оцінює. Архітектура — spec.md.

ЩОДЕННА РОБОТА (методологія "сильна проти слабкої", жіночі ITF, тотал геймів «менше»):
  auto          - ЩОДЕННА КОМАНДА: результати -> огляд учорашніх прогнозів -> розклад -> прогнози на сьогодні/завтра:
                  найімовірніші результати ринків і «головний вибір» (P ≥ 70 %, з поправкою calibration) у чаті без кефів;
                  у консолі «менше» 13.5–18.5 з мінімальним кефом «від» для кожної лінії; --telegram надсилає чат-повідомлення.
                  Без коштів на Apify результати пропускаються, а розклад береться з OddsPapi (--schedule-source oddspapi — одразу)
                  --research: два проходи з добором даних про гравчинь пар вище середнього (research.csv)
                  --prepare: ранок, крок 1 — без прогнозів: пари «сильна — слабка» й обидві гравчині -> research.csv
                  і Telegram, щоб дозаповнити матчі вручну (research_add.csv, research_add_junior.csv)
  forecast      - ранок, крок 2: ручні матчі з research_add*.csv -> build за потреби -> прогнози по schedule.json
  pred-review   - огляд прогнозів (predictions.csv) проти факту: за день (учора) і накопичена калібровка
  core          - те саме по вже збереженому розкладу (schedule.json), без Apify; --odds файл.csv для кефів пачкою
  card          - картка одного матчу: профілі, PSR, оцінка по 10 категоріях, прогноз з поправкою; --quote — кефи кількох контор
  analyze       - заключення по матчу без ставок: ймовірності, ринок без маржі, EV з похибкою, мінімальний кеф, умови відмови
  recheck       - ще раз запитати кефи кандидатів, що стартують у найближчі години
  watch         - стежить за лайвом Betclic і повідомляє, щойно почався матч жіночого ITF (зокрема кваліфікація); --telegram
  research      - без мережі: пари вище середнього в розкладі й пробіли даних про гравчинь -> research.csv

ЖУРНАЛИ:
  core-review   - журнал відбору core_log.csv проти факту (відібрані й відхилені)
  pos           - записати РЕАЛЬНУ позицію (тотал, фора, 1-й сет): прогноз моделі фіксується, ризик на матч і день перевіряється
  pos-result    - закрити позицію за фактом (вручну або --auto з бази); pos-review - гроші, Brier, log loss, просадка, ризик

БАЗА Й МОДЕЛЬ:
  download      - качає жіночі файли архіву Jeff Sackmann (WTA/ITF) з дзеркала
  build         - Elo, PSR, профілі й розподіли геймів -> model.json і dq.json
  cito          - результати ITF Women з Cito API (безкоштовний ключ); auto робить це щодня, якщо є .cito_key
  fill          - свіжі матчі гравчинь-кандидаток (Apify, платно) разом з кефами на тотал; auto --fill-usd 1 робить це щодня
  import-flashscore - додати результати зі скрапера (з кваліфікацією) у базу
  research-add  - додати в базу матчі, внесені вручну (CSV); після цього потрібен build
  research-itf  - тексти сторінок гравчинь із сайту ITF (файли чи папка) -> рядки research_add.csv, без мережі
  find / alias  - знайти гравчиню за частиною імені / прив'язати написання з букмекера до імені в базі
  name-link     - рішення власника: «X — та сама гравчиня, що Y у базі» (або --other — інша); name_links.csv
  names-check   - пари транслітерацій серед жіночих імен бази з доказами (лише друк)
  data-quality  - покриття бази за місяцями й оцінка історії гравчинь

ПЕРЕВІРКИ:
  backtest-core - перевірка гіпотези на історії: навчання / підбір порогів / незалежний тест
  backtest-tails - Elo проти Glicko-2 на хвостах «сильна — маловідома», перекалібровка, LCB, ризик зняття
  backtest, backtest-totals, simulate, tune - walk-forward перевірки Elo і тоталів
  preflight     - готовність без мережі: ключі (лише наявність), база, модель, журнали, список неперевіреного
  odds-test, tg-test - перевірити ключ OddsPapi / Telegram

ПОДАТОК (PZBuk): 12% зі ставки, тобто виплата = ставка × 0.88 × кеф. За замовч. --tax 0.12.
Якщо виплата з одного купона понад 2 280 zł, з неї знімають ще 10%: Core Engine показує стелю ставки для кожного кефа.

Приклади:
  python3 itf_bot.py auto --telegram
  python3 itf_bot.py pred-review
  python3 itf_bot.py card "Blinkova" "Heddar" --surface Hard --lines "15.5=2.11 14.5=1.90"
  python3 itf_bot.py analyze "Blinkova" "Heddar" --lines "16.5=1.95" --over "16.5=1.85" --level 25
"""
import argparse, datetime, os, sys, time

from .analysis import analyze_cmd
from .books import finite, nonnegative, odds_value, positive, tax_rate
from .auto import auto_cmd, forecast_cmd
from .backtest_core import backtest_core_cmd
from .backtests import backtest, backtest_totals, simulate_cmd, tune_cmd
from .basic_cmds import find
from .config import CITO_RUN_CREDITS, CORE_MIN_SCORE, CORE_MIN_SHARE, DEFAULT_TAX, FILL_MIN_SHARE, FILL_STALE_DAYS, TENDENCY_K
from .config import STALE_START_S
from .core_cmds import card_cmd, core_cmd
from .data import download
from .dataquality import dq_status_cmd
from .integrations.apify import fill_cmd
from .integrations.cito import cito_cmd
from .integrations.flashscore import import_flashscore_cmd
from .integrations.oddspapi import OP_BOOKS, OP_MAX, OP_MONTH_CAP, odds_test_cmd, recheck_cmd
from .integrations.telegram import tg_test_cmd
from .itf_page import research_itf_cmd
from .journals.core_log import core_review_cmd
from .journals.positions import pos_cmd, pos_result_cmd, pos_review_cmd
from .journals.predictions import pred_review_cmd
from .model import build
from .names_check import name_link_cmd, names_check_cmd
from .players import alias_cmd
from .preflight import preflight_cmd
from .research import FRESH_DAYS, research_add_cmd, research_cmd
from .tails import backtest_tails_cmd
from .util import start_from, utf8_stdio
from .watch import watch_cmd


# ---------- спільні групи аргументів ----------
def _build_args(p):
    """Параметри перебудови моделі: ті самі значення в build, auto, cito, fill."""
    p.add_argument("--tendency-k", type=positive, default=64.0, dest="tendency_k")
    p.add_argument("--shift-scale", type=finite, default=0.75, dest="shift_scale")


def _oddspapi_args(p, max_default=OP_MAX, switch=True):
    if switch:
        p.add_argument("--oddspapi", action="store_true", help="підтягнути кефи з OddsPapi для матчів, що пройшли відбір")
    p.add_argument("--oddspapi-books", default=OP_BOOKS, dest="oddspapi_books", help="контори через кому, за порядком переваги")
    p.add_argument("--oddspapi-max", type=int, default=max_default, dest="oddspapi_max", help="стеля запитів на кефи за один запуск")
    p.add_argument("--oddspapi-month-cap", type=int, default=OP_MONTH_CAP, dest="oddspapi_month_cap",
                   help="стеля запитів на місяць (безкоштовний ключ: 250)")


def _threshold_args(p):
    p.add_argument("--min-share", type=finite, default=CORE_MIN_SHARE, dest="min_share")
    p.add_argument("--min-score", type=finite, default=CORE_MIN_SCORE, dest="min_score")


def _from_type(txt: str) -> float:
    try:
        ts = start_from(txt)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None
    if ts < time.time() - STALE_START_S:            # такі матчі бот і так не оцінює: межа нічого б не відсікла
        raise argparse.ArgumentTypeError(f"«{txt}» — понад {STALE_START_S // 3600} год тому; для «з 12:00» вкажи "
                                         "сьогоднішній час, для дати — РРРР-ММ-ДД")
    return ts


def _from_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument("--from", type=_from_type, dest="start_from", metavar="ЧАС",
                   help="оцінювати лише матчі з початком не раніше: now, 12:00 (сьогодні), 2026-12-10, «10.12 08:00»; "
                        "решта — у лічильнику «раніше --from», без журналів і Telegram")


def _money_args(p):
    p.add_argument("--bankroll", type=positive)
    p.add_argument("--tax", type=tax_rate, default=DEFAULT_TAX)


def _command(sub, name, fn, **kw):
    p = sub.add_parser(name, **kw)
    p.set_defaults(fn=fn)
    return p


# ---------- щоденні команди ----------
def _add_auto(sub):
    p = _command(sub, "auto", auto_cmd, help="сам тягне результати й розклад і дає прогнози на Under")
    p.add_argument("--days", nargs="+", default=["today", "tomorrow"])
    p.add_argument("--results-days", nargs="+", default=None, dest="results_days",
                   help="дні результатів (yesterday today last7days або дати); без нього — вчора й сьогодні, а якщо імпорт пропустив "
                        "день, то last7days")
    p.add_argument("--no-results", action="store_true", dest="no_results", help="не тягнути результати (дешевше, але база не оновиться)")
    p.add_argument("--no-cito", action="store_true", dest="no_cito", help="не брати результати з Cito API (за замовч. беруться, якщо є ключ .cito_key)")
    p.add_argument("--no-build", action="store_true", dest="no_build", help="не перебудовувати model.json після нових результатів")
    p.add_argument("--max-results", type=int, default=400, dest="max_results")
    p.add_argument("--schedule-source", choices=["apify", "oddspapi"], default="apify", dest="schedule_source",
                   help="apify = повний розклад Flashscore ($0.004 за матч; якщо Apify недоступний, сам переходить на OddsPapi); "
                        "oddspapi = 1 безкоштовний запит, але не всі турніри")
    p.add_argument("--fill-usd", type=nonnegative, default=0.0, dest="fill_usd",
                   help="підтягнути свіжі матчі гравчинь із пар з розривом, потім із застарілими даними, "
                        "не більше стільки $ за запуск (напр. 1.0); з --research добираються пробіли пар з першого проходу")
    p.add_argument("--fill-min-share", type=finite, dest="fill_min_share",
                   help="підтягувати лише пари, де фаворитці очікувано не менше цієї частки геймів "
                        f"(за замовч. {FILL_MIN_SHARE}); з --research не діє")
    p.add_argument("--fill-stale-days", type=int, dest="fill_stale_days",
                   help="на залишок бюджету fill: гравчині, чий останній матч у базі старший за стільки днів "
                        "або з < 10 матчами, з пар, що можуть стати кандидатами "
                        f"(за замовч. {FILL_STALE_DAYS}; 0 = вимкнути); з --research не діє")
    p.add_argument("--research", action="store_true",
                   help="два проходи: відбір пар вище середнього -> добір даних про їхніх гравчинь "
                        "(платно лише з --fill-usd) -> переоцінка; у журнали й Telegram іде тільки другий прохід, "
                        "незакриті пробіли -> research.csv")
    p.add_argument("--prepare", action="store_true",
                   help="ранок, крок 1: результати, огляд учорашнього, розклад, (з --fill-usd) добір — і список пар "
                        "«сильна — слабка» з обома гравчинями (research.csv, Telegram) БЕЗ прогнозів і журналів; "
                        "далі ручні матчі в research_add*.csv і команда forecast. Несумісний з --research і --oddspapi")
    _build_args(p)
    p.add_argument("--min-share", type=finite, default=0.64, dest="min_share")
    p.add_argument("--min-score", type=finite, default=CORE_MIN_SCORE, dest="min_score")
    p.add_argument("--show-unknown", type=int, default=10, dest="show_unknown")
    p.add_argument("--cards", type=int, default=3, help="скільки повних карток показати")
    _money_args(p)
    p.add_argument("--odds", help="CSV з кефами: p1,p2,odds1,odds2,u13.5,...,u18.5")
    _oddspapi_args(p)
    p.add_argument("--telegram", action="store_true", help="надіслати відбір (або причину збою) в Telegram")


def _add_core(sub):
    p = _command(sub, "core", core_cmd, help="Core Engine по збереженому розкладу")
    p.add_argument("file", nargs="?", help="JSON розкладу; за замовчуванням schedule.json від останнього auto")
    p.add_argument("--odds", help="CSV з кефами: p1,p2,odds1,odds2,u13.5,...,u18.5")
    _money_args(p)
    _threshold_args(p)
    p.add_argument("--cards", type=int, default=3)
    p.add_argument("--show-unknown", type=int, default=10, dest="show_unknown")
    p.add_argument("--no-log", action="store_true", dest="no_log")
    _from_arg(p)
    _oddspapi_args(p)
    p.add_argument("--telegram", action="store_true", help="надіслати відбір у Telegram")


def _add_forecast(sub):
    p = _command(sub, "forecast", forecast_cmd,
                 help="ранок, крок 2: ручні матчі (research_add*.csv) -> build за потреби -> прогнози по schedule.json")
    p.add_argument("--add", help="CSV ручних матчів для research-add (за замовч. research_add.csv у корені)")
    p.add_argument("--junior-add", dest="junior_add",
                   help="CSV юніорських матчів для research-add --junior (за замовч. research_add_junior.csv у корені)")
    _money_args(p)
    _threshold_args(p)
    p.add_argument("--cards", type=int, default=3)
    p.add_argument("--show-unknown", type=int, default=10, dest="show_unknown")
    p.add_argument("--no-log", action="store_true", dest="no_log")
    _from_arg(p)
    _build_args(p)
    _oddspapi_args(p)
    p.add_argument("--telegram", action="store_true", help="надіслати прогнози (або причину зупинки) в Telegram")


def _add_card(sub):
    p = _command(sub, "card", card_cmd, help="картка одного матчу за методологією")
    p.add_argument("p1"); p.add_argument("p2"); p.add_argument("--surface", default="")
    p.add_argument("--date", default="", help="день матчу РРРР-ММ-ДД (за замовч. сьогодні)")
    p.add_argument("--qual", action="store_true", help="матч кваліфікації")
    p.add_argument("--tournament", default="", help="назва турніру, напр. \"W15 Antalya\": рівень W15…W100 модель враховує")
    p.add_argument("--odds1", type=odds_value, help="кеф на перемогу першої"); p.add_argument("--odds2", type=odds_value, help="кеф на перемогу другої")
    p.add_argument("--lines", default="", help='тотали менше: "15.5=2.11 14.5=1.90"')
    p.add_argument("--hcp", default="", help='фора фаворитки по геймах: "8.5=2.11 9.5=1.90"')
    p.add_argument("--s1", default="", help='точний рахунок 1-го сету: "6-0=2.66"')
    p.add_argument("--results1", help="матчі першої, яких немає в базі: '1-6 2-6 / 6-4 3-6 2-6' (з її боку, від старих до нових)")
    p.add_argument("--results2")
    _money_args(p)
    _threshold_args(p)
    p.add_argument("--no-log", action="store_true", dest="no_log")
    p.add_argument("--quote", action="append", help='кефи однієї контори (повторюється): "betclic 16.5=2.02 h8.5=1.90 tax=0.06"; контори: superbet, efortuna, betclic')
    _oddspapi_args(p)


def _add_analyze(sub):
    p = _command(sub, "analyze", analyze_cmd, help="аналітичне заключення по матчу без ставок: перевага, достовірність, умови відмови")
    p.add_argument("p1"); p.add_argument("p2"); p.add_argument("--surface", default="")
    p.add_argument("--date", default="", help="день матчу РРРР-ММ-ДД (за замовч. сьогодні)")
    p.add_argument("--qual", action="store_true"); p.add_argument("--odds1", type=odds_value); p.add_argument("--odds2", type=odds_value)
    p.add_argument("--lines", default="", help='тотали менше: "15.5=2.11 16=1.80"')
    p.add_argument("--hcp", default="", help='фора фаворитки: "8.5=2.11"')
    p.add_argument("--over", default="", help='кефи на «більше» для тих самих ліній: "15.5=1.65": дає ринкову ймовірність без маржі (інформація)')
    p.add_argument("--s1", default="", help='рахунок 1-го сету: "6-0=2.66"')
    _money_args(p)
    p.add_argument("--odds-age-min", type=nonnegative, dest="odds_age_min", help="скільки хвилин тому отримано кефи (без цього ставка заборонена)")
    p.add_argument("--dq-strict", action="store_true", dest="dq_strict", help="CAUTION за якістю даних теж забороняє ставку (за замовч. лише INSUFFICIENT_DATA)")
    p.add_argument("--start", help="початок матчу UTC, 2026-11-14T09:00:00: після старту ставка заборонена")
    p.add_argument("--json", action="store_true")
    p.add_argument("--level", type=int, choices=[15, 25, 35, 40, 50, 60, 75, 80, 100], help="категорія турніру (W15…W100); без неї застосовується поправка найгіршого випадку")
    p.add_argument("--quote", action="append", help='кефи однієї контори (повторюється): "betclic 16.5=2.02 h8.5=1.90 tax=0.06"; контори: superbet, efortuna, betclic')


def _add_recheck(sub):
    p = _command(sub, "recheck", recheck_cmd, help="ще раз запитати кефи для кандидатів, що скоро стартують")
    p.add_argument("--hours", type=nonnegative, default=3.0, help="перевіряти матчі, що стартують у найближчі N годин")
    _oddspapi_args(p, max_default=6, switch=False)
    _money_args(p)
    _threshold_args(p)
    p.add_argument("--telegram", action="store_true", help="надіслати знайдені ставки в Telegram")


def _add_watch(sub):
    p = _command(sub, "watch", watch_cmd, help="сповіщення про початок матчів жіночого ITF за лайвом Polymarket або Betclic (без кефів і ставок)")
    p.add_argument("--telegram", action="store_true", help="надсилати в Telegram (без цього — лише друк)")
    p.add_argument("--qual", action="store_true", help="лише кваліфікація")
    p.add_argument("--mine", action="store_true", help="лише матчі з розкладу (schedule.json) або з прогнозом у predictions.csv")
    p.add_argument("--interval", type=int, default=60, help="секунд між опитуваннями (не менше 30), за замовч. 60")
    p.add_argument("--hours", type=positive, help="зупинитися через стільки годин; за замовч. — до Ctrl+C")
    p.add_argument("--once", action="store_true", help="одне опитування і вихід")
    p.add_argument("--source", choices=("gamma", "betclic"), default="gamma",
                   help="звідки брати лайв: Polymarket Gamma (за замовч., з Польщі — лише через VPN) або сторінка Betclic")


def _add_research(sub):
    p = _command(sub, "research", research_cmd, help="пари вище середнього і пробіли даних про гравчинь (без мережі)")
    p.add_argument("file", nargs="?", help="JSON розкладу; за замовчуванням schedule.json від останнього auto")
    _threshold_args(p)
    p.add_argument("--usd", type=nonnegative, default=1.0, help="бюджет для кошторису платного добору, $ (нічого не запускає)")
    p.add_argument("--fresh-days", type=int, default=FRESH_DAYS, dest="fresh_days",
                   help="не пропонувати гравчинь, яких підтягували за стільки днів")
    p = _command(sub, "research-add", research_add_cmd, help="додати в базу матчі з ручного CSV")
    p.add_argument("file", help="CSV: date,tournament,surface,winner,loser,score,round[,qual,new,level] "
                                "(шаблон research_add.csv)")
    p.add_argument("--junior", action="store_true",
                   help="юніорські матчі гравчинь бази: у data/junior/, не в базу (build не потрібен)")
    p = _command(sub, "research-itf", research_itf_cmd,
                 help="текст сторінок гравчинь із сайту ITF -> рядки research_add.csv і research_add_junior.csv "
                      "(без мережі; далі forecast)")
    p.add_argument("files", nargs="+", help="TXT-файли або папки (з папки — усі *.txt за абеткою): сторінка (кілька "
                                           "сторінок підряд) гравчині ITF World Tennis Tour, скопійована цілком")
    p.add_argument("--dry", action="store_true", help="лише показати рядки, нічого не записувати")


# ---------- журнали ----------
def _add_journals(sub):
    p = _command(sub, "pred-review", pred_review_cmd, help="прогнози з predictions.csv проти факту: за день (учора) і накопичена калібровка")
    p.add_argument("--day", help="РРРР-ММ-ДД, за замовч. учора"); p.add_argument("--all", action="store_true", help="усі матчі, не лише кандидати")
    p.add_argument("--telegram", action="store_true")
    p = _command(sub, "core-review", core_review_cmd, help="прогноз проти факту за журналом Core Engine")
    p.add_argument("--tax", type=tax_rate, default=DEFAULT_TAX)
    p = _command(sub, "pos", pos_cmd, help="записати реальну позицію: тотал, фора або рахунок 1-го сету")
    p.add_argument("p1"); p.add_argument("p2")
    p.add_argument("--market", required=True, help="u15.5 = тотал менше 15.5; h8.5 = фора фаворитки −8.5; s6-0 = 1-й сет 6:0")
    p.add_argument("--odds", type=odds_value, required=True); p.add_argument("--stake", type=positive, required=True)
    p.add_argument("--date", default="", help="день матчу РРРР-ММ-ДД (за замовч. сьогодні; ? = невідомо)")
    p.add_argument("--surface", default=""); p.add_argument("--qual", action="store_true"); p.add_argument("--tournament", default="")
    p.add_argument("--book", default="PZBuk")
    _money_args(p)
    p.add_argument("--result", choices=["W", "L", "V", "w", "l", "v"], help="якщо позиція вже розрахована")
    p.add_argument("--payout", type=nonnegative, help="фактична виплата з купона")
    p.add_argument("--note", default=""); p.add_argument("--results1"); p.add_argument("--results2")
    p = _command(sub, "pos-result", pos_result_cmd, help="закрити позицію за фактом матчу")
    p.add_argument("id", nargs="?", type=int); p.add_argument("--auto", action="store_true", help="розрахувати всі відкриті за результатами з бази")
    p.add_argument("--total", type=nonnegative, help="усього геймів у матчі")
    p.add_argument("--margin", type=finite, help="на скільки геймів фаворитка виграла (мінус, якщо програла)")
    p.add_argument("--set1", help="рахунок 1-го сету з боку фаворитки, напр. 6-1")
    p.add_argument("--won", action="store_true"); p.add_argument("--lost", action="store_true"); p.add_argument("--void", action="store_true")
    p.add_argument("--payout", type=nonnegative, help="фактична виплата з купона"); p.add_argument("--close", type=odds_value, help="кеф закриття (для CLV)")
    p.add_argument("--force", action="store_true", help="переписати вже розраховану позицію")
    p = _command(sub, "pos-review", pos_review_cmd, help="підсумок позицій: гроші, точність моделі, ризик")
    p.add_argument("--bankroll", type=positive)


# ---------- база й модель ----------
def _add_data(sub):
    p = _command(sub, "download", lambda a: download(range(a.from_year, a.to_year + 1)),
                 help="качає жіночі файли архіву Sackmann (дзеркало; SACKMANN_BASE — інша адреса) у data/")
    p.add_argument("--from-year", type=int, default=2010)
    p.add_argument("--to-year", type=int, default=datetime.date.today().year, help="за замовч. поточний рік")
    p = _command(sub, "build", lambda a: build(a.tendency_k, a.shift_scale), help="data/ -> model.json і dq.json")
    _build_args(p)
    p = _command(sub, "import-flashscore", import_flashscore_cmd, help="додати результати зі скрапера в базу")
    p.add_argument("file", help="JSON або CSV з Apify (tagadanar/tennis-live-scores)")
    p = _command(sub, "cito", cito_cmd, help="результати ITF Women з Cito API за період (безкоштовний ключ: 500 кредитів на місяць, до 90 днів назад)")
    p.add_argument("--from", dest="frm", help="РРРР-ММ-ДД, за замовч. 3 дні до --to"); p.add_argument("--to", help="РРРР-ММ-ДД, за замовч. учора")
    p.add_argument("--max-credits", type=int, default=CITO_RUN_CREDITS, dest="max_credits", help=f"стеля кредитів на запуск (за замовч. {CITO_RUN_CREDITS})")
    p.add_argument("--no-build", action="store_true", dest="no_build")
    _build_args(p)
    p = _command(sub, "fill", fill_cmd, help="свіжі матчі гравчинь (Apify sports-odds-lab, $0.005 за матч, разом із кефами на тотал); без --yes лише кошторис")
    p.add_argument("names", nargs="*", help="імена як у розкладі: \"Bosio V.\" \"Konishi Silva J.\"; без імен - пари з розривом із schedule.json")
    p.add_argument("--file", help="JSON розкладу (за замовч. schedule.json)"); p.add_argument("--usd", type=nonnegative, default=1.0, help="стеля витрат за запуск, $")
    p.add_argument("--years", nargs="+", help="сезони, за замовч. поточний"); p.add_argument("--fresh-days", type=int, default=21, dest="fresh_days")
    p.add_argument("--min-share", type=finite, default=FILL_MIN_SHARE, dest="min_share", help="без імен: лише пари, де фаворитці очікувано не менше цієї частки геймів")
    p.add_argument("--stale-days", type=int, default=FILL_STALE_DAYS, dest="stale_days",
                   help=f"без імен: на залишок бюджету гравчині із застарілими (старші за N днів) чи тонкими даними (за замовч. {FILL_STALE_DAYS}; 0 = вимкнути)")
    p.add_argument("--yes", action="store_true"); p.add_argument("--no-build", action="store_true", dest="no_build")
    _build_args(p)
    p = _command(sub, "find", lambda a: find(a.query), help="знайти гравчиню за частиною імені")
    p.add_argument("query")
    p = _command(sub, "alias", alias_cmd, help="прив'язати написання з букмекера до імені в базі")
    p.add_argument("alias"); p.add_argument("name")
    p = _command(sub, "name-link", name_link_cmd,
                 help="рішення власника: та сама гравчиня, що в базі (або --other — інша) -> name_links.csv")
    p.add_argument("name", help="написання з розкладу, контори чи сторінки ITF")
    p.add_argument("base_name", help="ім'я в базі")
    p.add_argument("--other", action="store_true", help="це ІНША гравчиня: кандидата більше не пропонувати")
    p = _command(sub, "names-check", names_check_cmd,
                 help="пари транслітерацій серед жіночих імен бази з доказами (лише друк)")
    p.add_argument("--names", nargs="+", help="перевірити ці імена проти бази")
    p = _command(sub, "data-quality", dq_status_cmd, help="покриття бази за місяцями й оцінка історії гравчинь (потрібен dq.json від build)")
    p.add_argument("--player", action="append"); p.add_argument("--date", default="", help="РРРРММДД, за замовч. кінець бази")


# ---------- перевірки ----------
def _add_checks(sub):
    p = _command(sub, "backtest-core", backtest_core_cmd, help="перевірка гіпотези Core Engine на історії")
    p.add_argument("--tune-from", type=int, dest="tune_from", help="початок відрізка для підбору порогів, YYYYMMDD")
    p.add_argument("--eval-from", type=int, dest="eval_from", help="початок незалежного тесту, YYYYMMDD")
    _threshold_args(p)
    p.add_argument("--tax", type=tax_rate, default=DEFAULT_TAX)
    p = _command(sub, "backtest-tails", backtest_tails_cmd,
                 help="P(перемога фаворитки) на хвостах: Elo і Glicko-2, перекалібровка, досвід, LCB, ризик зняття (лише замір)")
    p.add_argument("--fit-from", type=int, default=20220101, dest="fit_from", help="початок відрізка підбору, YYYYMMDD")
    p.add_argument("--eval-from", type=int, default=20250101, dest="eval_from", help="початок перевірки, YYYYMMDD")
    p.add_argument("--tail-p", type=finite, default=0.70, dest="tail_p", help="хвіст: P фаворитки не нижче")
    p.add_argument("--tail-n", type=int, default=10, dest="tail_n", help="хвіст: у слабшої менше стількох матчів")
    p.add_argument("--z", type=finite, default=1.0, help="нижня межа розриву: μ − z·σ")
    p.add_argument("--keep-seen", action="store_true", dest="keep_seen",
                   help="не прибирати з перевірки пари з predictions.csv і core_log.csv")
    for name, fn in (("backtest", backtest), ("backtest-totals", backtest_totals)):
        p = _command(sub, name, lambda a, fn=fn: fn(a.test_fraction), help="walk-forward перевірка на історії")
        p.add_argument("--test-fraction", type=finite, default=0.2)
    for name, fn in (("simulate", simulate_cmd), ("tune", tune_cmd)):
        p = _command(sub, name, fn, help="симуляція ставок на тотали / підбір параметрів на історії")
        p.add_argument("--eval-from", type=int, dest="eval_from", help="дата початку тесту YYYYMMDD, напр. 20240101")
        p.add_argument("--test-fraction", type=finite, default=0.2, dest="test_fraction")
        p.add_argument("--margin", type=finite, default=0.06); p.add_argument("--tax", type=tax_rate, default=DEFAULT_TAX)
        p.add_argument("--thr", type=finite, default=0.03, help="мінімальний edge для ставки")
        p.add_argument("--tendency-k", type=positive, default=TENDENCY_K, dest="tendency_k")
        p.add_argument("--shift-scale", type=finite, default=1.0, dest="shift_scale")
        p.add_argument("--book", choices=["base", "elo"], default="elo", help="який 'букмекер' для порівняння")
        p.add_argument("--offsets", default="-1,0,1", help="зсуви ліній від основної; 0 = тільки основна лінія")
        p.add_argument("--ks", default="32,64,128"); p.add_argument("--scales", default="0.5,0.75,1.0")
    p = _command(sub, "preflight", preflight_cmd, help="готовність до запуску: ключі (лише наявність), база, модель, журнали")
    p.add_argument("--strict", action="store_true", help="ненульовий код за наявності проблем")
    p.add_argument("--probe-odds", action="store_true", dest="probe_odds"); p.add_argument("--probe-tg", action="store_true", dest="probe_tg")
    p = _command(sub, "odds-test", odds_test_cmd, help="перевірка ключа OddsPapi")
    p.add_argument("--oddspapi-books", default=OP_BOOKS, dest="oddspapi_books")
    p.add_argument("--oddspapi-month-cap", type=int, default=OP_MONTH_CAP, dest="oddspapi_month_cap")
    p = _command(sub, "tg-test", tg_test_cmd, help="перевірити Telegram")
    p.add_argument("--find-chat", action="store_true", dest="find_chat")


def build_parser():
    ap = argparse.ArgumentParser(description="ITF value bot (Core Engine)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for add in (_add_auto, _add_forecast, _add_core, _add_card, _add_analyze, _add_recheck, _add_watch, _add_research, _add_journals, _add_data,
                _add_checks):
        add(sub)
    return ap


def main():
    utf8_stdio()                             # вивід у файл або стара консоль Windows: не падати на символах поза кодуванням
    a = build_parser().parse_args()
    a.fn(a)


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except OSError:
            pass
        sys.exit(1)
