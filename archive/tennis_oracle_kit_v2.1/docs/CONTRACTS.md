# CONTRACTS — интерфейсы между модулями

Владелец — lead. Реализация общих типов — модуль `src/tennis/contracts.py` (задача T02, platform-engineer).
Если задаче нужно изменить контракт: агент **не** меняет его сам, а пишет `CONTRACT CHANGE REQUEST` в финальном отчёте
и блокирует задачу (`taskctl block`). Lead обновляет этот файл и заводит задачу на изменение `tennis.contracts`.

Сигнатуры ниже — нормативные (имена, типы, единицы). Внутренняя реализация — на усмотрение владельца модуля.

## §1. Идентификаторы и перечисления
```python
PlayerId = NewType("PlayerId", int)          # internal surrogate, stable across sources
TournamentId = NewType("TournamentId", int)  # one per tournament "brand" (e.g. Wimbledon), not per edition
MatchId = NewType("MatchId", int)            # internal surrogate

class Tour(StrEnum): ATP = "atp"; WTA = "wta"; ITF_W = "itf_w"; ITF_M = "itf_m"   # ITF_W — денежный скоуп v2.1 (ADR-017)
class Surface(StrEnum): HARD = "hard"; CLAY = "clay"; GRASS = "grass"; CARPET = "carpet"
class Level(StrEnum):   # WTA 1000 maps to MASTERS_1000; ITF_* — prize category, read together with Tour
    GRAND_SLAM = "G"; FINALS = "F"; MASTERS_1000 = "M"; TOUR_500 = "500"; TOUR_250 = "250"; TOUR_125 = "125"
    ITF_100 = "I100"; ITF_75 = "I75"; ITF_50 = "I50"; ITF_35 = "I35"; ITF_25 = "I25"; ITF_15 = "I15"
    TEAM = "D"; OTHER = "O"
class MatchStatus(StrEnum):
    SCHEDULED = "scheduled"; COMPLETED = "completed"; RETIRED = "retired"; WALKOVER = "walkover"
    DEFAULTED = "defaulted"; CANCELLED = "cancelled"
class Side(StrEnum): A = "A"; B = "B"
```
- Внешние ключи источников хранятся в таблице `source_ids(entity, internal_id, source, source_key)`; ручные исключения —
  `configs/entities/overrides.csv` (entity, source, source_key, internal_id, comment).
- «A» и «B» — порядок игроков в запросе прогноза; модели обязаны быть симметричны (§5).

## §2. Время (bitemporal, as-of)
- Все timestamp — `datetime` с `tzinfo=UTC`. Naive datetime — ошибка (`tennis.errors.NaiveDatetimeError`).
- Факты: `event_time` (когда произошло), `known_at` (когда система могла узнать). Для live-данных `known_at = fetched_at`.
- Матч: `start_time` + `start_time_precision ∈ {"exact", "day", "estimated"}`; `round_order` (int, Q1 < R128 < … < F; RR — по
  `match_num`).
- **Исторические данные без точного времени** (Sackmann): дата матча = дата из tennis-data при линковке (`day`), иначе
  `tourney_date + оценка по раунду` (`estimated`). `known_at` результата = конец дня матча (23:59:59 UTC той даты).
- **Правило as-of для исторических матчей** (используется в обучении и бэктесте):
  данные матча X доступны для признаков матча M, если `X.date < M.date` **или** (`X.tournament_edition == M.tournament_edition`
  и `X.round_order < M.round_order`). Матчи того же дня других турниров — недоступны.
- Рейтинги ATP/WTA: используется последняя публикация с `ranking_date < M.date`.
- Для live: as-of = `start_time` прогноза минус 0 — признаки только по `known_at < as_of`.

