"""One-time interactive script to generate a YouTube OAuth 2.0 Refresh Token.

Prerequisites:
1. Enable YouTube Data API v3 in Google Cloud Console.
2. Create OAuth 2.0 Client ID (Desktop App) and download client_secret.json.
3. Run:
     pip install google-auth-oauthlib
     python scripts/generate_youtube_token.py path/to/client_secret.json

Store YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, and YOUTUBE_REFRESH_TOKEN in GitHub Secrets.
"""

import sys
from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: python scripts/generate_youtube_token.py <path_to_client_secret.json>")
        sys.exit(1)

    secret_file = sys.argv[1]
    flow = InstalledAppFlow.from_client_secrets_file(secret_file, SCOPES)
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")

    print("\n=== YouTube OAuth Credentials (add to GitHub Secrets) ===")
    print(f"YOUTUBE_CLIENT_ID={creds.client_id}")
    print(f"YOUTUBE_CLIENT_SECRET={creds.client_secret}")
    print(f"YOUTUBE_REFRESH_TOKEN={creds.refresh_token}")


if __name__ == "__main__":
    main()
