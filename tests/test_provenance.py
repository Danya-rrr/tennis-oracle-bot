"""Крок 1 плану контуру A (§3.1, §6 test_provenance): маніфест коду, маніфест даних, runtime, канонічний SHA, model_equivalent.
Лише тимчасові теки; справжні дані не читаються."""
import hashlib, json, os, tempfile, unittest

import helpers  # noqa: F401  (шлях до пакета, ізоляція)
from helpers import TmpCase, write_db, make_rows
from itfbot import provenance as P


def _w(path, data, mode="w"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode, **({} if "b" in mode else {"encoding": "utf-8"})) as f:
        f.write(data)


class CodeManifestTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        r = self.root = self._td.name
        _w(os.path.join(r, "itf_bot.py"), "print(1)\n")
        _w(os.path.join(r, "itfbot", "__init__.py"), "")
        _w(os.path.join(r, "itfbot", "config.py"), "A = 1\n")
        _w(os.path.join(r, "itfbot", "core", "match.py"), "x = 2\n")
        _w(os.path.join(r, "itfbot", "__pycache__", "config.cpython-313.pyc"), b"\x00", "wb")
        _w(os.path.join(r, "itfbot", "notes.txt"), "секрет?")
        _w(os.path.join(r, "tools", "t.py"), "x = 1\n")
        _w(os.path.join(r, "archive", "m.py"), "x = 1\n")
        _w(os.path.join(r, "tests", "test_x.py"), "x = 1\n")
        for k in (".apify_token", ".telegram_token", ".telegram_chat", ".oddspapi_key"):
            _w(os.path.join(r, k), "SECRET")

    def test_exact_scope(self):
        m = P.code_manifest(self.root)
        self.assertEqual(sorted(m["files"]), ["itf_bot.py", "itfbot/__init__.py", "itfbot/config.py", "itfbot/core/match.py"])
        self.assertEqual(m["sha256"], P.canonical_sha(m["files"]))

    def test_sensitive_to_config_and_new_module(self):
        a = P.code_manifest(self.root)["sha256"]
        _w(os.path.join(self.root, "itfbot", "config.py"), "A = 2\n")
        b = P.code_manifest(self.root)["sha256"]
        self.assertNotEqual(a, b)
        _w(os.path.join(self.root, "itfbot", "newmod.py"), "")
        c = P.code_manifest(self.root)
        self.assertIn("itfbot/newmod.py", c["files"])
        self.assertNotEqual(b, c["sha256"])

    def test_crlf_equals_lf(self):
        a = P.code_manifest(self.root)
        _w(os.path.join(self.root, "itfbot", "config.py"), b"A = 1\r\n", "wb")
        self.assertEqual(a["sha256"], P.code_manifest(self.root)["sha256"])

    def test_symlink_rejected(self):
        target = os.path.join(self.root, "tools", "t.py")
        link = os.path.join(self.root, "itfbot", "linked.py")
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):
            self.skipTest("символьні посилання недоступні в цьому середовищі")
        self.assertNotIn("itfbot/linked.py", P.code_manifest(self.root)["files"])


