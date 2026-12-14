"""Статичний тест повноти записувачів.

AST-пошук по itfbot/**/*.py усіх місць запису (open з режимом w/a/x/+, atomic_write, atomic_new_csv, append_record,
publish_new, os.replace/rename/remove/unlink/link, shutil.copy*/move/rmtree). Кожне місце мусить бути в переліку нижче
з поясненням. Нове місце запису -> тест падає, доки його не переглянуто: куди воно пише і чи атомарно.
"""
import ast, os, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# функція -> куди пише
REVIEWED = {
    "itfbot/auto.py:_fetch_results": "data/fs_raw_*.json — сирий JSON (винесено з _auto_run без змін)",
    "itfbot/auto.py:_mark_window": "data/.apify_coverage.json — вікна імпорту Apify",
    "itfbot/auto.py:_fetch_schedule": "schedule.json (atomic_write; винесено з _auto_run без змін)",
    "itfbot/cli.py:<module>": "os.open(os.devnull) в обробнику BrokenPipe",
    "itfbot/core_cmds.py:_append_run": "core_runs.csv у корені",
    "itfbot/data.py:download": "data/*.csv з архіву Sackmann (atomic_write)",
    "itfbot/data.py:write_history_csv":
        "новий data/wta_*.csv (без '_fs_') від tools/import_wta.py — історія WTA у форматі Sackmann "
        "(atomic_new_csv, без перезапису)",
    "itfbot/integrations/apify.py:_actor_run": "data/.cp_last_run (номер запуску)",
    "itfbot/integrations/apify.py:_sol_save_odds": "odds_history.csv у корені",
    "itfbot/integrations/apify.py:_sol_mark": "data/.sol_players.json — кеш гравчинь (atomic_write)",
    "itfbot/integrations/apify.py:sol_fill": "data/sol_raw_*.json, data/sol_fs_*.json — не *.csv",
    "itfbot/integrations/cito.py:cito_pull": "data/cito_raw_*.json (atomic_write); CSV пише import_flashscore_cmd",
    "itfbot/integrations/cito.py:_mark_done": "data/.cito_state.json (atomic_write) — після імпорту",
    "itfbot/integrations/flashscore.py:_import_results":
        "новий data/*_fs_*.csv, зокрема *_fs_manual_* від research-add (atomic_new_csv, без перезапису); data/.fs_seen",
    "itfbot/integrations/oddspapi.py:_op_log": "odds_oddspapi.csv та odds_oddspapi_refs.csv у корені",
    "itfbot/integrations/oddspapi.py:_op_log_header": "odds_oddspapi.csv у корені",
    "itfbot/integrations/oddspapi.py:_op_markets": "oddspapi_markets.json",
    "itfbot/integrations/oddspapi.py:_op_watch_save": "oddspapi_watch.json",
    "itfbot/integrations/oddspapi.py:_usage_save": "oddspapi_usage.json",
    "itfbot/integrations/oddspapi.py:oddspapi_prepare": "oddspapi_fixtures.json",
    "itfbot/itf_page.py:append_rows":
        "research_add.csv / research_add_junior.csv у корені від research-itf: текст власника переписується як був "
        "(BOM, роздільник, кінці рядків), нові рядки — у кінець (atomic_write); немає файлу — шаблон ensure_*template",
    "itfbot/journals/positions.py:_write_pos": "positions.csv у корені",
    "itfbot/journals/predictions.py:_save": "predictions.csv у корені (atomic_write)",
    "itfbot/ledger.py:append_record": "match_xref.jsonl (шлях від виклику), лише дописування",
    "itfbot/matchid.py:_append": "match_xref.jsonl",
    "itfbot/model.py:_save_pair": "model.json / dq.json і сумісний dq.json.prev під спільним блокуванням",
    "itfbot/name_links.py:append_link":
        "name_links.csv у корені — рішення власника про написання імен (name-link): текст файлу як був + рядок у кінець "
        "(atomic_write)",
    "itfbot/players.py:append_alias": "aliases.csv",
    "itfbot/research.py:ensure_template": "research_add.csv у корені, лише шапка (atomic_new_csv, наявний не перезаписує)",
    "itfbot/research.py:ensure_junior_template":
        "research_add_junior.csv у корені, лише шапка (atomic_new_csv, наявний не перезаписує)",
    "itfbot/research.py:_write_junior":
        "новий data/junior/wta_junior_*.csv від research-add --junior (atomic_new_csv, без перезапису); "
        "підпапка: load_matches і build її не читають",
    "itfbot/research.py:write_sheet": "research.csv у корені, переписується щоразу (atomic_write)",
    "itfbot/util.py:atomic_new_csv": "допоміжна (виклики перевірено вище)",
    "itfbot/util.py:atomic_write": "допоміжна",
    "itfbot/util.py:file_lock": "файл блокування",
    "itfbot/util.py:publish_new": "допоміжна",
    "itfbot/watch.py:save_seen": "watch_seen.json у корені (atomic_write): id матчів, про які вже повідомлено",
}
WRITE_FUNCS = {"replace", "rename", "remove", "unlink", "copy", "copy2", "copyfile", "move", "rmtree", "truncate", "link"}


