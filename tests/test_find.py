"""An agent can find a stored credential: search, a helpful `get`, `--json`.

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
sys.modules.setdefault("keyring", types.ModuleType("keyring"))

from pipeline import claude_secrets, runner, store  # noqa: E402

STORED = [
    {"name": "OPENAI_ADMIN_KEY_COFRAME_B64", "description": "OpenAI admin key, Coframe org, base64"},
    {"name": "CROBOT_API_KEY", "description": "crobot gateway"},
    {"name": "SLACK_USER_TOKEN_B64", "description": "xoxp token of the rob-ai app"},
]


def run_cli(*argv):
    out = io.StringIO()
    code = 0
    with mock.patch.object(store, "list_secrets", return_value=STORED), \
         mock.patch.object(store, "get_secret", return_value=None), \
         mock.patch.object(claude_secrets.audit, "log"), \
         mock.patch.object(sys, "argv", ["claude-secrets", *argv]), \
         redirect_stdout(out):
        try:
            claude_secrets.main()
        except SystemExit as e:
            code = e.code
    return code, json.loads(out.getvalue())


class FindTest(unittest.TestCase):
    def test_list_takes_json_flag(self):
        code, d = run_cli("list", "--json")
        self.assertEqual((code, len(d["secrets"])), (0, 3))

    def test_list_searches_name_and_description(self):
        for word, want in [("openai", ["OPENAI_ADMIN_KEY_COFRAME_B64"]),
                           ("OPENAI_ADMIN", ["OPENAI_ADMIN_KEY_COFRAME_B64"]),
                           ("rob-ai", ["SLACK_USER_TOKEN_B64"]),
                           ("gateway", ["CROBOT_API_KEY"]),
                           ("stripe", [])]:
            with self.subTest(word=word):
                _, d = run_cli("list", word)
                self.assertEqual([s["name"] for s in d["secrets"]], want)

    def test_get_says_what_to_do(self):
        code, d = run_cli("get", "CROBOT_API_KEY")
        self.assertEqual(code, 2)
        self.assertIn("run --inject CROBOT_API_KEY=VAR", d["error"])

    def test_missing_secret_names_the_near_ones(self):
        code, d = run_cli("run", "--inject", "OPENAI_KEY=K", "--", "true")
        self.assertEqual(code, 2)
        self.assertIn("OPENAI_ADMIN_KEY_COFRAME_B64", d["error"])
        self.assertNotIn('"Secret', d["error"])


if __name__ == "__main__":
    unittest.main()
