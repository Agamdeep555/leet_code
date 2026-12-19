import tempfile
import unittest
from pathlib import Path

from daily_submit import (
    LeetCodeClient,
    ManualCheckRequired,
    SubmissionAmbiguousError,
    SubmissionPendingError,
    SubmissionRejected,
    claim_daily_run,
    extract_solution,
    format_verdict_feedback,
    load_state,
    parse_verdict,
    process_challenge,
)


def make_challenge(date="2026-12-19", slug="sample-problem"):
    return {
        "date": date,
        "link": f"/problems/{slug}/",
        "question": {
            "questionId": "2093",
            "questionFrontendId": "1961",
            "title": "Sample Problem",
            "titleSlug": slug,
            "content": "<p>Solve it.</p>",
            "difficulty": "Easy",
            "codeSnippets": [
                {
                    "lang": "Python3",
                    "langSlug": "python3",
                    "code": "class Solution:\n    def solve(self):\n        pass\n",
                }
            ],
        },
    }


def verdict(status_msg="Accepted", status_code=10):
    accepted = status_code == 10
    details = {}
    if not accepted:
        details = {
            "last_testcase": "[1,2]",
            "code_output": "0",
            "expected_output": "1",
        }
    return {
        "accepted": accepted,
        "status_code": status_code,
        "status_msg": status_msg,
        "details": details,
    }