class DataManifestTests(TmpCase):
    def test_rows_size_sha_and_scope(self):
        write_db(self.path("data"), make_rows((2024,), n_players=40, tournaments=1, per_t=5))
        with open(self.path("data", "notes.txt"), "w") as f:
            f.write("not csv")
        m = P.data_manifest()
        self.assertEqual(list(m["files"]), ["wta_matches_qual_itf_2024.csv"])
        f = m["files"]["wta_matches_qual_itf_2024.csv"]
        with open(self.path("data", "wta_matches_qual_itf_2024.csv"), "rb") as fh:
            b = fh.read()
        self.assertEqual(f["sha256"], hashlib.sha256(b).hexdigest())
        self.assertEqual(f["size"], len(b))
        self.assertEqual(f["rows"], len(b.splitlines()) - 1)
        self.assertIsNone(m["identity_log"])
        self.assertIsNone(m["until"])

    def test_rows_without_trailing_newline(self):
        with open(self.path("data", "wta_x.csv"), "wb") as fh:
            fh.write(b"a,b\n1,2\n3,4")
        self.assertEqual(P.data_manifest()["files"]["wta_x.csv"]["rows"], 2)

    def test_until_and_identity_change_manifest_sha(self):
        write_db(self.path("data"), make_rows((2024,), n_players=40, tournaments=1, per_t=5))
        a = P.data_manifest()
        b = P.data_manifest(until="2026-09-01")
        self.assertEqual(b["until"], "2026-09-01")
        self.assertNotEqual(a["sha256"], b["sha256"])
        self.assertIsNone(P.data_manifest(identity=True)["identity_log"])          # журналу немає
        from itfbot import identity
        identity.log_event("note", {"text": "тест"})                               # без експерименту запис дозволено
        c = P.data_manifest(identity=True)
        self.assertEqual(c["identity_log"]["last_seq"], 1)
        self.assertEqual(c["identity_log"]["sha256"], P.sha256_file(identity.IDENTITY_LOG))
        self.assertNotEqual(c["sha256"], a["sha256"])


class RuntimeAndCanonicalTests(unittest.TestCase):
    def test_runtime_info(self):
        r = P.runtime_info()
        for k in ("python", "implementation", "platform", "libc", "hashseed", "dependencies"):
            self.assertIn(k, r)
        self.assertEqual(r["dependencies"], "stdlib only")

    def test_canonical_json_is_ascii_sorted_compact(self):
        obj = {"b": 1, "a": "ї", "c": [1.5, None]}
        self.assertEqual(P.canonical_json(obj), '{"a":"\\u0457","b":1,"c":[1.5,null]}')
        self.assertEqual(P.canonical_sha(obj), hashlib.sha256(b'{"a":"\\u0457","b":1,"c":[1.5,null]}').hexdigest())

    def test_canonical_sha_path_equals_object(self):
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "m.json")
            obj = {"z": {"y": [1, 2]}, "a": "Ł"}
            with open(p, "w", encoding="utf-8") as f:
                json.dump(obj, f, ensure_ascii=False, indent=2)
            self.assertEqual(P.canonical_sha(p), P.canonical_sha(obj))


class ModelEquivalentTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)

    def _f(self, name, text):
        p = os.path.join(self._td.name, name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        return p

    def test_four_states(self):
        a = self._f("a.json", '{"x": 1.0, "y": [1, 2]}')
        b = self._f("b.json", '{"x": 1.0, "y": [1, 2]}')
        c = self._f("c.json", '{"y":[1,2],"x":1.0}')
        d = self._f("d.json", '{"x": 1.0000000000000002, "y": [1, 2]}')
        e = self._f("e.json", '{"x": 1.1, "y": [1, 2]}')
        self.assertEqual(P.model_equivalent(a, b), "bytes_equal")
        self.assertEqual(P.model_equivalent(a, c), "canonical_equal")
        self.assertEqual(P.model_equivalent(a, d), "numeric_close")
        self.assertEqual(P.model_equivalent(a, e), "different")

    def test_structure_and_type_differences(self):
        self.assertEqual(P.model_equivalent({"x": [1, 2]}, {"x": [1, 2, 3]}), "different")
        self.assertEqual(P.model_equivalent({"x": 1}, {"x": 1.0000000001}), "different")      # ціле проти дробового поза допуском
        self.assertEqual(P.model_equivalent({"x": True}, {"x": 1}), "different")
        self.assertEqual(P.model_equivalent({"x": "a"}, {"y": "a"}), "different")
        self.assertEqual(P.model_equivalent({"x": 0.0}, {"x": 0}), "canonical_equal" if P.canonical_json({"x": 0.0}) == P.canonical_json({"x": 0}) else "numeric_close")


if __name__ == "__main__":
    unittest.main()
