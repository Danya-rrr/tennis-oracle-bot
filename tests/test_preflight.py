"""preflight: не читає секретів, не імітує успіх, помічає відсутні ключі й порожню базу."""
import os, unittest
from unittest import mock

from helpers import ModelCase, TmpCase, run_cli
from itfbot import preflight


class PreflightEmpty(TmpCase):
    def test_reports_missing_keys_and_data_without_network(self):
        with mock.patch.dict(os.environ):
            for k in ("APIFY_TOKEN", "ODDSPAPI_KEY", "TELEGRAM_TOKEN", "TELEGRAM_CHAT"):
                os.environ.pop(k, None)
            code, out, _ = run_cli("preflight")
        self.assertEqual(code, 0)
        self.assertIn("✘ Apify", out)
        self.assertIn("НЕ ПЕРЕВІРЕНО", out)
        self.assertIn("data/ порожня", out)

    def test_key_value_is_never_printed(self):
        secret = "SECRET-VALUE-12345"
        open(self.path(".oddspapi_key"), "w").write(secret)
        with mock.patch.dict(os.environ, {"APIFY_TOKEN": secret + "-env"}):
            code, out, err = run_cli("preflight")
        self.assertNotIn(secret, out + err)
        self.assertIn("✔ OddsPapi", out)
        self.assertIn("✔ Apify", out)

    def test_probe_without_key_is_skipped_not_faked(self):
        with mock.patch.dict(os.environ):
            for k in ("ODDSPAPI_KEY", "TELEGRAM_TOKEN", "TELEGRAM_CHAT"):
                os.environ.pop(k, None)
            code, out, _ = run_cli("preflight", "--probe-odds", "--probe-tg")
        self.assertEqual(code, 0)
        self.assertIn("ключа немає, перевірку пропущено", out)
        self.assertIn("токена або чату немає", out)


class PreflightWithModel(ModelCase):
    def test_model_present_is_seen(self):
        rows, problems = preflight.collect()
        txt = "\n".join(rows)
        self.assertIn("model.json", txt)
        self.assertNotIn("model.json немає", " ".join(problems))


if __name__ == "__main__":
    unittest.main()
