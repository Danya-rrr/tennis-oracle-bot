"""Статичний тест повноти записувачів (план §3.10, ревізія 5: H2, M5).

AST-пошук по itfbot/**/*.py усіх місць запису (open з режимом w/a/x/+, atomic_write, atomic_new_csv, append_record,
log_event, publish_new, os.replace/rename/remove/unlink/link, shutil.copy*/move/rmtree). Кожне місце мусить бути в переліку
нижче з поясненням. Нове місце запису -> тест падає, доки його не переглянуто: чи не пише воно в data/*.csv,
identity_log.jsonl, aliases.csv (тоді потрібен expguard.guard_write) або в шлях, заданий користувачем (тоді check_out_path).
"""
import ast, os, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# функція -> чому запис безпечний для входів контуру A
REVIEWED = {
    "itfbot/anchor.py:_append_local": "anchors.jsonl (якорі)",
    "itfbot/anchor.py:tsa_submit": "anchor_tokens/*.tsr",
    "itfbot/apify_meta.py:import_saved": "source_meta.jsonl",
    "itfbot/auto.py:_auto_run": "data/fs_raw_*.json — сирий JSON, не *.csv",
    "itfbot/b5.py:_save_raw": "b5_raw/",
    "itfbot/b5.py:append": "b5_log.jsonl",
    "itfbot/b5.py:b5_report_cmd": "--json: check_out_path",
    "itfbot/backfill_guard.py:record_import": "data_provenance.jsonl",
    "itfbot/cli.py:<module>": "os.open(os.devnull) в обробнику BrokenPipe",
    "itfbot/competition.py:append_record": "competition_log.jsonl",
    "itfbot/competition.py:comp_settle_cmd": "competition_log.jsonl",
    "itfbot/competition.py:comp_start_cmd": "competition_log.jsonl",
    "itfbot/competition.py:record_prediction": "competition_log.jsonl",
    "itfbot/core_cmds.py:core_scan_cmd": "core_runs.csv у корені",
    "itfbot/journals/predictions.py:_save": "predictions.csv у корені (журнал прогнозів, atomic_write)",
    "itfbot/data.py:download": "ЗАХИЩЕНО: guard_write('download')",
    "itfbot/dataaudit.py:apply_import": "ЗАХИЩЕНО: guard_write('data-import')",
    "itfbot/dataaudit.py:data_audit_cmd": "--out: check_out_path",
    "itfbot/dataaudit.py:rollback": "ЗАХИЩЕНО: guard_write('data-rollback')",
    "itfbot/dataaudit.py:snapshot": "data_snapshots/<час>/ (копія, не data/)",
    "itfbot/dq_walkforward.py:dq_walkforward_cmd": "--out: check_out_path",
    "itfbot/expguard.py:_append": "b5a_log.jsonl під блокуванням",
    "itfbot/expguard.py:_write_json": "tracka_experiment.json / data/.tracka_guard",
    "itfbot/expguard.py:import_scope": "imports_log.jsonl",
    "itfbot/expguard.py:log_import": "imports_log.jsonl (download / data-import) під блокуванням",
    "itfbot/modelreg.py:_append": "model_registry.jsonl (ledger) лише під tracka.lock",
    "itfbot/ledger.py:append_records": "пакетне дописування ланцюга (ті самі перевірки, що append_record); викликає expguard.append_batch під tracka.lock",
    "itfbot/quality.py:report": "вихідний JSON звіту за --out (перевірка check_out_path)",
    "itfbot/offline.py:run": "вихідний JSON qa-offline за --out (перевірка check_out_path)",
    "itfbot/tracka.py:_save_raw": "сира відповідь розкладу в b5a_raw/<run>/ (новий файл на запуск; не вхід експерименту)",
    "itfbot/modelreg.py:_store_bytes": "models/ і models/data/ за вмістом: .part -> os.replace, без перезапису іншого вмісту",
    "itfbot/modelreg.py:build_version": "models/.tmp/<id>/ (тимчасова тека збірки, видаляється)",
    "itfbot/modelreg.py:freeze_off": "видалення кешу model_freeze.json після запису freeze_off у реєстр",
    "itfbot/modelreg.py:materialize": "тимчасова тека знімка поза проєктом (tempfile), видаляється",
    "itfbot/modelreg.py:rebuild_check": "тимчасова тека перебудови поза проєктом (tempfile), видаляється",
    "itfbot/modelreg.py:register_existing": "models/.tmp/<id>/ (копія файлів перед перенесенням), видаляється",
    "itfbot/expguard.py:recover": "перейменування маркерів (.lost)",
    "itfbot/expguard.py:stop": "видалення маркера data/.tracka_guard",
    "itfbot/gapresearch.py:gap_research_cmd": "--out: check_out_path",
    "itfbot/identity.py:apply_auto": "через log_event",
    "itfbot/identity.py:confirm": "через log_event",
    "itfbot/identity.py:log_event": "ЗАХИЩЕНО: guard_write(IDENTITY_ACTIONS)",
    "itfbot/identity.py:reject": "через log_event",
    "itfbot/identity.py:undo": "через log_event",
    "itfbot/identity_cmds.py:identity_compare_cmd": "--out: check_out_path",
    "itfbot/identity_cmds.py:identity_export_cmd": "out/: check_out_path кожного файлу",
    "itfbot/identity_cmds.py:identity_scan_cmd": "--cand: check_out_path",
    "itfbot/integrations/apify.py:_cp_import": "ЗАХИЩЕНО: import_scope + guard_write('import') + atomic_new_csv; .cp_seen",
    "itfbot/integrations/apify.py:_cp_run": "cp_last_run (не *.csv)",
    "itfbot/integrations/apify.py:_sol_save_odds": "файл кефів у корені",
    "itfbot/integrations/apify.py:backfill_cmd": "data/cp_raw_*.json — сирий JSON",
    "itfbot/integrations/apify.py:sol_fill": "data/sol_fs_*.json / кеш — не *.csv",
    "itfbot/integrations/cito.py:cito_pull": "data/.cito_state.json і data/cito_raw_*.json — не *.csv; CSV пише import_flashscore_cmd (import_scope)",
    "itfbot/integrations/flashscore.py:import_flashscore_cmd": "ЗАХИЩЕНО: import_scope + guard_write('import') + atomic_new_csv; .fs_seen",
    "itfbot/integrations/oddspapi.py:_op_log": "odds_oddspapi.csv у корені",
    "itfbot/integrations/oddspapi.py:_op_log_header": "odds_oddspapi.csv у корені",
    "itfbot/integrations/oddspapi.py:_op_markets": "oddspapi_markets.json",
    "itfbot/integrations/oddspapi.py:_op_watch_save": "oddspapi_watch",
    "itfbot/integrations/oddspapi.py:_usage_save": "oddspapi_usage.json",
    "itfbot/integrations/oddspapi.py:oddspapi_prepare": "oddspapi fixtures",
    "itfbot/journals/positions.py:_write_pos": "positions.csv у корені",
    "itfbot/ledger.py:append_record": "загальний журнал (шлях від виклику)",
    "itfbot/ledger.py:repair_torn_tail": "відновлення журналу (виклик лише з expguard.recover)",
    "itfbot/matchid.py:_append": "match_xref.jsonl",
    "itfbot/model.py:build": "model.json / dq.json (заморожування — крок 3 плану)",
    "itfbot/oddsbook.py:add_obs": "odds_book.jsonl",
    "itfbot/players.py:append_alias": "ЗАХИЩЕНО: guard_write('alias')",
    "itfbot/report.py:report_cmd": "--out: check_out_path",
    "itfbot/util.py:atomic_new_csv": "допоміжна (виклики перевірено вище)",
    "itfbot/util.py:atomic_write": "допоміжна",
    "itfbot/util.py:file_lock": "файл блокування",
    "itfbot/util.py:publish_new": "допоміжна",
    "itfbot/walkforward.py:walkforward_cmd": "--out: check_out_path",
}
GUARDED = {"itfbot/data.py:download": "guard_write", "itfbot/dataaudit.py:apply_import": "guard_write", "itfbot/dataaudit.py:rollback": "guard_write",
           "itfbot/identity.py:log_event": "guard_write", "itfbot/players.py:append_alias": "guard_write",
           "itfbot/integrations/apify.py:_cp_import": "import_scope", "itfbot/integrations/flashscore.py:import_flashscore_cmd": "import_scope"}
OUT_CHECKED = [k for k, v in REVIEWED.items() if "check_out_path" in v]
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
                    elif name in ("atomic_write", "atomic_new_csv", "append_record", "log_event", "publish_new"):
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

    def test_guarded_writers_call_guard(self):
        _, bodies = scan()
        for k, token in GUARDED.items():
            self.assertIn(token, bodies[k], k)

    def test_out_writers_check_path(self):
        _, bodies = scan()
        for k in OUT_CHECKED:
            self.assertIn("check_out_path", bodies[k], k)


if __name__ == "__main__":
    unittest.main()
