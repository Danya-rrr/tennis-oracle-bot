# Технічний борг

Деталі й докази — `.aef/reports/2026-11-29-repository-audit.md`. Усе нижче відкрите.

| Пріоритет | Борг | Де | Ризик виправлення |
|---|---|---|---|
| HIGH | провал бази 06–11.2026 | `data/` | витрати |
| HIGH | кваліфікація ITF не надходить | джерела розкладу | новий формат, витрати |
| HIGH | переваги над ринком не доведено | модель | методологія |
| MEDIUM | опції `auto --tour`, `--min-matches`, `--qual-only` нічого не роблять | [cli.py](../../itfbot/cli.py) | низький |
| MEDIUM | щоденний шлях залежить від `expguard` | data, model, flashscore | високий |
| MEDIUM | `core` залежить від `integrations/flashscore` | [core/match.py](../../itfbot/core/match.py) | низький |
| MEDIUM | кілька нормалізаторів імен; `same_player` плутає спільне ім'я з прізвищем (T-017) | util, predictions, matchid, b5 | високий |
| MEDIUM | великі функції, диспетчер одним рядком | cli, core_cmds, dataaudit | середній |
| MEDIUM | немає перевірки формату живих відповідей і цілісності бази перед `build` | integrations, model | низький |
| MEDIUM | два тести залежать від дня тижня (T-020) | test_tracka, test_tracka_tools | низький |
| LOW | мертві `_deb_lookup` і блок `deb`, `_dist_cache`, `_fs_when`, `_pick_line`, невикористані імпорти | model, dominance, util | низький (`deb` — формат model.json) |
| LOW | ≈ 1 354 повні дублі в базі (вплив нехтовний) | `data/` | змінює Elo |
| MEDIUM | `download` дивиться на видалений репозиторій (404), а ще тягне й чоловічі турніри | [data.py](../../itfbot/data.py), config | низький |
| LOW | `download --to-year` = 2026; різні умовчання `build` | cli, model | низький |
| LOW | `backfill` на непрацюючому акторі | integrations/apify | низький |
| LOW | `.telegram_chat` немає в `deny` | `.claude/settings.json` | немає |
| LOW | версія «v0.6.4» застаріла; `CLAUDE.md` говорить про cron на VPS, а запуск ручний; `.aef/architecture.md` і TESTING.md відстали | документи | немає |
| LOW | ≈ 760 КБ звітів минулих етапів у `docs/` | `docs/` | посилання з коду |
| LOW | `CLAUDE.md` великий (≈ 12 КБ) і частково дублює базу знань | корінь | — |

Відкриті задачі: T-014 (recheck після збою), T-015 (повторні зустрічі в `_cp_import`), T-017, T-018 (`.gitattributes`), T-020.