## §3. Правила формата матча
```python
@dataclass(frozen=True, slots=True)
class SetRule:
    tiebreak_at: int | None   # games-all at which a tiebreak is played; None = advantage set (no tiebreak)
    tiebreak_points: int       # 7 (classic) or 10 (deciding-set super tiebreak)

@dataclass(frozen=True, slots=True)
class MatchRules:
    best_of: Literal[3, 5]
    regular_set: SetRule       # sets before the deciding set
    deciding_set: SetRule      # last possible set
    games_to_win_set: int = 6

def get_rules(tournament_id: TournamentId, year: int, tour: Tour) -> MatchRules: ...  # tennis.rules
```
Таблица `configs/rules/match_format.csv`: `tour, tournament_id|*, year_from, year_to, best_of, regular_tb_at, regular_tb_points,
deciding_tb_at, deciding_tb_points, source_url`. Каждая строка — с первичным источником. Командные турниры — отдельные строки.

## §4. Raw store и normalized
```python
def put_raw(source: str, key: str, payload: bytes, fetched_at: datetime, content_type: str) -> RawRef: ...
def get_raw(ref: RawRef) -> bytes: ...
@dataclass(frozen=True) class RawRef: source: str; key: str; sha256: str; fetched_at: datetime; uri: str
```
- Повторный `put_raw` с тем же `(source, key)` и тем же содержимым — no-op; с другим содержимым — `RawConflictError`.
  Новая версия данных = новый `key` (например, с датой загрузки).
- Манифест — таблица `raw_objects`. Normalized пересобирается командой `uv run python -m tennis.normalized.rebuild`
  детерминированно (повторный прогон даёт идентичные хэши таблиц).
- Основные таблицы (ТЗ §4): `players, tournaments, tournament_editions, venues, matches, match_stats, rankings,
  odds_snapshots, ratings_history, features_snapshot, predictions, news_flags, raw_objects, source_ids`.
  Схема — в `docs/schema.md` (генерируется в T03). Владельцы таблиц: data-engineer (данные), feature-engineer
  (`ratings_history`, `features_snapshot`), mlops-engineer (`predictions`), llm-engineer (`news_flags`).
- v2: таблицы котировок провайдеров и денежного контура — §13.3 (миграция T0M).

## §5. Признаки
```python
@dataclass(frozen=True)
class FeatureSnapshot:
    match_id: MatchId
    as_of: datetime                         # UTC
    builder_version: str                    # bump on any feature-definition change
    features: Mapping[str, float | None]    # A-perspective; None = missing
    features_hash: str                      # sha256(canonical_json({match_id, as_of, builder_version, features}))

def build(match_id: MatchId, as_of: datetime) -> FeatureSnapshot: ...                     # tennis.features.builder
def build_batch(match_ids: Sequence[MatchId], as_of: Literal["start"] = "start") -> pd.DataFrame: ...
def symmetrize(df: pd.DataFrame) -> pd.DataFrame: ...   # duplicates rows with A/B swapped, label flipped
```
- `build_batch` — векторизованный путь для обучения; обязан совпадать с `build` (тест паритета на выборке).
- Канонический JSON: ключи отсортированы, float → `repr` с округлением до 12 значащих, `None` → `null`.
- Реестр признаков `tennis.features.registry`: имя, группа (ТЗ §5), правило as-of, допускает ли `None`.
- Симметрия: для признаков-разностей `f(B,A) = -f(A,B)`; итоговая модель обязана давать `P_A(A,B) + P_A(B,A) = 1`
  (усреднение двух ориентаций на инференсе).

