"""
Helper script to convert a Meta App ID + App Secret + short-lived User Access Token
into a permanent Page Access Token, FB_PAGE_ID, and linked IG_USER_ID.

Usage:
    python scripts/meta_setup.py --channel channel3

Or non-interactively with env vars:
    META_APP_ID=... META_APP_SECRET=... META_SHORT_TOKEN=... python scripts/meta_setup.py --channel channel3
"""

import argparse
import getpass
import os
import sys

import requests

GRAPH_VERSION = os.environ.get("META_GRAPH_VERSION", "v21.0")
if not GRAPH_VERSION.startswith("v"):
    GRAPH_VERSION = "v" + GRAPH_VERSION


def suffix_for_channel(channel_id):
    if channel_id == "channel2":
        return "_2"
    if channel_id == "channel3":
        return "_3"
    return ""


def exchange_for_long_lived_user_token(app_id, app_secret, short_token):
    resp = requests.get(
        f"https://graph.facebook.com/{GRAPH_VERSION}/oauth/access_token",
        params={
            "grant_type": "fb_exchange_token",
            "client_id": app_id,
            "client_secret": app_secret,
            "fb_exchange_token": short_token,
        },
        timeout=30,
    )
    data = resp.json()
    if not resp.ok or "access_token" not in data:
        raise RuntimeError(f"Long-lived user token exchange failed: {data}")
    return data["access_token"]


def fetch_pages_and_instagram(long_user_token):
    resp = requests.get(
        f"https://graph.facebook.com/{GRAPH_VERSION}/me/accounts",
        params={
            "fields": "id,name,access_token,instagram_business_account{id,username}",
            "access_token": long_user_token,
        },
        timeout=30,
    )
    data = resp.json()
    if not resp.ok or "data" not in data:
        raise RuntimeError(f"Could not fetch Facebook Pages: {data}")
    return data["data"]


def main():
    parser = argparse.ArgumentParser(description="Generate Meta GitHub Secrets for a channel.")
    parser.add_argument(
        "--channel",
        choices=["channel1", "channel2", "channel3"],
        default="channel3",
        help="Target AutoTube channel (default: channel3)",
    )
    args = parser.parse_args()
    suffix = suffix_for_channel(args.channel)

    app_id = os.environ.get("META_APP_ID", "").strip() or input("Enter META_APP_ID: ").strip()
    app_secret = os.environ.get("META_APP_SECRET", "").strip() or getpass.getpass("Enter META_APP_SECRET: ").strip()
    short_token = (
        os.environ.get("META_SHORT_TOKEN", "").strip()
        or getpass.getpass("Enter short-lived User Access Token (from Graph API Explorer): ").strip()
    )

    if not app_id or not app_secret or not short_token:
        print("All 3 values (APP_ID, APP_SECRET, short-lived User Token) are required.")
        sys.exit(1)

    print("\n1) Exchanging short-lived token for long-lived User Token...")
    long_user_token = exchange_for_long_lived_user_token(app_id, app_secret, short_token)

    print("2) Fetching Facebook Pages and linked Instagram Business accounts...")
    pages = fetch_pages_and_instagram(long_user_token)
    if not pages:
        print("No Facebook Pages found. Make sure token has pages_show_list & pages_manage_posts permissions.")
        sys.exit(1)

    print("\n=== Found Pages & GitHub Secrets ===\n")
    for idx, page in enumerate(pages, 1):
        page_id = page.get("id", "")
        page_name = page.get("name", "")
        page_token = page.get("access_token", "")
        ig = page.get("instagram_business_account") or {}
        ig_id = ig.get("id", "")
        ig_username = ig.get("username", "")

        print(f"--- Page #{idx}: {page_name} ---")
        print(f"META_APP_ID{suffix}={app_id}")
        print(f"META_APP_SECRET{suffix}={app_secret}")
        print(f"FB_PAGE_ID{suffix}={page_id}")
        print(f"FB_PAGE_ACCESS_TOKEN{suffix}={page_token}")
        if ig_id:
            print(f"IG_USER_ID{suffix}={ig_id}   (@{ig_username})")
            print(f"# Note: IG_ACCESS_TOKEN{suffix} is optional (defaults to FB_PAGE_ACCESS_TOKEN{suffix})")
        else:
            print(f"# WARNING: No Instagram Business/Creator account linked to '{page_name}'.")
        print()


if __name__ == "__main__":
    main()
