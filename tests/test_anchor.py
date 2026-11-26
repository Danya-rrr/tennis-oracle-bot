"""Зовнішній якір головного хеша (itfbot/anchor.py, docs/LEDGER_INTEGRITY.md): відрізаний хвіст, переписана історія, зміна раніше записаного.

Журнали й рядки якорів у тестах ШТУЧНІ. Мережа не використовується (служба часу й Telegram підмінені).
"""
import json, os, time, unittest, urllib.error
from unittest import mock

from helpers import TmpCase, run_cli
from itfbot import anchor as A, competition as C, ledger as L

NOW = 1_900_000_000.0


def write_recs(path, recs):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for r in recs:
            f.write(L._canon(r) + "\n")


def rebuild(recs, mutate):
    """Переписує ВЕСЬ журнал з нуля з пересчитаним ланцюгом хешів (так зробить той, хто змінює історію й хоче, щоб ланцюг лишився цілим)."""
    out, prev = [], L.GENESIS
    for r in recs:
        r = json.loads(json.dumps(r))
        mutate(r)
        r["prev"] = prev
        r["hash"] = L._hash(r)
        prev = r["hash"]
        out.append(r)
    return out


class Base(TmpCase):
    def setUp(self):
        super().setUp()
        self.log = A.ledgers()["competition"]
        self.t = NOW
        for i in range(5):
            self.add(i)

    def add(self, i):
        self.t += 10
        return L.append_record(self.log, "pred", {"i": i, "p": 0.6}, self.t)

    def recs(self):
        return L.read_ledger(self.log)

    def anchor(self):
        rec, msg = A.make("competition", self.log, now=NOW + 1000)
        self.assertIsNotNone(rec, msg)
        return rec