## §6. Модели и распределение счёта
```python
@dataclass(frozen=True)
class WinPrediction:
    match_id: MatchId; model_name: str; model_version: str
    p_a: float                 # calibrated P(A wins), in (0, 1)
    p_a_lo: float; p_a_hi: float   # uncertainty interval (TZ §6)
    features_hash: str

@dataclass(frozen=True, slots=True)
class MatchState:              # live-ready; default = before first point
    sets_a: int = 0; sets_b: int = 0; games_a: int = 0; games_b: int = 0
    points_a: int = 0; points_b: int = 0; server: Side = Side.A; in_tiebreak: bool = False
    games_won_a_completed_sets: int = 0; games_won_b_completed_sets: int = 0

@dataclass(frozen=True)
class ScoreDistribution:
    joint: Mapping[tuple[int, int], np.ndarray]  # (sets_a, sets_b) -> matrix P(gA=i, gB=j); total mass = 1
    def p_a_win(self) -> float: ...
    def set_score_probs(self) -> dict[tuple[int, int], float]: ...
    def total_games_pmf(self) -> np.ndarray: ...
    def p_total(self, line: float) -> tuple[float, float, float]: ...                 # (over, push, under)
    def p_game_handicap(self, side: Side, line: float) -> tuple[float, float, float]: ... # (cover, push, lose)
    def total_quantiles(self, qs: Sequence[float]) -> list[float]: ...
    def fair_total_line(self) -> float: ...   # median of total games

def match_distribution(                       # tennis.models.markov
    p_a: float,                 # P(A wins a point on A's serve)
    p_b: float,                 # P(B wins a point on B's serve)
    rules: MatchRules,
    *, state: MatchState | None = None,
    sigma: float = 0.0,         # match-level random effect on logit(p), integrated by Gauss–Hermite
    first_server: Literal["A", "B", "random"] = "random",
) -> ScoreDistribution: ...
```
- `markov_raw` (вход stack): `match_distribution(p̂_a, p̂_b, …).p_a_win()`, где p̂ — оценки Barnett–Clarke из статов (as-of).
- Итоговое распределение: `level` (из level-модели) и `diff` подбираются так, что `p_a = level + diff/2`, `p_b = level − diff/2`
  и `p_a_win()` совпадает с калиброванным stack-`p_a` (root-finding). `sigma` — из эмпирической дисперсии тотала.
- Целочисленные линии дают push; для `.5` push = 0.

## §7. Оценка
```python
# tennis.evaluation — eval code depends only on these frames, never on model internals
PredictionFrame: columns = [match_id:int, model:str, p_a:float]            # + optional distribution refs
OutcomeFrame:    columns = [match_id:int, y_a:int, total_games:int, margin_a:int, set_score:str, status:str]
def evaluate_win(preds, outcomes, *, baselines: Sequence[str], segments: Sequence[str]) -> WinReport: ...
def paired_bootstrap_diff(loss_a: np.ndarray, loss_b: np.ndarray, groups: np.ndarray, n: int, seed: int) -> CI: ...
```
- Бутстреп — блочный по `groups` (неделя турнира), чтобы учесть зависимость матчей.
- Сравнения только на одинаковом наборе матчей; retirement/walkover исключаются и считаются отдельно.
- `configs/eval.yaml` — окна (tuning folds, calibration window, test window), пороги ТЗ §1, сиды. После `eval.lock` — только чтение.

## §8. Коэффициенты
Таблица `odds_snapshots`: `match_id, source, bookmaker, market, line, outcome, price_decimal, snapshot_ts, known_at, raw_ref`.
- `market ∈ {moneyline, total_games, game_handicap, set_handicap, set_score}`; `outcome ∈ {A, B, over, under, "2:0", …}`;
  `line` — `NULL` для moneyline; фора хранится с точки зрения стороны `outcome`.
- `opening` = первый снапшот, `closing` = последний снапшот с `snapshot_ts < start_time`.
- De-vig: `tennis.evaluation.devig(prices, method ∈ {"multiplicative", "power", "shin"}) -> probs` (сумма = 1).
- **Только прематч (ADR-016 п.3, ADR-017 п.2).** Котировка с `snapshot_ts ≥ prematch_cutoff` не попадает ни в
  `odds_snapshots`, ни в `provider_quotes`; raw хранится, отброшенные считаются в отчёте загрузки.
  `prematch_cutoff` = более ранний из актуального `start_time` и первого признака in-play у любой книги по событию
  (для ITF время начала часто оценочное: `start_time_precision = estimated`).
- Линии — кратны 0,5. Четвертные (азиатские) линии отклоняются `UnsupportedLineError`.
- Для целой линии тотала двусторонний де-виг даёт `P(under | нет push)`; полная вероятность восстанавливается
  только моделью (§13.2).
- `odds_snapshots` (связано с `match_id`) заполняет T16b из `provider_quotes` (§13.3).

