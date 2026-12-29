import argparse
import json
import os
import random
import re
import sys
import time
from pathlib import Path

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
DEFAULT_VIEWPORT = {"width": 1280, "height": 900}
IG_HOME_URL = "https://www.instagram.com/"
IG_CAPTION_MAX_LEN = 2200
CONFIRM_TIMEOUT_SECONDS = 180


# =========================================================
# SAFE LOGGING & SECRET HELPERS (NEVER PRINT COOKIES/SECRETS)
# =========================================================

def _clean_key(value):
    return str(value or "").strip().lower()


def _human_delay(min_s=0.9, max_s=2.1):
    time.sleep(random.uniform(min_s, max_s))


def load_ig_accounts():
    """Parse IG_ACCOUNTS_JSON safely without ever logging its contents."""
    raw = os.environ.get("IG_ACCOUNTS_JSON", "").strip()
    if not raw:
        return None, "IG_ACCOUNTS_JSON environment variable is empty or not set."

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as err:
        return None, f"IG_ACCOUNTS_JSON is invalid JSON (line {err.lineno}, col {err.colno})."

    if not isinstance(parsed, list):
        return None, "IG_ACCOUNTS_JSON must be a JSON array of account objects."

    return parsed, ""


def find_ig_account(channel_key, accounts=None):
    """Strict exact match on channel_key. Never falls back to another account."""
    target = _clean_key(channel_key)
    if not target:
        return None, "Empty channel_key provided."

    if accounts is None:
        accounts, err = load_ig_accounts()
        if accounts is None:
            return None, err

    matches = [
        item for item in accounts
        if isinstance(item, dict) and _clean_key(item.get("channel_key")) == target
    ]

    if not matches:
        return None, f"No Instagram account mapped for channel_key='{target}'."
    if len(matches) > 1:
        return None, f"Duplicate entries found in IG_ACCOUNTS_JSON for channel_key='{target}' — refusing to guess."

    account = matches[0]
    cookies = account.get("cookies")
    if not isinstance(cookies, list) or not cookies:
        return None, f"Instagram cookies missing or empty for channel_key='{target}'."

    return account, ""


def has_ig_account(channel_key):
    """Lightweight check used by parse_and_upload.py before staging an MP4."""
    account, _err = find_ig_account(channel_key)
    return account is not None


def normalize_cookies(raw_cookies):
    """
    Normalize browser-exported cookie JSON (Cookie-Editor, EditThisCookie, etc.)
    into Playwright add_cookies() format. Ensures Instagram domains start with
    '.instagram.com' and normalizes sameSite to Strict / Lax / None.
    """
    normalized = []

    for c in raw_cookies or []:
        if not isinstance(c, dict):
            continue

        name = str(c.get("name", "")).strip()
        value = c.get("value")
        if not name or value is None:
            continue

        raw_domain = str(c.get("domain", ".instagram.com")).strip().lower().lstrip(".")
        if not raw_domain:
            raw_domain = "instagram.com"

        # Keep only Instagram-scoped cookies and normalize domain to .instagram.com
        if raw_domain == "instagram.com" or raw_domain.endswith(".instagram.com"):
            domain = ".instagram.com"
        else:
            continue

        raw_same_site = str(c.get("sameSite", "")).strip().lower()
        if raw_same_site in ("strict",):
            same_site = "Strict"
        elif raw_same_site in ("none", "no_restriction"):
            same_site = "None"
        else:
            same_site = "Lax"

        secure = bool(c.get("secure", True))
        if same_site == "None":
            secure = True

        entry = {
            "name": name,
            "value": str(value),
            "domain": domain,
            "path": str(c.get("path") or "/"),
            "httpOnly": bool(c.get("httpOnly", False)),
            "secure": secure,
            "sameSite": same_site,
        }

        is_session = bool(c.get("session", False))
        expires = c.get("expires", c.get("expirationDate"))
        if not is_session and expires is not None:
            try:
                exp_val = float(expires)
                if exp_val > 0:
                    entry["expires"] = int(exp_val)
            except (TypeError, ValueError):
                pass

        normalized.append(entry)

    return normalized


