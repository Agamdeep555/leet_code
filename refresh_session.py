#!/usr/bin/env python3
"""Refresh LeetCode credentials locally and in GitHub Actions secrets.

Default flow (lowest interaction):
  1. Opens a browser with a persistent profile in .browser-profile/.
  2. Waits for you to log in to LeetCode.
  3. Validates the captured cookies.
  4. Saves them to .env.
  5. Updates GitHub Actions secrets with the `gh` CLI or GitHub API.
  6. Triggers the daily workflow so today's challenge is not missed.

If browser automation is unavailable it falls back to pasting the Cookie header.
"""
import argparse
import base64
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parent
ENV_PATH = ROOT / ".env"
PROFILE_DIR = ROOT / ".browser-profile"
WORKFLOW_FILE = "daily-leetcode.yml"


def parse_cookie_input(raw):
    """Extract LEETCODE_SESSION and csrftoken from a pasted Cookie header."""
    text = (raw or "").strip()
    if not text:
        raise ValueError("No cookie value was provided.")
    if text.lower().startswith("cookie:"):
        text = text.split(":", 1)[1].strip()
    parts = [part.strip() for part in re.split(r"[;\r\n]+", text) if part.strip()]
    cookies = {}
    for part in parts:
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        cookies[name.strip()] = value.strip().strip('"')
    session_cookie = cookies.get("LEETCODE_SESSION", "").strip()
    csrf_token = (
        cookies.get("csrftoken")
        or cookies.get("csrf_token")
        or cookies.get("LEETCODE_CSRF_TOKEN")
        or ""
    ).strip()
    if not session_cookie:
        raise ValueError(
            "LEETCODE_SESSION was not found. Paste the full Cookie header from a logged-in "
            "leetcode.com tab (it must include LEETCODE_SESSION and csrftoken)."
        )
    if not csrf_token:
        raise ValueError(
            "csrftoken was not found. Paste the full Cookie header from a logged-in "
            "leetcode.com tab (it must include LEETCODE_SESSION and csrftoken)."
        )
    return session_cookie, csrf_token


def validate_credentials(session_cookie, csrf_token):
    from daily_submit import LeetCodeClient, create_leetcode_session

    session = create_leetcode_session(session_cookie, csrf_token)
    client = LeetCodeClient(session)
    return client.whoami()


def update_env_file(path, values):
    path = Path(path)
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    seen = set()
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            continue
        key = line.split("=", 1)[0].strip()
        if key in values:
            lines[index] = f"{key}={values[key]}"
            seen.add(key)
    for key, value in values.items():
        if key not in seen:
            lines.append(f"{key}={value}")
    temporary_path = path.with_name(path.name + ".tmp")
    temporary_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    temporary_path.replace(path)


def _cookie_map(context):
    try:
        cookies = context.cookies("https://leetcode.com")
    except Exception:
        return {}
    return {cookie["name"]: cookie["value"] for cookie in cookies}