## §9. Конфигурация и секреты
`tennis.config.Settings` (pydantic-settings, читает `.env`). Переменные:
`DATABASE_URL`, `TEST_DATABASE_ADMIN_URL`, `TENNIS_DATA_DIR`, `OBJECT_STORE_URL` (`file://…` | `s3://…`),
`OBJECT_STORE_ENDPOINT`, `OBJECT_STORE_KEY`, `OBJECT_STORE_SECRET`, `MLFLOW_TRACKING_URI`, `ODDSPAPI_API_KEY`,
`ODDS_API_IO_KEY`, `TENNIS_PROVIDER`, `TENNIS_PROVIDER_API_KEY`, `ANTHROPIC_API_KEY`, `ALERT_TELEGRAM_TOKEN`,
`ALERT_TELEGRAM_CHAT_ID`, `TENNIS_SEED` (default 20261106).
Новые переменные добавляются только через изменение этого раздела (lead) и `.env.example`.
**Запрещено (ADR-013):** любые учётные данные букмекеров (логины, пароли, токены, cookies сессий). `Settings` при
старте падает с `ForbiddenSecretError`, если в окружении есть переменная, чьё имя совпадает с
`(?i)(betclic|sts|superbet|fortuna|totalbet|lvbet|forbet|betfan|etoto|fuksiarz|pzbuk|noblebet|betters|comeon)\w*_(login|user|pass|password|token|session|cookie)`.
Сигналы в Telegram идут через существующие `ALERT_TELEGRAM_*`.

## §10. Тесты
- Расположение: `tests/<area>/test_*.py`, фикстуры `tests/fixtures/<area>/`. Имена тестов на критерии приёмки:
  `test_ac<N>_<что>`.
- Маркеры: `integration` (нужна Postgres из docker compose), `slow` (>30 с, исключаются из чеков задач), `network`
  (реальные внешние вызовы; никогда не запускаются в чеках).
- БД в тестах — только эфемерная: фикстура `db_engine` создаёт базу `test_<uuid>` через `TEST_DATABASE_ADMIN_URL`,
  накатывает `alembic upgrade head`, удаляет после сессии. Нет БД → тест **падает** с понятным сообщением (не skip).
- Сиды фиксируются; LightGBM — `deterministic=True`, фиксированное `num_threads`.
- Обязательные сквозные тесты ТЗ §10: `test_leakage`, `test_builder_determinism`, `test_markov_identities`,
  `test_explainer_numbers`, schema-контракты ingestion, миграции БД.

## §11. Prediction log (ТЗ §9)
Таблица `predictions` (append-only, триггер запрещает UPDATE/DELETE):
`id, match_id, model_version, features_hash, made_at, start_time, probs (jsonb: p_a, interval, set_scores, total{median, q05..q95,
p_over@lines}, handicap{...}), odds_at_prediction (jsonb), flags_version, supersedes_id`. Запись отклоняется,
если `made_at >= start_time`. Исход и closing-линии — в отдельных таблицах `outcomes_backfill`, `closing_lines`.

## §12. LLM-флаги (этап 5)
```python
class NewsFlags(BaseModel):
    match_id: int; player: Side
    injury_flag: bool; withdrawal_risk: Literal["none", "low", "medium", "high"]
    motivation_note: str | None
    source_url: HttpUrl; fetched_at: datetime; confidence: float  # 0..1
    prompt_version: str; model: str
```
Hard rules (ТЗ §7): `withdrawal_risk == "high"` → прогноз не выдаётся; `injury_flag` → расширенный интервал + пометка.

## §13. Денежный контур (v2, ADR-013…016)
Типы — в `tennis.contracts` (T0M). Деньги — PLN как `Decimal`, квантованные до 0,01 (`numeric(12,2)` в БД);
вероятности и коэффициенты — `float`. Все datetime — UTC.