def write_result(result_path, payload):
    if not result_path:
        return
    try:
        out = Path(result_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as err:
        print(f"Warning: could not write result JSON: {err}")


def save_debug_screenshot(page, debug_dir, channel_key, label):
    safe_key = re.sub(r"[^a-zA-Z0-9_-]+", "_", _clean_key(channel_key)) or "unknown"
    safe_label = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(label or "error"))
    out_dir = Path(debug_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    shot_path = out_dir / f"ig_fail_{safe_key}_{safe_label}.png"
    try:
        page.screenshot(path=str(shot_path), full_page=True, timeout=15000)
        print(f"Debug screenshot saved: {shot_path}")
        return str(shot_path)
    except Exception as err:
        print(f"Could not save debug screenshot: {err}")
        return ""


# =========================================================
# PLAYWRIGHT UI HELPERS
# =========================================================

def _try_click_first(page, locators, timeout_ms=5000, description="element"):
    for loc in locators:
        try:
            target = loc.first
            target.wait_for(state="visible", timeout=timeout_ms)
            _human_delay(0.4, 0.9)
            target.click(timeout=timeout_ms)
            print(f"Clicked: {description}")
            return True
        except Exception:
            continue
    return False


def _dismiss_optional_popups(page):
    """Dismiss cookie consent, 'Save Info', or notification dialogs if shown."""
    button_labels = [
        "Decline optional cookies",
        "Only allow essential cookies",
        "Allow all cookies",
        "Not now",
        "Not Now",
        "Cancel",
    ]
    for label in button_labels:
        try:
            btn = page.get_by_role("button", name=re.compile(rf"^{re.escape(label)}$", re.I)).first
            if btn.is_visible(timeout=1200):
                btn.click(timeout=3000)
                print(f"Dismissed popup: {label}")
                _human_delay(0.6, 1.2)
        except Exception:
            continue


def _is_logged_out_or_challenged(page):
    url = (page.url or "").lower()
    blocked_markers = ("/accounts/login", "/challenge", "/checkpoint", "/two_factor", "/suspended", "/consent")
    if any(m in url for m in blocked_markers):
        return True, f"Redirected to auth/checkpoint URL: {url.split('?')[0]}"

    try:
        if page.locator('input[name="username"]').first.is_visible(timeout=1500):
            return True, "Login username input visible."
    except Exception:
        pass

    try:
        if page.locator('input[name="password"]').first.is_visible(timeout=800):
            return True, "Login password input visible."
    except Exception:
        pass

    try:
        body_text = (page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 1200)") or "").lower()
        for phrase in (
            "suspicious login",
            "unusual login",
            "confirm it's you",
            "verify your account",
            "enter the code we sent",
            "we suspended your account",
            "help us confirm you own this account",
        ):
            if phrase in body_text:
                return True, f"Verification/challenge prompt detected: {phrase}"
    except Exception:
        pass

    return False, ""


def _log_page_diagnostics(page):
    """Print sanitized page info (URL path, title, visible labels) — never cookies or inputs."""
    try:
        safe_url = (page.url or "").split("?")[0]
        title = page.title() or ""
        info = page.evaluate("""() => {
            const labels = [];
            for (const el of document.querySelectorAll('a[aria-label], button[aria-label], svg[aria-label], [role="button"]')) {
                const lbl = (el.getAttribute('aria-label') || el.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 40);
                if (lbl && !labels.includes(lbl)) labels.push(lbl);
                if (labels.length >= 20) break;
            }
            const snippet = ((document.body && document.body.innerText) || '').trim().replace(/\\s+/g, ' ').slice(0, 220);
            return { labels, snippet };
        }""")
        print(f"Page diagnostics | url={safe_url} | title={title!r}")
        print(f"Visible labels: {info.get('labels', [])}")
        print(f"Body snippet: {info.get('snippet', '')!r}")
    except Exception as err:
        print(f"Diagnostics failed: {err}")


def _handle_reels_notice_and_crop(page):
    """Handle 'Video posts are now shared as reels' OK dialog and prefer 9:16/Original crop."""
    # Optional Reels announcement popup
    try:
        ok_btn = page.get_by_role("button", name=re.compile(r"^ok$", re.I)).first
        if ok_btn.is_visible(timeout=3000):
            ok_btn.click(timeout=4000)
            print("Dismissed Reels info dialog.")
            _human_delay(0.6, 1.2)
    except Exception:
        pass

    # Crop selection: try keeping Original or 9:16 if crop menu is available
    crop_clicked = _try_click_first(
        page,
        [
            page.locator('button:has(svg[aria-label="Select crop"])'),
            page.get_by_role("button", name=re.compile(r"select crop", re.I)),
            page.locator('svg[aria-label="Select crop"]'),
        ],
        timeout_ms=3000,
        description="Select crop",
    )
    if crop_clicked:
        _human_delay(0.5, 1.0)
        picked = _try_click_first(
            page,
            [
                page.get_by_role("button", name=re.compile(r"^9:16$", re.I)),
                page.get_by_text(re.compile(r"^9:16$", re.I)),
                page.get_by_role("button", name=re.compile(r"^original$", re.I)),
                page.get_by_text(re.compile(r"^original$", re.I)),
            ],
            timeout_ms=2500,
            description="Crop ratio (9:16 / Original)",
        )
        if not picked:
            print("Crop option not clicked; keeping Instagram default.")
        _human_delay(0.6, 1.2)


def _enter_caption(page, caption):
    caption = str(caption or "").strip()[:IG_CAPTION_MAX_LEN]
    if not caption:
        print("Caption is empty; skipping caption entry.")
        return True

    selectors = [
        page.locator('div[aria-label*="Write a caption" i]'),
        page.locator('div[role="textbox"][contenteditable="true"]'),
        page.locator('textarea[aria-label*="caption" i]'),
    ]
    for loc in selectors:
        try:
            box = loc.first
            box.wait_for(state="visible", timeout=10000)
            box.click(timeout=5000)
            _human_delay(0.4, 0.9)
            # insert_text handles Hindi/Unicode, emojis, newlines, and #hashtags reliably
            try:
                page.keyboard.insert_text(caption)
            except Exception:
                box.fill(caption)
            _human_delay(0.8, 1.5)
            print(f"Entered caption ({len(caption)} chars).")
            return True
        except Exception:
            continue
    return False


def _capture_reel_url(page, ig_username):
    """Best-effort fetch of the newly published Instagram Reel permalink."""
    try:
        href = page.evaluate("""() => {
            const links = Array.from(document.querySelectorAll('a[href*="/reel/"], a[href*="/p/"]'));
            for (const a of links) {
                const h = a.getAttribute('href') || '';
                if (h.includes('/reel/')) return h;
            }
            for (const a of links) {
                const h = a.getAttribute('href') || '';
                if (h.includes('/p/')) return h;
            }
            return '';
        }""")
        if href:
            return href if href.startswith("http") else f"https://www.instagram.com{href}"
    except Exception:
        pass

    clean_user = str(ig_username or "").strip().lstrip("@")
    if clean_user and clean_user.lower() != "unknown":
        try:
            page.goto(f"https://www.instagram.com/{clean_user}/reels/", wait_until="domcontentloaded", timeout=30000)
            _human_delay(2.5, 4.0)
            href = page.evaluate("""() => {
                const a = document.querySelector('a[href*="/reel/"]');
                return a ? (a.getAttribute('href') || '') : '';
            }""")
            if href:
                return href if href.startswith("http") else f"https://www.instagram.com{href}"
        except Exception:
            pass
    return ""


def _wait_for_share_confirmation(page, timeout_seconds=CONFIRM_TIMEOUT_SECONDS):
    deadline = time.time() + timeout_seconds
    success_re = re.compile(
        r"(your reel has been shared|your post has been shared|reel shared|post shared)",
        re.I,
    )
    error_re = re.compile(
        r"(couldn'?t be shared|try again later|we restrict certain activity|action blocked|something went wrong)",
        re.I,
    )

    while time.time() < deadline:
        try:
            if page.get_by_text(success_re).first.is_visible(timeout=1000):
                return True, "confirmation_text"
        except Exception:
            pass

        try:
            if page.locator('img[alt*="Animated checkmark" i]').first.is_visible(timeout=800):
                return True, "animated_checkmark"
        except Exception:
            pass

        try:
            err_loc = page.get_by_text(error_re).first
            if err_loc.is_visible(timeout=600):
                err_txt = (err_loc.inner_text(timeout=1000) or "Instagram reported a share error.").strip()
                return False, err_txt[:250]
        except Exception:
            pass

        time.sleep(3)

    return False, f"Timed out after {timeout_seconds}s waiting for upload confirmation."


# =========================================================
# MAIN UPLOAD RUNNER
# =========================================================

def upload_reel_with_playwright(channel_key, video_path, caption, debug_dir=".ig_debug", result_path="", dry_run=False):
    video_file = Path(video_path)
    if not video_file.exists() or video_file.stat().st_size <= 0:
        msg = f"Video file missing or empty: {video_path}"
        print(f"ERROR: {msg}")
        write_result(result_path, {"status": "failed", "channel_key": _clean_key(channel_key), "ig_username": "", "reason": msg})
        return 1

    account, err = find_ig_account(channel_key)
    if account is None:
        print(f"SKIPPED: {err}")
        write_result(result_path, {"status": "skipped", "channel_key": _clean_key(channel_key), "ig_username": "", "reason": err})
        return 0

    ig_username = str(account.get("ig_username") or "unknown").strip()
    norm_key = _clean_key(account.get("channel_key"))
    cookies = normalize_cookies(account.get("cookies"))

    if not cookies:
        msg = f"No valid .instagram.com cookies found for channel_key='{norm_key}' (ig_username={ig_username})."
        print(f"SKIPPED: {msg}")
        write_result(result_path, {"status": "skipped", "channel_key": norm_key, "ig_username": ig_username, "reason": msg})
        return 0

    print(f"Matched Instagram account: channel_key={norm_key} | ig_username={ig_username} | cookies_loaded={len(cookies)}")

    if dry_run:
        msg = "Dry-run OK (cookie normalization and strict channel_key match passed)."
        print(msg)
        write_result(result_path, {"status": "dry_run_ok", "channel_key": norm_key, "ig_username": ig_username, "cookies_count": len(cookies), "reason": msg})
        return 0

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        msg = "playwright Python package is not installed."
        print(f"ERROR: {msg}")
        write_result(result_path, {"status": "failed", "channel_key": norm_key, "ig_username": ig_username, "reason": msg})
        return 1

    step = "init"
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ],
        )
        context = browser.new_context(
            user_agent=DEFAULT_USER_AGENT,
            viewport=DEFAULT_VIEWPORT,
            locale="en-US",
            timezone_id="Asia/Kolkata",
        )
        context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )
        page = context.new_page()
        page.set_default_timeout(20000)

        try:
            step = "inject_cookies"
            context.add_cookies(cookies)

            step = "open_instagram"
            print(f"Opening Instagram for {norm_key} (@{ig_username})...")
            page.goto(IG_HOME_URL, wait_until="domcontentloaded", timeout=45000)
            try:
                page.wait_for_load_state("networkidle", timeout=12000)
            except Exception:
                pass
            _human_delay(2.5, 4.2)
            _dismiss_optional_popups(page)

            step = "verify_login"
            is_bad, bad_reason = _is_logged_out_or_challenged(page)
            if is_bad:
                shot = save_debug_screenshot(page, debug_dir, norm_key, "session_expired")
                print(f"SESSION_EXPIRED for {norm_key} (ig_username={ig_username}) — {bad_reason}")
                write_result(result_path, {
                    "status": "session_expired",
                    "channel_key": norm_key,
                    "ig_username": ig_username,
                    "reason": bad_reason,
                    "screenshot": shot,
                })
                return 0  # Exit cleanly so YouTube & other channels are unaffected

            step = "click_create"
            created = _try_click_first(
                page,
                [
                    page.locator('a:has(svg[aria-label="New post"])'),
                    page.locator('div[role="button"]:has(svg[aria-label="New post"])'),
                    page.locator('svg[aria-label="New post"]'),
                    page.get_by_role("link", name=re.compile(r"^create$", re.I)),
                    page.get_by_role("button", name=re.compile(r"^create$", re.I)),
                    page.get_by_text(re.compile(r"^create$", re.I)),
                ],
                timeout_ms=8000,
                description="Create / New post",
            )
            if not created:
                raise RuntimeError("Could not find Instagram 'Create / New post' button.")
            _human_delay(1.0, 1.8)

            # Optional submenu: Create -> Post (some IG layouts show Post / Live / Ad)
            _try_click_first(
                page,
                [
                    page.get_by_role("link", name=re.compile(r"^post$", re.I)),
                    page.get_by_role("menuitem", name=re.compile(r"^post$", re.I)),
                    page.locator('span:text-is("Post")'),
                ],
                timeout_ms=2500,
                description="Create submenu -> Post",
            )
            _human_delay(1.0, 1.8)

            step = "select_file"
            uploaded_file = False
            try:
                select_btn = page.get_by_role("button", name=re.compile(r"select from computer", re.I)).first
                select_btn.wait_for(state="visible", timeout=8000)
                with page.expect_file_chooser(timeout=10000) as fc_info:
                    select_btn.click(timeout=5000)
                fc_info.value.set_files(str(video_file.resolve()))
                uploaded_file = True
                print("Selected video via file chooser.")
            except Exception:
                # Fallback: attach directly to hidden file input inside upload dialog
                file_input = page.locator('input[type="file"]').first
                file_input.wait_for(state="attached", timeout=10000)
                file_input.set_input_files(str(video_file.resolve()))
                uploaded_file = True
                print("Selected video via direct file input fallback.")

            if not uploaded_file:
                raise RuntimeError("Could not attach video file to Instagram upload dialog.")

            _human_delay(3.0, 5.0)

            step = "crop_check"
            _handle_reels_notice_and_crop(page)

            step = "next_after_crop"
            next1 = _try_click_first(
                page,
                [
                    page.locator('div[role="dialog"]').get_by_role("button", name=re.compile(r"^next$", re.I)),
                    page.get_by_role("button", name=re.compile(r"^next$", re.I)),
                ],
                timeout_ms=15000,
                description="Next (after crop)",
            )
            if not next1:
                raise RuntimeError("Could not click first 'Next' button after selecting video.")
            _human_delay(1.8, 3.0)

            step = "next_after_edit"
            next2 = _try_click_first(
                page,
                [
                    page.locator('div[role="dialog"]').get_by_role("button", name=re.compile(r"^next$", re.I)),
                    page.get_by_role("button", name=re.compile(r"^next$", re.I)),
                ],
                timeout_ms=15000,
                description="Next (after edit/cover)",
            )
            if not next2:
                raise RuntimeError("Could not click second 'Next' button before caption screen.")
            _human_delay(1.8, 3.0)

            step = "enter_caption"
            if not _enter_caption(page, caption):
                raise RuntimeError("Could not find Instagram caption input box.")
            _human_delay(1.2, 2.2)

            step = "click_share"
            shared = _try_click_first(
                page,
                [
                    page.locator('div[role="dialog"]').get_by_role("button", name=re.compile(r"^share$", re.I)),
                    page.get_by_role("button", name=re.compile(r"^share$", re.I)),
                ],
                timeout_ms=15000,
                description="Share Reel",
            )
            if not shared:
                raise RuntimeError("Could not click 'Share' button.")

            step = "wait_confirmation"
            print("Waiting for Instagram Reel upload confirmation...")
            ok, reason = _wait_for_share_confirmation(page, timeout_seconds=CONFIRM_TIMEOUT_SECONDS)
            if not ok:
                raise RuntimeError(reason)

            reel_url = _capture_reel_url(page, ig_username)
            if reel_url:
                print(f"Reel URL: {reel_url}")

            print(f"SUCCESS: Instagram Reel shared for channel_key={norm_key} (@{ig_username}) [{reason}]")
            write_result(result_path, {
                "status": "uploaded",
                "channel_key": norm_key,
                "ig_username": ig_username,
                "url": reel_url,
                "confirmation": reason,
            })
            return 0

        except Exception as err:
            _log_page_diagnostics(page)
            shot = save_debug_screenshot(page, debug_dir, norm_key, step)
            err_msg = f"FAILED at step '{step}' for channel_key={norm_key} (@{ig_username}): {str(err)[:350]}"
            print(err_msg)
            write_result(result_path, {
                "status": "failed",
                "channel_key": norm_key,
                "ig_username": ig_username,
                "step": step,
                "reason": str(err)[:350],
                "screenshot": shot,
            })
            return 1
        finally:
            try:
                context.close()
                browser.close()
            except Exception:
                pass


def main():
    parser = argparse.ArgumentParser(
        description="Upload an Instagram Reel via Playwright using IG_ACCOUNTS_JSON cookies."
    )
    parser.add_argument("--channel_key", required=True, help="Exact channel_key from IG_ACCOUNTS_JSON")
    parser.add_argument("--video_path", required=True, help="Local path to MP4 video file")
    parser.add_argument("--caption", default="", help="Caption text (title + description + hashtags)")
    parser.add_argument("--caption_file", default="", help="Optional UTF-8 file containing caption text")
    parser.add_argument("--debug_dir", default=".ig_debug", help="Directory for failure screenshots")
    parser.add_argument("--result_json", default="", help="Optional path to write structured status JSON")
    parser.add_argument("--dry_run", action="store_true", help="Validate account match & cookies without launching browser")
    args = parser.parse_args()

    caption = args.caption
    if args.caption_file and Path(args.caption_file).exists():
        caption = Path(args.caption_file).read_text(encoding="utf-8", errors="replace")

    exit_code = upload_reel_with_playwright(
        channel_key=args.channel_key,
        video_path=args.video_path,
        caption=caption,
        debug_dir=args.debug_dir,
        result_path=args.result_json,
        dry_run=args.dry_run,
    )
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
