"""Командний рядок і точки входу: усі команди розбираються, диспетчер повний, itf_bot.py / python -m itfbot працюють із будь-якого cwd,
синтаксис сумісний з Python 3.8, межі шарів не порушені."""
import ast, os, re, subprocess, sys, tempfile, unittest

from helpers import ROOT, run_cli

PKG = os.path.join(ROOT, "itfbot")
ENV = dict(os.environ, PYTHONIOENCODING="utf-8")


def py_files():
    for d, _, fs in os.walk(PKG):
        for f in fs:
            if f.endswith(".py"):
                yield os.path.join(d, f)


def commands_from_help():
    code, out, err = run_cli("--help")
    assert code == 0, err
    return re.search(r"\{([a-z0-9,-]+)\}", out).group(1).split(",")


class Dispatcher(unittest.TestCase):
    def test_every_parser_command_is_dispatched_and_vice_versa(self):
        src = open(os.path.join(PKG, "cli.py"), encoding="utf-8").read()
        tree = ast.parse(src)
        main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
        keys = set()
        for n in ast.walk(main):
            if isinstance(n, ast.Subscript) and isinstance(n.value, ast.Dict):
                keys |= {k.value for k in n.value.keys if isinstance(k, ast.Constant)}
        self.assertEqual(set(commands_from_help()), keys)

    def test_dispatcher_targets_exist_and_are_callable(self):
        from itfbot import cli
        src = open(os.path.join(PKG, "cli.py"), encoding="utf-8").read()
        tree = ast.parse(src)
        main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
        names = set()
        for n in ast.walk(main):
            if isinstance(n, ast.Subscript) and isinstance(n.value, ast.Dict):
                for v in n.value.values:
                    for c in ast.walk(v):
                        if isinstance(c, ast.Call) and isinstance(c.func, ast.Name):
                            names.add(c.func.id)
        for nm in names:
            self.assertTrue(callable(getattr(cli, nm, None)) or nm in ("range",), nm)

    def test_help_for_every_command(self):
        cmds = commands_from_help()
        self.assertGreaterEqual(len(cmds), 37)
        for c in cmds:
            code, out, err = run_cli(c, "--help")
            self.assertEqual(code, 0, (c, err))
            self.assertIn("usage:", out, c)

    def test_unknown_command_and_missing_command(self):
        code, out, err = run_cli("nosuchcommand")
        self.assertEqual(code, 2)
        self.assertIn("invalid choice", err)
        self.assertEqual(run_cli()[0], 2)

    def test_required_arguments_enforced(self):
        for argv in (["card", "a"], ["pos", "a", "b"], ["import-flashscore"], ["pred-review", "--day"]):
            self.assertEqual(run_cli(*argv)[0], 2, argv)

    def test_bad_numeric_argument(self):
        self.assertEqual(run_cli("backtest", "--test-fraction", "abc")[0], 2)


class SyntaxAndLayering(unittest.TestCase):
    def test_python38_syntax(self):
        for p in list(py_files()) + [os.path.join(ROOT, "itf_bot.py"), os.path.join(ROOT, "tools", "oddspapi_probe.py")]:
            src = open(p, encoding="utf-8").read()
            try:
                ast.parse(src, filename=p, feature_version=(3, 8))
            except SyntaxError as e:
                self.fail(f"{p}: {e}")

    def test_standard_library_only(self):
        std = set(sys.stdlib_module_names) | {"itfbot"}
        for p in py_files():
            for n in ast.walk(ast.parse(open(p, encoding="utf-8").read())):
                mods = []
                if isinstance(n, ast.Import):
                    mods = [a.name.split(".")[0] for a in n.names]
                elif isinstance(n, ast.ImportFrom) and n.level == 0 and n.module:
                    mods = [n.module.split(".")[0]]
                for m in mods:
                    self.assertIn(m, std, f"{p}: сторонній пакет {m}")

    def test_no_import_cycles_between_modules(self):
        graph = {}
        for p in py_files():
            rel = os.path.relpath(p, ROOT)[:-3].replace(os.sep, ".")
            if rel.endswith(".__init__"):
                rel = rel[: -len(".__init__")]
            pkg = rel.rsplit(".", 1)[0] if not os.path.basename(p) == "__init__.py" else rel
            deps = set()
            for n in ast.walk(ast.parse(open(p, encoding="utf-8").read())):
                if isinstance(n, ast.ImportFrom) and n.level:
                    base = pkg.split(".")
                    base = base[: len(base) - (n.level - 1)]
                    target = ".".join(base + ([n.module] if n.module else []))
                    if n.module is None:
                        for a in n.names:
                            deps.add(target + "." + a.name)
                    else:
                        deps.add(target)
            graph[rel] = deps
        mods = set(graph)
        graph = {k: {d for d in v if d in mods} for k, v in graph.items()}
        state = {}

        def visit(v, stack):
            state[v] = 1
            for w in graph[v]:
                if state.get(w) == 1:
                    self.fail("цикл імпортів: " + " -> ".join(stack + [v, w]))
                if w not in state:
                    visit(w, stack + [v])
            state[v] = 2
        for m in graph:
            if m not in state:
                visit(m, [])

    def test_every_module_imports_cleanly_in_fresh_interpreter(self):
        mods = []
        for p in py_files():
            rel = os.path.relpath(p, ROOT)[:-3].replace(os.sep, ".")
            if rel.endswith("__main__"):
                continue
            mods.append(rel[: -len(".__init__")] if rel.endswith(".__init__") else rel)
        code = "import importlib,sys\nsys.path.insert(0, sys.argv[1])\nfor m in sys.argv[2:]:\n    importlib.import_module(m)\nprint('ok')"
        r = subprocess.run([sys.executable, "-I", "-c", code, ROOT, *mods], cwd=ROOT, capture_output=True, env=ENV, timeout=120)
        self.assertEqual(r.stdout.decode().strip(), "ok", r.stderr.decode())