```python
class Market(StrEnum):
    MONEYLINE = "moneyline"; TOTAL_GAMES = "total_games"; GAME_HANDICAP = "game_handicap"
    SET_HANDICAP = "set_handicap"; SET_SCORE = "set_score"
class BetMode(StrEnum): PAPER = "paper"; LIVE = "live"; SHADOW = "shadow"
class PriceSource(StrEnum): API = "api"; MANUAL = "manual"
class PricingMethod(StrEnum):
    DEVIG_SAME_LINE = "devig_same_line"; MARKET_IMPLIED = "market_implied"; CONSENSUS_DEVIG = "consensus_devig"
class BetResult(StrEnum): WIN = "win"; LOSE = "lose"; PUSH = "push"; VOID = "void"

@dataclass(frozen=True, slots=True)
class Selection:
    match_id: MatchId
    market: Market
    outcome: str                  # "A" | "B" | "over" | "under" | "2:0" ...
    line: float | None            # None for moneyline; multiple of 0.5; handicap from the outcome side's view

@dataclass(frozen=True, slots=True)
class TaxRegime:
    name: str                     # e.g. "flat_12pct", "betclic_bp2_single_below_share"
    tau: float                    # share of the outlay that is actually staked, in (0, 1]
    void_refund: Literal["full", "tau"]   # what comes back on push/void, as a share of the outlay

@dataclass(frozen=True)
class FairQuote:
    selection: Selection
    p_win: float; p_push: float   # p_lose = 1 - p_win - p_push
    method: PricingMethod
    sharp_book: str               # "pinnacle"
    sharp_snapshot_ts: datetime   # < start_time
    model_version: str            # "devig:<method>" | "market_implied:<version>"

@dataclass(frozen=True)
class Signal:
    signal_id: UUID
    selection: Selection
    book: str
    offered_price: float; offered_seen_at: datetime
    regime: TaxRegime
    fair: FairQuote
    ev: float                     # §13.1, per 1 PLN of outlay at offered_price
    min_price: float              # lowest price with ev >= threshold for this method
    stake_pln: Decimal
    mode: BetMode
    created_at: datetime
    expires_at: datetime          # <= start_time - signal_buffer
    config_hash: str              # sha256 of betting.yaml + staking.yaml bytes in force
```

### §13.1 Экономика ставки (`tennis.betting.economics`)
Ставка: человек платит `S` (outlay), в игре `τ·S`. Выигрыш: `τ·S·odds`. Push/void: возврат `r·S`,
`r = 1` при `void_refund="full"`, `r = τ` при `"tau"`.
```python
def ev(p_win: float, p_push: float, odds: float, regime: TaxRegime) -> float:
    """EV per 1 PLN of outlay: p_win*tau*odds + p_push*r - 1."""
def breakeven_odds(p_win: float, p_push: float, regime: TaxRegime) -> float:   # (1 - p_push*r) / (tau*p_win)
def min_price(p_win: float, p_push: float, regime: TaxRegime, threshold: float) -> float:  # (1 + threshold - p_push*r) / (tau*p_win)
def regime_for(rules: BookRules, account: BookAccountState, kind: Literal["single", "ako"],
               leg_odds: Sequence[float]) -> TaxRegime: ...   # tennis.betting.books
```
- Экспресс из независимых ног без push: `ev = τ_ako · Π odds_i · Π p_i − 1`. Push ноги — по `leg_push_rule` букмекера
  (`odds_one`: нога считается с коэффициентом 1; `void_coupon`: весь купон возвращается).
- Налог 10% с выигрыша свыше порога: база по V9; пока не проверено, `staking` не допускает выплату по купону
  выше `max_payout_per_coupon_pln` (по умолчанию 2 280).
- `BookRules` — разобранный `configs/books/<book>.yaml` (§13.4); `BookAccountState` — последний снимок `book_accounts`.
  Правила налога — упорядоченный список типизированных правил (`flat`, `free_quota`, `ako_share`) с параметрами
  из YAML; захардкоженных цифр конкретного букмекера в коде нет.