class FakeClient:
    def __init__(self, verdicts=None, submit_errors=None):
        self.verdicts = list(verdicts or [])
        self.submit_errors = list(submit_errors or [])
        self.submissions = []
        self.checks = []

    def submit_solution(self, slug, question_id, code):
        if self.submit_errors:
            raise self.submit_errors.pop(0)
        self.submissions.append((slug, question_id, code))
        return f"sub-{len(self.submissions)}"

    def wait_for_verdict(self, submission_id):
        self.checks.append(submission_id)
        item = self.verdicts.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class DailySubmitTests(unittest.TestCase):
    def test_claim_prevents_a_second_submission_for_same_challenge_date(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            state_dir = Path(temporary_directory)
            first_claim = claim_daily_run(state_dir, "2026-12-19", "sample-problem")
            second_claim = claim_daily_run(state_dir, "2026-12-19", "sample-problem")

            self.assertIsNotNone(first_claim)
            self.assertIsNone(second_claim)

    def test_extract_solution_accepts_a_solution_class(self):
        code = extract_solution("```python\nclass Solution:\n    def solve(self):\n        return 1\n```\n")

        self.assertIn("class Solution:", code)

    def test_extract_solution_rejects_imports(self):
        with self.assertRaisesRegex(ValueError, "must not contain imports"):
            extract_solution("class Solution:\n    import os\n    def solve(self):\n        return 1\n")

    def test_extract_solution_rejects_dunder_namespace_access(self):
        with self.assertRaisesRegex(ValueError, "disallowed name"):
            extract_solution("class Solution:\n    def solve(self):\n        return __builtins__\n")

    def test_extract_solution_rejects_extra_top_level_definitions(self):
        with self.assertRaisesRegex(ValueError, "only a class named Solution"):
            extract_solution("class Solution:\n    def solve(self):\n        return 1\n\nx = 1\n")

    def test_parse_verdict_waits_for_pending_and_ai_review(self):
        self.assertIsNone(parse_verdict({"state": "PENDING"}))
        self.assertIsNone(
            parse_verdict({"state": "SUCCESS", "ai_state": "STARTED", "status_code": None})
        )

        result = parse_verdict({"state": "SUCCESS", "status_code": 10, "status_msg": "Accepted"})

        self.assertIsNotNone(result)
        self.assertTrue(result["accepted"])

    def test_parse_verdict_detects_wrong_answer_and_details(self):
        result = parse_verdict(
            {
                "state": "SUCCESS",
                "status_code": 11,
                "status_msg": "Wrong Answer",
                "last_testcase": "[1]",
                "code_output": "0",
                "expected_output": "1",
            }
        )

        self.assertIsNotNone(result)
        self.assertFalse(result["accepted"])
        self.assertEqual(result["details"]["last_testcase"], "[1]")

    def test_wait_for_verdict_polls_until_final(self):
        class PollingClient(LeetCodeClient):
            def __init__(self):
                super().__init__(None, poll_interval=0, timeout=10, sleep=lambda _: None)
                self.payloads = [
                    {"state": "PENDING"},
                    {"state": "SUCCESS", "status_code": 10, "status_msg": "Accepted"},
                ]

            def _check_once(self, submission_id):
                return self.payloads.pop(0)

        result = PollingClient().wait_for_verdict("123")

        self.assertTrue(result["accepted"])

    def test_wait_for_verdict_times_out_with_pending_error(self):
        class SlowClient(LeetCodeClient):
            def __init__(self):
                super().__init__(None, poll_interval=0, timeout=0, sleep=lambda _: None)

            def _check_once(self, submission_id):
                return {"state": "PENDING"}

        with self.assertRaises(SubmissionPendingError):
            SlowClient().wait_for_verdict("123")

    def test_format_verdict_feedback_includes_failure_context(self):
        feedback = format_verdict_feedback(
            verdict("Wrong Answer", 11),
            "class Solution:\n    pass\n",
        )

        self.assertIn("Wrong Answer", feedback)
        self.assertIn("Failing input", feedback)
        self.assertIn("Previous code", feedback)

    def test_process_challenge_retries_with_feedback_then_accepts(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            state_dir = root / ".state"
            solutions_dir = root / "solutions"
            client = FakeClient(verdicts=[verdict("Wrong Answer", 11), verdict()])
            solve_calls = []

            def solve(challenge, feedback):
                solve_calls.append(feedback)
                return f"class Solution:\n    def solve(self):\n        return {len(solve_calls)}\n"

            state = process_challenge(
                make_challenge(),
                client,
                solve,
                state_dir=state_dir,
                solutions_dir=solutions_dir,
                max_attempts=3,
            )

            self.assertEqual(state["status"], "accepted")
            self.assertEqual(len(state["attempts"]), 2)
            self.assertEqual(len(client.submissions), 2)
            self.assertEqual(len(solve_calls), 2)
            self.assertEqual(solve_calls[0], "")
            self.assertIn("Wrong Answer", solve_calls[1])
            self.assertIn("Failing input", solve_calls[1])
            self.assertTrue((solutions_dir / "2026-12-19_sample-problem.py").exists())
            self.assertEqual(client.submissions[0][1], "2093")

    def test_process_challenge_skips_already_accepted_challenge(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            state_dir = root / ".state"
            solutions_dir = root / "solutions"

            def solve(challenge, feedback):
                return "class Solution:\n    def solve(self):\n        return 1\n"

            process_challenge(
                make_challenge(),
                FakeClient(verdicts=[verdict()]),
                solve,
                state_dir=state_dir,
                solutions_dir=solutions_dir,
            )
            second_client = FakeClient()
            solve_calls = []

            state = process_challenge(
                make_challenge(),
                second_client,
                lambda challenge, feedback: solve_calls.append(feedback),
                state_dir=state_dir,
                solutions_dir=solutions_dir,
            )

            self.assertEqual(state["status"], "accepted")
            self.assertEqual(second_client.submissions, [])
            self.assertEqual(solve_calls, [])

    def test_rejected_submission_is_retryable_without_consuming_an_attempt(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            state_dir = root / ".state"
            solutions_dir = root / "solutions"
            solve = lambda challenge, feedback: "class Solution:\n    def solve(self):\n        return 1\n"

            with self.assertRaises(SubmissionRejected):
                process_challenge(
                    make_challenge(),
                    FakeClient(submit_errors=[SubmissionRejected("HTTP 403")]),
                    solve,
                    state_dir=state_dir,
                    solutions_dir=solutions_dir,
                )
            state = load_state(state_dir / "2026-12-19.json")
            self.assertEqual(state["status"], "retrying")
            self.assertEqual(state["attempts"], [])

            client = FakeClient(verdicts=[verdict()])
            state = process_challenge(
                make_challenge(),
                client,
                solve,
                state_dir=state_dir,
                solutions_dir=solutions_dir,
            )
            self.assertEqual(state["status"], "accepted")
            self.assertEqual(len(client.submissions), 1)

    def test_ambiguous_submission_marks_unknown_and_does_not_resubmit(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            state_dir = root / ".state"
            solutions_dir = root / "solutions"
            solve = lambda challenge, feedback: "class Solution:\n    def solve(self):\n        return 1\n"

            with self.assertRaises(ManualCheckRequired):
                process_challenge(
                    make_challenge(),
                    FakeClient(submit_errors=[SubmissionAmbiguousError("network reset")]),
                    solve,
                    state_dir=state_dir,
                    solutions_dir=solutions_dir,
                )
            state = load_state(state_dir / "2026-12-19.json")
            self.assertEqual(state["status"], "unknown")

            second_client = FakeClient(verdicts=[verdict()])
            with self.assertRaises(ManualCheckRequired):
                process_challenge(
                    make_challenge(),
                    second_client,
                    solve,
                    state_dir=state_dir,
                    solutions_dir=solutions_dir,
                )
            self.assertEqual(second_client.submissions, [])

    def test_pending_submission_resumes_without_resubmitting(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            state_dir = root / ".state"
            solutions_dir = root / "solutions"
            solve = lambda challenge, feedback: "class Solution:\n    def solve(self):\n        return 1\n"

            with self.assertRaises(SubmissionPendingError):
                process_challenge(
                    make_challenge(),
                    FakeClient(
                        verdicts=[SubmissionPendingError("still judging")],
                    ),
                    solve,
                    state_dir=state_dir,
                    solutions_dir=solutions_dir,
                )
            state = load_state(state_dir / "2026-12-19.json")
            self.assertEqual(state["status"], "pending")
            self.assertEqual(state["currentSubmissionId"], "sub-1")

            second_client = FakeClient(verdicts=[verdict()])
            solve_calls = []
            state = process_challenge(
                make_challenge(),
                second_client,
                lambda challenge, feedback: solve_calls.append(feedback),
                state_dir=state_dir,
                solutions_dir=solutions_dir,
            )
            self.assertEqual(state["status"], "accepted")
            self.assertEqual(second_client.submissions, [])
            self.assertEqual(second_client.checks, ["sub-1"])
            self.assertEqual(solve_calls, [])

    def test_gives_up_after_max_attempts(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            state_dir = root / ".state"
            solutions_dir = root / "solutions"
            client = FakeClient(
                verdicts=[verdict("Wrong Answer", 11), verdict("Time Limit Exceeded", 14)]
            )
            solve = lambda challenge, feedback: "class Solution:\n    def solve(self):\n        return 1\n"

            with self.assertRaisesRegex(RuntimeError, "Gave up"):
                process_challenge(
                    make_challenge(),
                    client,
                    solve,
                    state_dir=state_dir,
                    solutions_dir=solutions_dir,
                    max_attempts=2,
                )
            state = load_state(state_dir / "2026-12-19.json")
            self.assertEqual(state["status"], "failed")
            self.assertEqual(len(state["attempts"]), 2)
            self.assertEqual(len(client.submissions), 2)


if __name__ == "__main__":
    unittest.main()
