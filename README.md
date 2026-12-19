# LeetCode Daily Solver

A scheduled Python tool that fetches LeetCode's active daily challenge, asks Groq for a Python 3 solution, submits it from GitHub Actions, polls the judge, and retries with the failure feedback if the first solution is not accepted. The scheduled job runs on GitHub's cloud runners, so your laptop does not need to be on.

## One-time setup

1. Push this project to a GitHub repository's default branch and enable GitHub Actions. A private repository is recommended because the workflow relies on account credentials.
2. In the repository's **Settings > Secrets and variables > Actions**, add these secrets:
   - `GROQ_API_KEY`
   - `LEETCODE_SESSION`
   - `LEETCODE_CSRF_TOKEN`
3. Optional repository **Variables**:
   - `GROQ_MODEL` (default `llama-3.3-70b-versatile`)
   - `SUBMISSION_MAX_ATTEMPTS` (default `3`)
   - `SUBMISSION_TIMEOUT_SECONDS` (default `180`)
4. For local runs, copy `.env.example` to `.env`, fill it in, then install dependencies:
   ```powershell
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt -r requirements-refresh.txt
   ```
   `requirements-refresh.txt` is only needed for the cookie-refresh helper.
5. The workflow runs automatically twice daily (`13:23` and `20:23` UTC; the second run is a retry window) and can also be started manually from the **Actions** tab.

## Biweekly / when the session expires

LeetCode session cookies eventually expire. You only need to refresh them when you receive a failed-workflow notification (or proactively every couple of weeks). One command does everything:

```powershell
python refresh_session.py
```

What it does:

1. Opens a browser using the persistent `.browser-profile/` directory.
2. Lets you log in to LeetCode manually (if you are already logged in, it skips this).
3. Validates the captured cookies against LeetCode.
4. Saves `LEETCODE_SESSION` and `LEETCODE_CSRF_TOKEN` to your local `.env`.
5. Updates both GitHub Actions secrets using the `gh` CLI (if authenticated) or a GitHub token (`GH_TOKEN` / `GITHUB_TOKEN`) plus PyNaCl.
6. Triggers `daily-leetcode.yml` immediately so the current day's challenge is not missed.

If browser automation is unavailable or not installed, the script falls back to asking you to paste the full `Cookie` header from a logged-in `leetcode.com` tab. You can force that mode with `python refresh_session.py --paste`, read the header from a file with `--cookie-file cookies.txt`, or only update `.env` with `--no-github`. Use `--repo owner/name` if the git remote is not configured.

Useful options for GitHub authentication:

- `gh auth login` once (recommended; the script also uses `gh workflow run` to retrigger the workflow), or
- set `GH_TOKEN` / `GITHUB_TOKEN` with permission to update Actions secrets and dispatch workflows.

If the script cannot update GitHub automatically, it still saves valid values to `.env` and prints the repository settings URL so you can paste them there manually.

## How submissions and retries work

- The workflow restores `.state/` from the Actions cache, then atomically claims each LeetCode challenge date before submitting.
- The REST submit endpoint (`POST /problems/<slug>/submit/`) creates the submission; the judge is polled with `GET /submissions/detail/<id>/v2/check/` until it is final (including LeetCode's AI restrictions check when present).
- If the verdict is not Accepted (Wrong Answer, TLE, Runtime Error, Compile Error, Restrictions Failed, etc.), the tool asks Groq again with the failing test case/output and the previous code, up to `SUBMISSION_MAX_ATTEMPTS` attempts.
- If the submission is still judging after the timeout, the submission ID is stored as `pending` and the next run resumes polling it instead of submitting again.
- An HTTP 401/403/429 from the submit endpoint is treated as a definite rejection (usually an expired cookie/CSRF token or rate limit), so the attempt is not consumed; after refreshing the session, the next run can submit normally.
- A network error or ambiguous 5xx during submit marks the state `unknown` and stops auto-retrying to avoid duplicate submissions. If state was left as `submitting` by a crash, it is also treated as `unknown` and needs a manual LeetCode check.
- Once a challenge date is `accepted`, later runs for the same date skip it. State is saved even when a step fails (`if: always()`), and generated solution files are uploaded as workflow artifacts for 30 days.

To retry after a manual check of an `unknown` state, inspect LeetCode submissions first, then delete the corresponding `.state/<date>.json` file (or clear the state cache) before running again.

## Local usage

```powershell
# Generate a solution without submitting
python daily_submit.py

# Run the unit tests
python -m unittest -v
```

Generated solutions are saved under `solutions/` (gitignored). Never commit `.env` or `.browser-profile/`.

## Authentication, safety, and limitations

- The solution validator only accepts a single Python `class Solution` with at least one method, and rejects imports, dunder attribute access, and names such as `eval`, `exec`, and `open`.
- The session cookie is a sensitive account credential; it is stored in GitHub Actions secrets and never printed by the scripts or logs.
- LeetCode's submission API is undocumented and may change. If LeetCode requires interactive verification/CAPTCHA, the job stops rather than bypassing access controls; refresh the session in your browser.
- Check that automated submissions comply with LeetCode's terms. GitHub scheduled jobs can start late, and GitHub Actions must be enabled for the repository.
