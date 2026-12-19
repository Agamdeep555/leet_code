import tempfile
import unittest
from pathlib import Path

from refresh_session import parse_cookie_input, update_env_file


class RefreshSessionTests(unittest.TestCase):
    def test_parse_cookie_header_extracts_session_and_csrf(self):
        raw = (
            "Cookie: _ga=GA1.2.3; csrftoken=abc123; LEETCODE_SESSION=session-value; "
            "OTHER=1"
        )

        session_cookie, csrf_token = parse_cookie_input(raw)

        self.assertEqual(session_cookie, "session-value")
        self.assertEqual(csrf_token, "abc123")

    def test_parse_cookie_input_accepts_multiline_cookie_pairs(self):
        raw = "LEETCODE_SESSION=session-value\ncsrftoken=abc123\n"

        session_cookie, csrf_token = parse_cookie_input(raw)

        self.assertEqual(session_cookie, "session-value")
        self.assertEqual(csrf_token, "abc123")

    def test_parse_cookie_input_rejects_missing_session(self):
        with self.assertRaisesRegex(ValueError, "LEETCODE_SESSION"):
            parse_cookie_input("csrftoken=abc123")

    def test_parse_cookie_input_rejects_missing_csrf(self):
        with self.assertRaisesRegex(ValueError, "csrftoken"):
            parse_cookie_input("LEETCODE_SESSION=session-value")

    def test_update_env_file_updates_existing_and_appends_missing(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            env_path = Path(temporary_directory) / ".env"
            env_path.write_text(
                "# comment\nGROQ_API_KEY=keep\nLEETCODE_SESSION=old\n",
                encoding="utf-8",
            )

            update_env_file(
                env_path,
                {"LEETCODE_SESSION": "new-session", "LEETCODE_CSRF_TOKEN": "new-csrf"},
            )

            content = env_path.read_text(encoding="utf-8")
            self.assertIn("# comment\n", content)
            self.assertIn("GROQ_API_KEY=keep\n", content)
            self.assertIn("LEETCODE_SESSION=new-session\n", content)
            self.assertIn("LEETCODE_CSRF_TOKEN=new-csrf\n", content)
            self.assertNotIn("LEETCODE_SESSION=old", content)


if __name__ == "__main__":
    unittest.main()