def capture_with_browser(timeout_seconds=600):
    """Open a persistent browser profile and wait for a valid LeetCode login."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Playwright is not installed; using manual cookie paste instead.")
        print("Optional one-time install: pip install -r requirements-refresh.txt")
        return None

    from daily_submit import AuthenticationError

    with sync_playwright() as playwright:
        context = None
        launch_errors = []
        for channel in ("chrome", "msedge", None):
            try:
                launch_options = {
                    "user_data_dir": str(PROFILE_DIR),
                    "headless": False,
                }
                if channel:
                    launch_options["channel"] = channel
                context = playwright.chromium.launch_persistent_context(**launch_options)
                break
            except Exception as error:  # try the next installed browser
                launch_errors.append(f"{channel or 'chromium'}: {error}")
        if context is None:
            print("Could not launch a browser automatically.")
            for line in launch_errors:
                print(f"  {line}")
            print("Optional one-time install: playwright install chromium")
            return None

        try:
            page = context.pages[0] if context.pages else context.new_page()
            try:
                page.goto(
                    "https://leetcode.com/accounts/login/",
                    wait_until="domcontentloaded",
                    timeout=60000,
                )
            except Exception as error:
                print(f"Could not fully load the LeetCode login page: {error}")

            initial = _cookie_map(context)
            old_session = initial.get("LEETCODE_SESSION")
            if old_session and initial.get("csrftoken"):
                try:
                    username = validate_credentials(old_session, initial["csrftoken"])
                    print(f"Existing browser session is valid for {username}.")
                    return old_session, initial["csrftoken"]
                except AuthenticationError:
                    pass
                except Exception as error:
                    print(f"Could not validate the existing browser session yet: {error}")

            print("Log in to LeetCode in the opened browser window.")
            print(
                f"Waiting up to {max(1, timeout_seconds // 60)} minutes for a valid session "
                "(close the browser or press Ctrl+C to cancel)..."
            )
            deadline = time.monotonic() + timeout_seconds
            checked_sessions = set()
            while time.monotonic() < deadline:
                if not context.pages:
                    return None
                time.sleep(2)
                cookies = _cookie_map(context)
                session_cookie = cookies.get("LEETCODE_SESSION")
                csrf_token = cookies.get("csrftoken")
                if not session_cookie or not csrf_token:
                    continue
                if session_cookie == old_session or session_cookie in checked_sessions:
                    continue
                checked_sessions.add(session_cookie)
                try:
                    username = validate_credentials(session_cookie, csrf_token)
                except AuthenticationError:
                    continue
                except Exception as error:
                    print(f"Could not validate session yet: {error}")
                    checked_sessions.discard(session_cookie)
                    continue
                print(f"Captured valid LeetCode session for {username}.")
                return session_cookie, csrf_token
            print("Timed out waiting for a LeetCode login.")
            return None
        finally:
            try:
                context.close()
            except Exception:
                pass


def _read_cookie_from_stdin(prompt=True):
    if not sys.stdin.isatty():
        raw = sys.stdin.read()
        if raw.strip():
            return raw
    if prompt:
        print(
            "Paste the full Cookie header from a logged-in leetcode.com tab "
            "(one line, containing LEETCODE_SESSION and csrftoken), then press Enter:"
        )
    return input().strip()


def find_repo(explicit_repo=None):
    if explicit_repo:
        return explicit_repo.strip()
    env_repo = os.getenv("GITHUB_REPOSITORY", "").strip()
    if env_repo:
        return env_repo
    try:
        remote = subprocess.check_output(
            ["git", "remote", "get-url", "origin"],
            cwd=ROOT,
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        return None
    match = re.search(r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?$", remote)
    return match.group(1) if match else None


def find_github_token():
    for name in ("GH_TOKEN", "GITHUB_TOKEN"):
        value = os.getenv(name, "").strip()
        if value:
            return value
    gh = shutil.which("gh")
    if gh:
        try:
            result = subprocess.run(
                [gh, "auth", "token"],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
        except Exception:
            result = None
        if result and result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    return None


def _gh_authenticated(gh):
    try:
        result = subprocess.run(
            [gh, "auth", "status"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
            check=False,
        )
    except Exception:
        return False
    return result.returncode == 0


def _update_secrets_with_gh(gh, repo, values):
    for name, value in values.items():
        result = subprocess.run(
            [gh, "secret", "set", name, "--repo", repo],
            input=value,
            text=True,
            capture_output=True,
            timeout=60,
            check=False,
        )
        if result.returncode != 0:
            message = (result.stderr or result.stdout or "").strip()
            raise RuntimeError(f"`gh secret set {name}` failed: {message}")


def _github_headers(token):
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _update_secrets_with_api(repo, token, values):
    import requests
    from nacl import encoding, public

    headers = _github_headers(token)
    key_response = requests.get(
        f"https://api.github.com/repos/{repo}/actions/secrets/public-key",
        headers=headers,
        timeout=30,
    )
    if key_response.status_code != 200:
        raise RuntimeError(
            f"GitHub API returned HTTP {key_response.status_code} while reading the secrets key: "
            f"{key_response.text[:300]}"
        )
    key_data = key_response.json()
    sealed_box = public.SealedBox(
        public.PublicKey(key_data["key"].encode("utf-8"), encoding.Base64Encoder())
    )
    for name, value in values.items():
        encrypted_value = base64.b64encode(sealed_box.encrypt(value.encode("utf-8"))).decode("ascii")
        response = requests.put(
            f"https://api.github.com/repos/{repo}/actions/secrets/{name}",
            headers=headers,
            json={"encrypted_value": encrypted_value, "key_id": key_data["key_id"]},
            timeout=30,
        )
        if response.status_code not in (201, 204):
            raise RuntimeError(
                f"GitHub API returned HTTP {response.status_code} while setting {name}: "
                f"{response.text[:300]}"
            )


def update_github_secrets(repo, values):
    gh = shutil.which("gh")
    if gh and _gh_authenticated(gh):
        _update_secrets_with_gh(gh, repo, values)
        return "gh"
    token = find_github_token()
    if token:
        try:
            _update_secrets_with_api(repo, token, values)
        except ImportError as error:
            raise RuntimeError(
                "PyNaCl is required to update GitHub secrets without the gh CLI. "
                "Run `pip install -r requirements-refresh.txt`."
            ) from error
        return "api"
    raise RuntimeError(
        "No GitHub authentication found. Run `gh auth login`, set GH_TOKEN, "
        "or set the secrets manually in repository settings."
    )


def trigger_workflow(repo, method):
    if method == "gh":
        gh = shutil.which("gh")
        result = subprocess.run(
            [gh, "workflow", "run", WORKFLOW_FILE, "--repo", repo],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError((result.stderr or result.stdout or "").strip())
        return

    import requests

    token = find_github_token()
    if not token:
        raise RuntimeError("No GitHub token available to dispatch the workflow.")
    headers = _github_headers(token)
    repo_response = requests.get(f"https://api.github.com/repos/{repo}", headers=headers, timeout=30)
    if repo_response.status_code != 200:
        raise RuntimeError(f"Could not read repository info (HTTP {repo_response.status_code}).")
    default_branch = repo_response.json().get("default_branch") or "main"
    dispatch = requests.post(
        f"https://api.github.com/repos/{repo}/actions/workflows/{WORKFLOW_FILE}/dispatches",
        headers=headers,
        json={"ref": default_branch},
        timeout=30,
    )
    if dispatch.status_code != 204:
        raise RuntimeError(
            f"GitHub API returned HTTP {dispatch.status_code}: {dispatch.text[:300]}"
        )


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Refresh LeetCode credentials and update GitHub Actions secrets."
    )
    parser.add_argument("--paste", action="store_true", help="Skip the browser and paste a Cookie header.")
    parser.add_argument("--cookie-file", type=Path, help="Read the Cookie header from a file.")
    parser.add_argument("--repo", help="GitHub repository as owner/name (default: git origin or GITHUB_REPOSITORY).")
    parser.add_argument("--no-github", action="store_true", help="Only update the local .env file.")
    parser.add_argument("--no-dispatch", action="store_true", help="Do not trigger the daily workflow.")
    parser.add_argument(
        "--browser-timeout",
        type=int,
        default=600,
        help="Seconds to wait for browser login (default: 600).",
    )
    args = parser.parse_args(argv)

    session_cookie = csrf_token = None
    if args.cookie_file:
        try:
            session_cookie, csrf_token = parse_cookie_input(
                args.cookie_file.read_text(encoding="utf-8")
            )
        except (OSError, ValueError) as error:
            print(f"Error: {error}", file=sys.stderr)
            return 1
    elif not args.paste:
        captured = capture_with_browser(args.browser_timeout)
        if captured:
            session_cookie, csrf_token = captured

    if not session_cookie or not csrf_token:
        try:
            raw = _read_cookie_from_stdin(prompt=True)
            session_cookie, csrf_token = parse_cookie_input(raw)
        except (EOFError, KeyboardInterrupt):
            print("\nCancelled.", file=sys.stderr)
            return 130
        except ValueError as error:
            print(f"Error: {error}", file=sys.stderr)
            return 1

    try:
        username = validate_credentials(session_cookie, csrf_token)
    except Exception as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    print(f"LeetCode session is valid for {username}.")

    values = {
        "LEETCODE_SESSION": session_cookie,
        "LEETCODE_CSRF_TOKEN": csrf_token,
    }
    update_env_file(ENV_PATH, values)
    print(f"Saved credentials to {ENV_PATH.name}.")

    if args.no_github:
        return 0

    repo = find_repo(args.repo)
    if not repo:
        print(
            "Error: could not determine the GitHub repository. Pass --repo owner/name "
            "or configure a git origin remote.",
            file=sys.stderr,
        )
        return 1

    try:
        method = update_github_secrets(repo, values)
    except Exception as error:
        print(f"Error: could not update GitHub Actions secrets automatically: {error}", file=sys.stderr)
        print(
            f"Open https://github.com/{repo}/settings/secrets/actions and set "
            "LEETCODE_SESSION and LEETCODE_CSRF_TOKEN from your local .env file.",
            file=sys.stderr,
        )
        return 1
    print(f"Updated GitHub Actions secrets in {repo}.")

    if not args.no_dispatch:
        try:
            trigger_workflow(repo, method)
            print("Triggered the daily-leetcode workflow to catch today's challenge.")
        except Exception as error:
            print(f"Warning: could not trigger the workflow automatically: {error}", file=sys.stderr)
            print(
                f"Start it manually from https://github.com/{repo}/actions/workflows/{WORKFLOW_FILE}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