### §13.2 Цена (`tennis.models.market_implied`, `tennis.models.markets`, `tennis.betting.pricing`)
```python
def fit_market_implied(                     # tennis.models.market_implied
    p_a_win: float,                         # de-vigged sharp P(A wins)
    total_line: float,                      # sharp main total line L*
    p_under_given_no_push: float,           # de-vigged sharp P(under L* | no push)
    rules: MatchRules,
    *, sigma: float,
) -> tuple[float, float]: ...               # (p_a, p_b); MarketFitError if no root in [0.3, 0.9]^2 or residual > 1e-6

def fair_probabilities(dist: ScoreDistribution, sel: Selection) -> tuple[float, float]: ...   # (p_win, p_push); tennis.models.markets

def fair_quote(sel: Selection, sharp: SharpSnapshot, rules: MatchRules, sigma: float) -> FairQuote | None: ...  # tennis.betting.pricing
```
- Moneyline и same-line (линия PL-букмекера = линия Pinnacle): `method=DEVIG_SAME_LINE`, модель не нужна.
- Иная линия тотала/форы: `method=MARKET_IMPLIED`, распределение `match_distribution(p_a, p_b, rules, sigma=σ)`.
- Нет тотала у Pinnacle → `fair_quote` для тотала/форы возвращает `None` (сигнала нет), если в `betting.yaml` не
  включён запасной эталон `consensus` (ADR-014 п.5): медианный де-виг ≥ 3 книг на тот же момент → `CONSENSUS_DEVIG`
  (same-line) или market-implied, подогнанный на consensus (`model_version` с пометкой `consensus`).
- `σ` — по покрытию, из `configs/models/market_implied.yaml` (пишет T32m, подгонка только на калибровочном окне).
- `SharpSnapshot` — де-виг Pinnacle на один `snapshot_ts`: ML, основная линия тотала, форы (если есть).
- License firewall (ADR-015): `fair_quote` и всё ниже по контуру принимают данные только из источников со статусом
  `allowed` в `configs/sources/licenses.yaml`; иначе `LicenseViolationError`.

### §13.3 Таблицы
| Таблица | Что хранит | Владелец | Append-only |
|---|---|---|---|
| `provider_events` | `provider, event_key, tour, level_raw, tournament_raw, player_a_raw, player_b_raw, start_time, first_seen_at, last_seen_at` | data-engineer | нет (обновляются `start_time`, `last_seen_at`) |
| `provider_event_links` | `provider, event_key, match_id, linked_at, method` | data-engineer | да |
| `provider_quotes` | `provider, event_key, book, market, line, outcome, price_decimal, snapshot_ts, known_at, price_source, raw_ref`; unique по всем полям до `snapshot_ts` включительно | data-engineer | да |
| `offered_prices` | VIEW: `provider_quotes` букмекеров с `bettable: true` (§13.4) + `match_id` из `provider_event_links` | data-engineer | — |
| `signals` | поля `Signal` + `start_time` | betting-engineer | да |
| `signal_skips` | `signal_id, ts, reason` — живой сигнал, который человек не поставил (цена ушла, лимит, не успел) | betting-engineer | да |
| `bets` | `bet_id, mode, book, kind (single/ako), outlay_pln, regime_name, tau, void_refund, taken_price, placed_at, entered_by (human/system), config_hash, created_at`; CHECK `placed_at < min(start_time ног)` | betting-engineer | да |
| `bet_legs` | `bet_id, leg_no, signal_id, match_id, market, line, outcome, leg_price, fair_p_win, fair_p_push, pricing_method` | betting-engineer | да |
| `bet_settlements` | `bet_id, settled_at, result, payout_pln, rule, source_ref, supersedes_id` | betting-engineer | да (исправление — новая строка) |
| `bankroll_ledger` | `id, ts, mode (paper/live), kind (deposit/withdrawal/outlay/payout/refund/adjustment), amount_pln (со знаком), bet_id, entered_by, note` | betting-engineer | да |
| `book_accounts` | `book, as_of, mode, turnover_window_pln, ako_share_window, tax_free_quota_left_pln, limits_note, rules_checked_at` | betting-engineer | да (снимки) |