class EntryPoints(unittest.TestCase):
    def run_py(self, args, cwd):
        return subprocess.run([sys.executable, *args], cwd=cwd, capture_output=True, env=ENV, timeout=120)

    def test_shim_help_from_foreign_cwd(self):
        with tempfile.TemporaryDirectory() as td:
            r = self.run_py([os.path.join(ROOT, "itf_bot.py"), "--help"], td)
        self.assertEqual(r.returncode, 0, r.stderr.decode())
        self.assertIn("usage: itf_bot.py", r.stdout.decode())              # prog = ім'я shim, як у cron і документації

    def test_module_entry_equals_shim(self):
        a = self.run_py([os.path.join(ROOT, "itf_bot.py"), "find", "--help"], ROOT)
        b = self.run_py(["-m", "itfbot", "find", "--help"], ROOT)
        self.assertEqual(a.returncode, 0)
        self.assertEqual(b.returncode, 0, b.stderr.decode())
        self.assertEqual(a.stdout.decode().replace("itf_bot.py", "X"), b.stdout.decode().replace("__main__.py", "X"))

    def test_exit_code_and_message_for_missing_model_from_foreign_cwd(self):
        # шляхи прив'язані до кореня проєкту, а не до cwd: без model.json у корені команда просить build
        if os.path.exists(os.path.join(ROOT, "model.json")):
            self.skipTest("у корені проєкту є справжній model.json")
        with tempfile.TemporaryDirectory() as td:
            r = self.run_py([os.path.join(ROOT, "itf_bot.py"), "find", "x"], td)
        self.assertEqual(r.returncode, 1)
        self.assertIn("build", r.stderr.decode())
        self.assertNotIn("Traceback", r.stderr.decode())

    def test_project_root_resolution_independent_of_cwd(self):
        with tempfile.TemporaryDirectory() as td:
            r = self.run_py(["-I", "-c", f"import sys; sys.path.insert(0, {ROOT!r}); import itfbot.config as c; print(c.HERE)"], td)
        self.assertEqual(os.path.normcase(r.stdout.decode().strip()), os.path.normcase(ROOT))

    def test_piped_output_is_utf8_even_with_legacy_stdio_encoding(self):
        env = dict(ENV, PYTHONIOENCODING="ascii")
        r = subprocess.run([sys.executable, os.path.join(ROOT, "itf_bot.py"), "card", "--help"], capture_output=True, env=env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        self.assertIn("матч", r.stdout.decode("utf-8"))

    def test_stdout_closed_early_does_not_traceback(self):
        p = subprocess.Popen([sys.executable, os.path.join(ROOT, "itf_bot.py"), "--help"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV)
        p.stdout.readline()
        p.stdout.close()
        err = p.stderr.read().decode()
        p.wait(timeout=30)
        self.assertNotIn("Traceback", err)


_PROCESS_START = __import__("time").time()


class NoSideEffectsInRepo(unittest.TestCase):
    def test_tests_did_not_create_state_files_in_project_root(self):
        """Файл, що лежав у корені ще до запуску тестів (напр. справжній ключ власника), не є побічним ефектом: перевіряється лише створене/змінене під час прогону."""
        for f in ("model.json", "positions.csv", "core_log.csv", "schedule.json", "live_log.csv", "picks_log.csv", "aliases.csv", "bets.csv",
                  ".apify_token", ".telegram_token", ".oddspapi_key", "data"):
            path = os.path.join(ROOT, f)
            self.assertFalse(os.path.exists(path) and os.path.getmtime(path) >= _PROCESS_START - 1, f"тест залишив {f} у корені проєкту")


if __name__ == "__main__":
    unittest.main()
