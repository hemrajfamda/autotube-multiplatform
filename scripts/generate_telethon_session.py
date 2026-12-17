"""One-time interactive script to generate a Telethon StringSession.

Run locally (or in Termux on Android):
    pip install telethon
    python scripts/generate_telethon_session.py

Copy the printed session string into GitHub Secrets as TELETHON_SESSION.
NEVER commit the session string to Git.
"""

from telethon.sync import TelegramClient
from telethon.sessions import StringSession


def main() -> None:
    print("=== AutoTube Telethon StringSession Generator ===")
    api_id = int(input("Enter TELEGRAM_API_ID (from https://my.telegram.org): ").strip())
    api_hash = input("Enter TELEGRAM_API_HASH: ").strip()

    with TelegramClient(StringSession(), api_id, api_hash) as client:
        session_str = client.session.save()
        print("\nSUCCESS! Copy the string below into GitHub Secrets -> TELETHON_SESSION:\n")
        print(session_str)
        print("\nKeep this string secret. Anyone with it can access your Telegram session.")


if __name__ == "__main__":
    main()
