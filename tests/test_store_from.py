"""store-from stores the producer's real value, not the sanitizer's label.

Run: python -m unittest discover -s tests
"""

import io
import json
import sys
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# The keychain is not a test fixture: stand in for the keyring module.
sys.modules.setdefault("keyring", types.ModuleType("keyring"))

from pipeline import claude_secrets, runner, store  # noqa: E402

KEYS = {
    "anthropic": "sk-ant-api03-" + "A" * 95,
    "openai": "sk-proj-" + "B" * 48,
    "github": "ghp_" + "C" * 36,
    "plain": "not-shaped-like-a-key",
}


class StoreFromTest(unittest.TestCase):
    def run_store_from(self, value):
        saved = {}
        args = types.SimpleNamespace(
            name="T", description="", inject=[], timeout=30,
            cmd=["--", sys.executable, "-c", f"print({value!r})"],
        )
        out = io.StringIO()
        with mock.patch.object(store, "list_secrets", return_value=[]), \
             mock.patch.object(store, "get_secret", return_value=None), \
             mock.patch.object(store, "set_secret",
                               side_effect=lambda n, v, description="": saved.update({n: v})), \
             mock.patch.object(claude_secrets.audit, "log"), \
             redirect_stdout(out):
            claude_secrets.cmd_store_from(args)
        return saved, out.getvalue()

    def test_a_key_shaped_value_is_stored_whole(self):
        for kind, value in KEYS.items():
            with self.subTest(kind=kind):
                saved, printed = self.run_store_from(value)
                self.assertEqual(saved.get("T"), value)
                self.assertNotIn("REDACTED", saved.get("T", ""))
                self.assertNotIn(value, printed)
                self.assertEqual(json.loads(printed)["bytes"], len(value))

    def test_run_output_is_still_sanitized(self):
        with mock.patch.object(store, "list_secrets", return_value=[]), \
             mock.patch.object(store, "get_secret", return_value=None):
            r = runner.run_with_secret(
                [], [sys.executable, "-c", f"print({KEYS['anthropic']!r})"])
        self.assertNotIn(KEYS["anthropic"], r.stdout)
        self.assertIn("[REDACTED:", r.stdout)


if __name__ == "__main__":
    unittest.main()