def scan():
    sites, bodies = {}, {}
    for dp, dn, fn in os.walk(os.path.join(ROOT, "itfbot")):
        dn[:] = [d for d in dn if d != "__pycache__"]
        for f in sorted(fn):
            if not f.endswith(".py"):
                continue
            p = os.path.join(dp, f)
            rel = os.path.relpath(p, ROOT).replace(os.sep, "/")
            with open(p, encoding="utf-8") as fh:
                src = fh.read()
            tree = ast.parse(src)
            stack = []

            class V(ast.NodeVisitor):
                def visit_FunctionDef(self, n):
                    stack.append(n.name)
                    bodies[f"{rel}:{'.'.join(stack)}"] = ast.get_source_segment(src, n) or ""
                    self.generic_visit(n)
                    stack.pop()
                visit_AsyncFunctionDef = visit_FunctionDef

                def visit_Call(self, n):
                    name = n.func.attr if isinstance(n.func, ast.Attribute) else n.func.id if isinstance(n.func, ast.Name) else None
                    hit = False
                    if name == "open":
                        m = None
                        if len(n.args) >= 2 and isinstance(n.args[1], ast.Constant):
                            m = n.args[1].value
                        for k in n.keywords:
                            if k.arg == "mode" and isinstance(k.value, ast.Constant):
                                m = k.value.value
                        if not isinstance(m, str) and (len(n.args) >= 2 or any(k.arg == "mode" for k in n.keywords)):
                            hit = True                         # режим не константа — перевірити вручну
                        hit = hit or bool(m and any(c in m for c in "wax+"))
                    elif name in ("atomic_write", "atomic_new_csv", "append_record", "publish_new"):
                        hit = True
                    elif name in WRITE_FUNCS and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name) and n.func.value.id in ("os", "shutil"):
                        hit = True
                    if hit:
                        sites.setdefault(f"{rel}:{'.'.join(stack) or '<module>'}", []).append(n.lineno)
                    self.generic_visit(n)
            V().visit(tree)
    return sites, bodies


class WritePathCompleteness(unittest.TestCase):
    def test_every_write_site_reviewed(self):
        sites, _ = scan()
        new = sorted(set(sites) - set(REVIEWED))
        self.assertEqual(new, [], "нові місця запису без перегляду (додай у REVIEWED з поясненням і, якщо треба, захист): " + repr({k: sites[k] for k in new}))

    def test_reviewed_list_not_stale(self):
        sites, _ = scan()
        self.assertEqual(sorted(set(REVIEWED) - set(sites)), [])

if __name__ == "__main__":
    unittest.main()