class Lines(Base):
    def test_export_and_parse_roundtrip(self):
        a = self.anchor()
        got, bad = A.parse_lines("шум\n" + A.export_line(a) + "\nще шум")
        self.assertEqual((bad, got[0]["ledger"], got[0]["seq"], got[0]["hash"]), (0, "competition", 5, a["hash"]))
        self.assertEqual(got[0]["ts"], a["ts"] // 1 if a["ts"] == int(a["ts"]) else int(a["ts"]))

    def test_typo_in_copied_line_is_detected_not_trusted(self):
        line = A.export_line(self.anchor())
        broken = line.replace("seq=5", "seq=4")
        got, bad = A.parse_lines(broken)
        self.assertEqual((got, bad), ([], 1))

    def test_lines_found_inside_a_pasted_chat_export(self):
        a = self.anchor()
        blob = "[12:01] Я: привіт\n[12:02] bot: " + A.export_line(a) + " ← вчора\nінше"
        self.assertEqual(len(A.parse_lines(blob)[0]), 1)


class Make(Base):
    def test_anchor_only_when_new_records_and_chain_whole(self):
        self.anchor()
        rec, msg = A.make("competition", self.log, now=NOW + 2000)
        self.assertIsNone(rec)
        self.assertIn("нових записів", msg)
        self.add(9)
        rec, _ = A.make("competition", self.log, now=NOW + 3000)
        self.assertEqual(rec["seq"], 6)
        self.assertEqual(len(A.read_local()[0]), 2)

    def test_broken_chain_is_not_anchored(self):
        recs = self.recs()
        recs[2]["data"]["p"] = 0.99
        write_recs(self.log, recs)
        rec, msg = A.make("competition", self.log)
        self.assertIsNone(rec)
        self.assertIn("пошкоджено", msg)
        self.assertFalse(os.path.exists(A.ANCHOR_FILE))

    def test_empty_or_missing_ledger(self):
        self.assertIsNone(A.make("odds_book", self.path("none.jsonl"))[0])


class Detection(Base):
    def verify(self, recs=None, extra=()):
        anchors, _, _ = A.collect(extra)
        return A.verify("competition", self.recs() if recs is None else recs, anchors)

    def test_intact_ledger_passes_and_unanchored_tail_is_reported(self):
        self.anchor()
        self.add(5)
        self.add(6)
        ok, msgs, info = self.verify()
        self.assertTrue(ok)
        self.assertEqual((info["anchored_seq"], info["unanchored"]), (5, 2))
        self.assertTrue(any("незахищений хвіст: 2" in m for m in msgs))

    def test_tail_truncation_detected(self):
        """Ланцюг після відрізання хвоста лишається цілим (verify_ledger його не бачить): виявляє лише якір."""
        self.anchor()
        cut = self.recs()[:3]
        self.assertTrue(L.verify_ledger(cut)[0])
        ok, msgs, _ = self.verify(cut)
        self.assertFalse(ok)
        self.assertTrue(any(m.startswith("TRUNCATED") and "зникло 2" in m for m in msgs))

    def test_tail_replaced_with_other_records_detected(self):
        self.anchor()
        cut = self.recs()[:3]
        write_recs(self.log, cut)
        self.add(77)
        self.add(78)                                         # довжина знову 5, але записи інші
        ok, msgs, _ = self.verify()
        self.assertFalse(ok)
        self.assertTrue(any(m.startswith("REWRITTEN") for m in msgs))

    def test_full_rewrite_with_recomputed_chain_detected(self):
        self.anchor()
        forged = rebuild(self.recs(), lambda r: r["data"].__setitem__("p", 0.1) if r["seq"] == 2 else None)
        self.assertTrue(L.verify_ledger(forged)[0])          # ланцюг цілий, але це вже інша історія
        ok, msgs, _ = self.verify(forged)
        self.assertFalse(ok)
        self.assertTrue(any(m.startswith("REWRITTEN") for m in msgs))

    def test_edit_in_the_middle_detected_by_chain(self):
        self.anchor()
        recs = self.recs()
        recs[1]["data"]["p"] = 0.99
        ok, msgs, _ = self.verify(recs)
        self.assertFalse(ok)
        self.assertTrue(any(m.startswith("CHAIN_BROKEN") for m in msgs))

    def test_deleted_ledger_file_detected(self):
        self.anchor()
        ok, msgs, _ = self.verify([])
        self.assertFalse(ok)
        self.assertTrue(any(m.startswith("TRUNCATED") for m in msgs))

    def test_earlier_anchor_still_protects_after_later_appends(self):
        a1 = self.anchor()
        for i in range(3):
            self.add(10 + i)
        A.make("competition", self.log, now=NOW + 5000)
        forged = rebuild(self.recs(), lambda r: r["data"].__setitem__("p", 0.0) if r["seq"] == 3 else None)
        ok, msgs, _ = self.verify(forged)
        self.assertFalse(ok)
        self.assertTrue(sum(m.startswith("REWRITTEN") for m in msgs) >= 1)

    def test_old_ledger_without_any_anchor_still_verifies_with_a_warning(self):
        ok, msgs, info = A.verify("competition", self.recs(), [])
        self.assertTrue(ok)
        self.assertIn("захисту від відрізання хвоста", " ".join(msgs))
        self.assertEqual(info["unanchored"], 5)


class LocalOnlyIsNotEnough(Base):
    """Другий локальний файл змінюють разом з оригіналом: перевірка лише проти нього це не виявляє, зовнішній рядок виявляє."""

    def test_attacker_edits_ledger_and_local_anchors_together(self):
        a = self.anchor()
        external = self.path("my_notes.txt")
        with open(external, "w", encoding="utf-8") as f:
            f.write("скопійовано в нотатки: " + A.export_line(a) + "\n")
        write_recs(self.log, self.recs()[:3])                # відрізали хвіст
        os.remove(A.ANCHOR_FILE)                             # і прибрали локальний якір
        ok, text = A.check("competition", self.log)
        self.assertTrue(ok)                                  # локально нічого не видно
        self.assertIn("зовнішніх якорів не подано", text)
        ok, text = A.check("competition", self.log, [external])
        self.assertFalse(ok)
        self.assertIn("TRUNCATED", text)

    def test_local_anchor_file_tampering_detected(self):
        self.anchor()
        self.add(8)
        A.make("competition", self.log, now=NOW + 9000)
        with open(A.ANCHOR_FILE, encoding="utf-8") as f:
            lines = f.read().splitlines()
        rec = json.loads(lines[0])
        rec["seq"] = 3                                       # підмінили номер першого якоря
        lines[0] = json.dumps(rec)
        with open(A.ANCHOR_FILE, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        _, err = A.read_local()
        self.assertIn("ланцюг якорів порушено", err)
        ok, text = A.check("competition", self.log)
        self.assertFalse(ok)


class Cli(Base):
    def test_anchor_then_verify_then_truncate(self):
        code, out, err = run_cli("ledger-anchor", "--ledger", "competition")
        self.assertEqual(code, 0, err)
        line = [l for l in out.splitlines() if l.startswith("ITF-ANCHOR")][0]
        self.assertIn("ПОЗА цю машину", out)
        ext = self.path("ext.txt")
        with open(ext, "w", encoding="utf-8") as f:
            f.write(line + "\n")
        self.assertEqual(run_cli("ledger-verify", "--anchors", ext)[0], 0)
        write_recs(self.log, self.recs()[:2])
        code, out, err = run_cli("ledger-verify", "--anchors", ext)
        self.assertNotEqual(code, 0)
        self.assertIn("TRUNCATED", out)
        code, out, err = run_cli("comp-verify", "--anchors", ext)
        self.assertNotEqual(code, 0)
        self.assertIn("TRUNCATED", out)

    def test_comp_verify_old_ledger_without_anchors_still_ok(self):
        code, out, err = run_cli("comp-verify")
        self.assertEqual(code, 0, err)
        self.assertIn("захисту від відрізання хвоста", out)

    def test_nothing_new_to_anchor(self):
        run_cli("ledger-anchor", "--ledger", "competition")
        code, out, _ = run_cli("ledger-anchor", "--ledger", "competition")
        self.assertEqual(code, 0)
        self.assertIn("нових записів", out)

    def test_telegram_flag_sends_only_lines_and_failure_is_reported(self):
        sent = []
        with mock.patch.object(A, "send_telegram", side_effect=lambda lines: (sent.append(lines) or (True, "ok"))):
            code, out, _ = run_cli("ledger-anchor", "--ledger", "competition", "--telegram")
        self.assertEqual(code, 0)
        self.assertEqual(len(sent), 1)
        self.assertTrue(sent[0][0].startswith("ITF-ANCHOR v1 competition seq=5"))
        self.assertIn("Telegram: надіслано", out)
        self.add(1)
        with mock.patch.object(A, "send_telegram", return_value=(False, "не налаштовано")):
            _, out, _ = run_cli("ledger-anchor", "--ledger", "competition", "--telegram")
        self.assertIn("НЕ надіслано: не налаштовано", out)

    def test_unknown_ledger_name(self):
        self.assertNotEqual(run_cli("ledger-anchor", "--ledger", "nope")[0], 0)

    def test_hint_after_writes_counts_unanchored(self):
        self.assertEqual(A.unanchored("competition", self.log), 5)
        self.anchor()
        self.add(3)
        self.assertEqual(A.unanchored("competition", self.log), 1)


class Tsa(Base):
    DIGEST = bytes(range(32))

    def token(self, digest=None, gen=b"20301231235959Z"):
        d = self.DIGEST if digest is None else digest
        return b"\x30\x82\x01\x00" + b"\x30\x03\x02\x01\x00" + A._SHA256_OID + b"\x05\x00\x04\x20" + d + b"\x02\x08" + b"\x01" * 8 + b"\x18\x0f" + gen + b"\x31\x00"

    def test_request_is_well_formed_der_with_our_digest_only(self):
        req = A.tsa_request(self.DIGEST, nonce=b"\x07" * 8)
        self.assertEqual(req[0], 0x30)
        self.assertEqual(req[1], len(req) - 2)
        self.assertIn(A._SHA256_OID + b"\x05\x00\x04\x20" + self.DIGEST, req)
        self.assertTrue(req.endswith(b"\x01\x01\xff"))

    def test_inspect_reads_digest_and_time(self):
        dg, gen = A.tsa_inspect(self.token())
        self.assertEqual((dg, gen), (self.DIGEST.hex(), "20301231235959Z"))
        self.assertEqual(A.tsa_inspect(b"garbage"), (None, None))

    def test_submit_saves_token_when_digest_matches_and_rejects_otherwise(self):
        a = self.anchor()
        good = self.token(A.tsa_digest(a))

        class R:
            def __init__(self, b):
                self.b = b

            def read(self):
                return self.b

            def __enter__(self):
                return self

            def __exit__(self, *e):
                return False
        with mock.patch("urllib.request.urlopen", return_value=R(good)):
            path, msg = A.tsa_submit("https://tsa.invalid/tsr", a)
        self.assertTrue(os.path.exists(path))
        self.assertIn("підпис не перевірено", msg)
        with mock.patch("urllib.request.urlopen", return_value=R(self.token())):
            self.assertIsNone(A.tsa_submit("https://tsa.invalid/tsr", a)[0])
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")):
            path, msg = A.tsa_submit("https://tsa.invalid/tsr", a)
        self.assertIsNone(path)
        self.assertIn("недоступна", msg)


if __name__ == "__main__":
    unittest.main()
