"""База знань docs/knowledge/ не відстає від коду (tools/kb_check.py)."""
import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import kb_check


class KnowledgeBaseTests(unittest.TestCase):
    def test_links_modules_and_imports_match_code(self):
        self.assertEqual(kb_check.check(), [])


if __name__ == "__main__":
    unittest.main()
