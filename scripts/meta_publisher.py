import hashlib
import hmac
import os
import re
import time
from pathlib import Path

try:
    import requests
except ImportError:
    requests = None

DEFAULT_GRAPH_VERSION = "v21.0"
IG_CAPTION_MAX_LEN = 2200
IG_POLL_INTERVAL_SECONDS = 8
IG_POLL_MAX_ATTEMPTS = 38  # ~5 minutes max waiting for Meta transcoding


def _clean(value):
    if value is None:
        return ""
    value = str(value).strip()
    if value.lower() in ("null", "none", "undefined"):
        return ""
    return value


def get_graph_version():
    ver = _clean(os.environ.get("META_GRAPH_VERSION")) or DEFAULT_GRAPH_VERSION
    if not ver.startswith("v"):
        ver = "v" + ver
    return ver


def get_channel_suffix(channel_id):
    channel_id = _clean(channel_id)
    if channel_id == "channel2":
        return "_2"
    if channel_id == "channel3":
        return "_3"
    if channel_id == "channel4":
        return "_4"
    return ""


def _resolve_fb_page_from_token(token, version, ig_user_id="", app_secret=""):
    """Auto-discover (page_id, page_token) from a User or Page Access Token via Graph API."""
    if requests is None or not token:
        return "", ""

    # Case 1: User Access Token -> query /me/accounts (matches IG Business Account if available)
    try:
        resp = requests.get(
            f"https://graph.facebook.com/{version}/me/accounts",
            params={
                "fields": "id,name,access_token,instagram_business_account{id}",
                **_auth_params(token, app_secret),
            },
            timeout=20,
        )
        if resp.ok:
            pages = resp.json().get("data") or []
            if pages:
                chosen = None
                if ig_user_id:
                    for p in pages:
                        ig_acc = p.get("instagram_business_account") or {}
                        if _clean(ig_acc.get("id")) == _clean(ig_user_id):
                            chosen = p
                            break
                if chosen is None:
                    chosen = pages[0]
                pid = _clean(chosen.get("id"))
                ptok = _clean(chosen.get("access_token")) or token
                if pid:
                    print(f"Auto-discovered Facebook Page via /me/accounts: {chosen.get('name', 'Page')} (id={pid})")
                    return pid, ptok
    except Exception as exc:
        print(f"FB /me/accounts lookup skipped: {exc}")

    # Case 2: Token is already a Page Access Token -> /me returns the Page directly (with 'category')
    try:
        me_resp = requests.get(
            f"https://graph.facebook.com/{version}/me",
            params={"fields": "id,name,category", **_auth_params(token, app_secret)},
            timeout=20,
        )
        if me_resp.ok:
            me = me_resp.json()
            if me.get("category") and _clean(me.get("id")):
                pid = _clean(me.get("id"))
                print(f"Auto-discovered Facebook Page via /me: {me.get('name', 'Page')} (id={pid})")
                return pid, token
    except Exception as exc:
        print(f"FB /me lookup skipped: {exc}")

    return "", ""


def get_meta_config(channel_id="channel1"):
    """Load per-channel Meta (Facebook Page + Instagram Business) config from env secrets."""
    suffix = get_channel_suffix(channel_id)

    app_id = _clean(os.environ.get(f"META_APP_ID{suffix}")) or _clean(os.environ.get("META_APP_ID"))
    app_secret = _clean(os.environ.get(f"META_APP_SECRET{suffix}")) or _clean(os.environ.get("META_APP_SECRET"))

    fb_page_id = _clean(os.environ.get(f"FB_PAGE_ID{suffix}"))
    fb_page_token = _clean(os.environ.get(f"FB_PAGE_ACCESS_TOKEN{suffix}"))

    ig_user_id = _clean(os.environ.get(f"IG_USER_ID{suffix}"))
    ig_token = _clean(os.environ.get(f"IG_ACCESS_TOKEN{suffix}")) or fb_page_token

    return {
        "channel_id": channel_id or "channel1",
        "suffix": suffix,
        "graph_version": get_graph_version(),
        "app_id": app_id,
        "app_secret": app_secret,
        "fb_page_id": fb_page_id,
        "fb_page_token": fb_page_token,
        "ig_user_id": ig_user_id,
        "ig_token": ig_token,
        "fb_configured": bool(fb_page_token),
        "ig_configured": bool(ig_user_id and ig_token),
    }