- Append-only — триггером БД (как `predictions`), не соглашением в коде.
- Shadow-ставки пишутся в `bets` с `mode=shadow` и не попадают в `bankroll_ledger`.
- `deposit`, `withdrawal`, `adjustment` и живые ставки (`mode=live`) вносит только человек CLI-командой в своём
  терминале (guard-хук блокирует эти команды для Claude).

### §13.4 Конфиги денежного контура
| Файл | Кто пишет | Заморозка |
|---|---|---|
| `configs/books/<book>.yaml` | только человек (guard) | — (каждое правило с `source_url`, `checked_at`, `verified`) |
| `configs/sources/licenses.yaml` | только человек (guard) | — |
| `configs/betting.yaml` | T60 (схема и значения по умолчанию), человек правит | `configs/betting.lock` (`taskctl freeze betting`) |
| `configs/staking.yaml` | T61 (схема и значения по умолчанию), человек ставит банкролл | `configs/staking.lock` (`taskctl freeze staking`) |

`configs/books/<book>.yaml` (шаблон — `configs/books/_TEMPLATE.yaml`):
`book, bettable, legal_pl_license, verified, checked_at, source_urls, tax.rules[], void_refund, ako{min_legs,
min_leg_odds, leg_push_rule}, settlement.retirement{moneyline, game_handicap, total_games, set_handicap},
settlement.deciding_tiebreak_counts_as_one_game, min_stake_pln, limits_note`.
Код отказывается работать с букмекером при `verified: false` в режиме `live` (в `paper` — предупреждение в отчёте).

`configs/betting.yaml` (минимум): `scope{tour, levels, rounds}`, `sharp_book`, `sharp_fallback (null|consensus)`,
`devig_method`, `books[]`, `filters{min_fav_prob, max_sharp_move}` (оба `null` до E0, ADR-017 п.5–6),
`markets{<market>: {status: active|shadow|off, sides[], shadow_sides[]}}`, `ev_threshold{devig_same_line, market_implied}`,
`odds_range{min, max}`, `max_price_age_minutes`, `signal_buffer_minutes`, `placement_windows{tz, windows[]}`,
`max_bets_per_match`, `segments[]`.

`configs/staking.yaml` (минимум): `bankroll_pln`, `mode (flat|kelly)`, `flat_fraction`, `kelly_fraction`,
`cap_per_bet`, `cap_per_match`, `cap_open_per_day`, `max_payout_per_coupon_pln`, `min_stake_pln`,
`drawdown_stop`, `clv_stop{window, threshold}`, `integrity_stop` (аннулирование ставки книгой по соображениям
честности или ограничение аккаунта → пауза, ADR-017 п.6), `live_bets_allowed: false`.

## §14. CLV и экономические gate
- **Close:** последняя котировка Pinnacle с `snapshot_ts < prematch_cutoff` (§8); при `sharp_fallback: consensus` и
  отсутствии Pinnacle — consensus на тот же момент (отдельная строка отчёта).
- **Честная вероятность на закрытии:** same-line — де-виг close; иначе — `fit_market_implied` на close.
- **CLV ставки** (на 1 PLN outlay) = `ev(p_win_close, p_push_close, taken_price, regime)` — EV взятой цены по честным
  вероятностям закрытия, с налогом. **CLV_raw** — то же при `τ = 1, r = 1` (край против рынка до налога).
- **Экспресс:** `τ_ako · Π(taken_i · p_close_i) − 1` (push — по `leg_push_rule`).
- **Агрегация:** основная — невзвешенное среднее по ставкам; вторичная — взвешенная по outlay. Интервал — блочный
  бутстреп по неделе турнира, односторонняя нижняя 95%-граница. E1: нижняя граница > 0 по active-ставкам после
  `betting.lock`, `N ≥ N_min` из T0E. Shadow — отдельной таблицей, в критерий не входит.
- **Слиппедж (live):** `taken_price / signal.offered_price − 1`.
- **Окно (E0):** тройка (матч, рынок-сторона, букмекер), где в окно размещения была цена со свежестью
  `≤ max_price_age_minutes` и `ev ≥ ev_threshold` по честной цене Pinnacle на тот же момент. Размер края — `ev`
  в этот момент. Считается по неделям.