def make_appsecret_proof(access_token, app_secret):
    if not access_token or not app_secret:
        return ""
    return hmac.new(
        app_secret.encode("utf-8"),
        access_token.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _auth_params(access_token, app_secret=""):
    params = {"access_token": access_token}
    proof = make_appsecret_proof(access_token, app_secret)
    if proof:
        params["appsecret_proof"] = proof
    return params


def _extract_graph_error(response):
    try:
        body = response.json()
        err = body.get("error") or {}
        if err:
            code = err.get("code", "")
            sub = err.get("error_subcode", "")
            msg = err.get("message") or str(err)
            return f"Meta API Error ({code}/{sub}): {msg}"
    except Exception:
        pass
    return f"HTTP {response.status_code}: {(response.text or '')[:300]}"


def build_social_caption(title, description="", tags=None, max_len=IG_CAPTION_MAX_LEN):
    title = _clean(title)
    desc = _clean(description)
    tags = tags or []

    # Avoid duplicating title if description already starts with it
    if title and desc and desc.lower().startswith(title.lower()):
        combined = desc
    elif title and desc and desc != title:
        combined = f"{title}\n\n{desc}"
    else:
        combined = title or desc

    # Append missing hashtags (up to 15)
    existing_lower = combined.lower()
    missing = []
    for raw_tag in tags[:15]:
        t = _clean(raw_tag).lstrip("#")
        if not t or " " in t:
            continue
        hashtag = "#" + t
        if hashtag.lower() not in existing_lower:
            missing.append(hashtag)
            existing_lower += " " + hashtag.lower()

    if missing:
        combined = (combined + "\n\n" + " ".join(missing)).strip()

    # Collapse excessive blank lines
    combined = re.sub(r"\n{3,}", "\n\n", combined).strip()
    if len(combined) > max_len:
        combined = combined[: max_len - 1].rstrip() + "…"
    return combined


# =========================================================
# FACEBOOK PAGE UPLOAD (REELS API -> PAGE VIDEO FALLBACK)
# =========================================================

def _upload_fb_reel(video_path, title, description, page_id, token, version, app_secret=""):
    file_size = Path(video_path).stat().st_size
    base_url = f"https://graph.facebook.com/{version}/{page_id}/video_reels"

    # Step 1: Start Reels upload session
    start_data = {"upload_phase": "start", **_auth_params(token, app_secret)}
    start_resp = requests.post(base_url, data=start_data, timeout=60)
    if not start_resp.ok:
        raise RuntimeError("FB Reel start failed: " + _extract_graph_error(start_resp))

    start_json = start_resp.json()
    video_id = _clean(start_json.get("video_id"))
    upload_url = _clean(start_json.get("upload_url"))
    if not video_id or not upload_url:
        raise RuntimeError(f"FB Reel start missing video_id/upload_url: {start_json}")

    # Step 2: Upload raw MP4 binary to Meta rupload endpoint
    with open(video_path, "rb") as f:
        binary_data = f.read()

    upload_resp = requests.post(
        upload_url,
        headers={
            "Authorization": f"OAuth {token}",
            "offset": "0",
            "file_size": str(file_size),
        },
        data=binary_data,
        timeout=300,
    )
    if not upload_resp.ok:
        raise RuntimeError("FB Reel binary upload failed: " + _extract_graph_error(upload_resp))

    # Step 3: Publish Reel
    finish_data = {
        "upload_phase": "finish",
        "video_id": video_id,
        "video_state": "PUBLISHED",
        "description": description,
        **_auth_params(token, app_secret),
    }
    if title:
        finish_data["title"] = title[:255]

    finish_resp = requests.post(base_url, data=finish_data, timeout=120)
    if not finish_resp.ok:
        raise RuntimeError("FB Reel finish failed: " + _extract_graph_error(finish_resp))

    finish_json = finish_resp.json()
    post_id = _clean(finish_json.get("post_id"))
    reel_url = f"https://www.facebook.com/reel/{video_id}"
    return {
        "status": "uploaded",
        "mode": "reels",
        "video_id": video_id,
        "post_id": post_id or video_id,
        "url": reel_url,
        "error": "",
    }


def _upload_fb_page_video(video_path, title, description, page_id, token, version, app_secret=""):
    url = f"https://graph-video.facebook.com/{version}/{page_id}/videos"
    data = {
        "title": title[:255],
        "description": description,
        **_auth_params(token, app_secret),
    }
    with open(video_path, "rb") as f:
        resp = requests.post(
            url,
            data=data,
            files={"source": (Path(video_path).name, f, "video/mp4")},
            timeout=300,
        )
    if not resp.ok:
        raise RuntimeError("FB Page video upload failed: " + _extract_graph_error(resp))

    video_id = _clean(resp.json().get("id"))
    return {
        "status": "uploaded",
        "mode": "page_video",
        "video_id": video_id,
        "post_id": video_id,
        "url": f"https://www.facebook.com/{page_id}/videos/{video_id}" if video_id else "",
        "error": "",
    }


def upload_to_facebook_page(video_path, title, description, tags, config):
    if requests is None:
        raise RuntimeError("requests package missing.")

    page_id = config["fb_page_id"]
    token = config["fb_page_token"]
    version = config["graph_version"]
    app_secret = config.get("app_secret", "")
    caption = build_social_caption(title, description, tags, max_len=5000)

    try:
        return _upload_fb_reel(video_path, title, caption, page_id, token, version, app_secret)
    except Exception as reel_err:
        print(f"Facebook Reels upload failed, trying Page Video fallback: {reel_err}")
        return _upload_fb_page_video(video_path, title, caption, page_id, token, version, app_secret)


# =========================================================
# INSTAGRAM REELS UPLOAD (RESUMABLE BINARY -> NO PUBLIC URL NEEDED)
# =========================================================

def upload_to_instagram_reels(video_path, title, description, tags, config):
    if requests is None:
        raise RuntimeError("requests package missing.")

    ig_user_id = config["ig_user_id"]
    token = config["ig_token"]
    version = config["graph_version"]
    app_secret = config.get("app_secret", "")
    caption = build_social_caption(title, description, tags, max_len=IG_CAPTION_MAX_LEN)
    file_size = Path(video_path).stat().st_size

    # Step 1: Create resumable Reels media container
    create_url = f"https://graph.facebook.com/{version}/{ig_user_id}/media"
    create_data = {
        "media_type": "REELS",
        "upload_type": "resumable",
        "caption": caption,
        "share_to_feed": "true",
        **_auth_params(token, app_secret),
    }
    create_resp = requests.post(create_url, data=create_data, timeout=60)
    if not create_resp.ok:
        raise RuntimeError("IG container creation failed: " + _extract_graph_error(create_resp))

    create_json = create_resp.json()
    creation_id = _clean(create_json.get("id"))
    upload_uri = _clean(create_json.get("uri")) or f"https://rupload.facebook.com/ig-api-upload/{version}/{creation_id}"
    if not creation_id:
        raise RuntimeError(f"IG container response missing id: {create_json}")

    # Step 2: Upload MP4 bytes directly to Meta rupload (no Telegram Bot token exposed)
    with open(video_path, "rb") as f:
        binary_data = f.read()

    up_resp = requests.post(
        upload_uri,
        headers={
            "Authorization": f"OAuth {token}",
            "offset": "0",
            "file_size": str(file_size),
        },
        data=binary_data,
        timeout=300,
    )
    if not up_resp.ok:
        raise RuntimeError("IG binary upload failed: " + _extract_graph_error(up_resp))

    # Step 3: Poll processing status until FINISHED
    status_url = f"https://graph.facebook.com/{version}/{creation_id}"
    last_status = ""
    for attempt in range(1, IG_POLL_MAX_ATTEMPTS + 1):
        st_resp = requests.get(
            status_url,
            params={"fields": "status_code,status", **_auth_params(token, app_secret)},
            timeout=30,
        )
        if not st_resp.ok:
            raise RuntimeError("IG status poll failed: " + _extract_graph_error(st_resp))

        st_json = st_resp.json()
        status_code = _clean(st_json.get("status_code")).upper()
        last_status = status_code or _clean(st_json.get("status"))
        print(f"Instagram container {creation_id} status ({attempt}): {last_status}")

        if status_code in ("FINISHED", "PUBLISHED"):
            break
        if status_code in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"IG video processing failed: {st_json}")
        time.sleep(IG_POLL_INTERVAL_SECONDS)
    else:
        raise RuntimeError(f"IG video processing timed out (last status: {last_status})")

    # Step 4: Publish the Reel
    publish_url = f"https://graph.facebook.com/{version}/{ig_user_id}/media_publish"
    pub_resp = requests.post(
        publish_url,
        data={"creation_id": creation_id, **_auth_params(token, app_secret)},
        timeout=60,
    )
    if not pub_resp.ok:
        raise RuntimeError("IG publish failed: " + _extract_graph_error(pub_resp))

    media_id = _clean(pub_resp.json().get("id"))
    permalink = ""

    # Step 5: Fetch public Reel permalink (non-fatal if unavailable)
    if media_id:
        try:
            perm_resp = requests.get(
                f"https://graph.facebook.com/{version}/{media_id}",
                params={"fields": "permalink", **_auth_params(token, app_secret)},
                timeout=30,
            )
            if perm_resp.ok:
                permalink = _clean(perm_resp.json().get("permalink"))
        except Exception as perm_err:
            print(f"Could not fetch IG permalink for {media_id}: {perm_err}")

    return {
        "status": "uploaded",
        "media_id": media_id,
        "url": permalink,
        "error": "",
    }


# =========================================================
# UNIFIED MULTI-PLATFORM PUBLISHER (NON-BLOCKING)
# =========================================================

def publish_to_meta_platforms(video_path, title, description, tags, channel_id="channel1"):
    """
    Upload an already-downloaded MP4 to Facebook Page and/or Instagram Reels
    if configured for `channel_id`. Never raises — returns structured results.
    """
    config = get_meta_config(channel_id)
    suffix = config["suffix"]

    results = {
        "facebook": {
            "status": "skipped",
            "mode": "",
            "video_id": "",
            "post_id": "",
            "url": "",
            "error": "",
        },
        "instagram": {
            "status": "skipped",
            "media_id": "",
            "url": "",
            "error": "",
        },
    }

    if not config["fb_configured"]:
        if config["app_id"] and config["app_secret"]:
            results["facebook"]["error"] = (
                f"FB_PAGE_ID{suffix} / FB_PAGE_ACCESS_TOKEN{suffix} secret abhi set nahi hai."
            )
        print(f"Facebook upload skipped for {channel_id}: not configured.")
    else:
        try:
            print(f"Uploading to Facebook Page ({config['fb_page_id']}) for {channel_id}...")
            results["facebook"] = upload_to_facebook_page(video_path, title, description, tags, config)
            print(f"✅ Facebook upload complete: {results['facebook'].get('url')}")
        except Exception as err:
            print(f"❌ Facebook upload failed for {channel_id}: {err}")
            results["facebook"]["status"] = "failed"
            results["facebook"]["error"] = str(err)[:500]

    if not config["ig_configured"]:
        if config["app_id"] and config["app_secret"]:
            results["instagram"]["error"] = (
                f"IG_USER_ID{suffix} / IG_ACCESS_TOKEN{suffix} (ya FB_PAGE_ACCESS_TOKEN{suffix}) secret abhi set nahi hai."
            )
        print(f"Instagram upload skipped for {channel_id}: not configured.")
    else:
        try:
            print(f"Uploading to Instagram Reels ({config['ig_user_id']}) for {channel_id}...")
            results["instagram"] = upload_to_instagram_reels(video_path, title, description, tags, config)
            print(f"✅ Instagram upload complete: {results['instagram'].get('url') or results['instagram'].get('media_id')}")
        except Exception as err:
            print(f"❌ Instagram upload failed for {channel_id}: {err}")
            results["instagram"]["status"] = "failed"
            results["instagram"]["error"] = str(err)[:500]

    return results
