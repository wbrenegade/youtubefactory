#!/usr/bin/env python3
"""
publish_youtube.py

Uploads a finished video to YouTube using the official YouTube Data API v3,
sets its custom thumbnail, and can publish immediately or schedule it.

FIRST RUN:
  1) Create OAuth Desktop App credentials in Google Cloud.
  2) Save the downloaded JSON as:
       secrets/youtube_oauth_client.json
  3) Run:
       python publish_youtube.py --auth-only
     A browser will open. Authorize the YouTube channel you want.
  4) Copy the printed channel ID into youtube_publish.json as expected_channel_id.
  5) Run:
       python publish_youtube.py --config youtube_publish.json --yes

SECURITY:
  - OAuth token is stored in secrets/youtube_token.json.
  - Do not commit secrets/ or token files to git.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]

RETRIABLE_STATUS_CODES = {500, 502, 503, 504}
MAX_RETRIES = 8


def load_json(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def get_credentials(client_secret_path: Path, token_path: Path) -> Credentials:
    creds = None

    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)

    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.write_text(creds.to_json(), encoding="utf-8")

    if not creds or not creds.valid:
        if not client_secret_path.exists():
            raise FileNotFoundError(
                f"OAuth client file not found: {client_secret_path}\n"
                "Download a Desktop App OAuth client JSON from Google Cloud "
                "and save it at that path."
            )

        flow = InstalledAppFlow.from_client_secrets_file(
            str(client_secret_path), SCOPES
        )
        creds = flow.run_local_server(
            host="localhost",
            port=0,
            authorization_prompt_message="Opening browser for YouTube authorization...",
            success_message="YouTube authorization complete. You may close this tab.",
            open_browser=True,
            access_type="offline",
            prompt="consent",
        )
        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.write_text(creds.to_json(), encoding="utf-8")

    return creds


def get_youtube(creds: Credentials):
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def get_authenticated_channel(youtube) -> tuple[str, str]:
    resp = youtube.channels().list(part="snippet", mine=True).execute()
    items = resp.get("items", [])
    if not items:
        raise RuntimeError(
            "No YouTube channel was returned for this OAuth login. "
            "Re-authorize with the Google/YouTube account that owns the channel."
        )
    ch = items[0]
    return ch["id"], ch["snippet"]["title"]


def resumable_upload(request) -> dict:
    response = None
    retry = 0

    while response is None:
        try:
            status, response = request.next_chunk()
            if status:
                pct = int(status.progress() * 100)
                print(f"Upload progress: {pct}%")
        except HttpError as exc:
            if exc.resp.status not in RETRIABLE_STATUS_CODES:
                raise
            if retry >= MAX_RETRIES:
                raise
            retry += 1
            sleep_for = min((2 ** retry) + random.random(), 60)
            print(
                f"Temporary YouTube error {exc.resp.status}; "
                f"retrying in {sleep_for:.1f}s..."
            )
            time.sleep(sleep_for)
        except OSError as exc:
            if retry >= MAX_RETRIES:
                raise
            retry += 1
            sleep_for = min((2 ** retry) + random.random(), 60)
            print(f"Network error: {exc}; retrying in {sleep_for:.1f}s...")
            time.sleep(sleep_for)

    return response


def build_status(config: dict) -> dict:
    schedule = config.get("publish_at")
    privacy = config.get("privacy", "public")

    if schedule:
        # YouTube requires scheduled uploads to be private until publishAt.
        status = {
            "privacyStatus": "private",
            "publishAt": schedule,
            "selfDeclaredMadeForKids": bool(config.get("made_for_kids", False)),
        }
    else:
        status = {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": bool(config.get("made_for_kids", False)),
        }

    if "contains_synthetic_media" in config:
        status["containsSyntheticMedia"] = bool(
            config["contains_synthetic_media"]
        )

    return status


def upload_video(youtube, config: dict) -> str:
    video_path = Path(config["video"]).expanduser().resolve()
    if not video_path.exists():
        raise FileNotFoundError(f"Video not found: {video_path}")

    title = config["title"].strip()
    if not title:
        raise ValueError("Title cannot be empty.")

    snippet = {
        "title": title,
        "description": config.get("description", ""),
        "categoryId": str(config.get("category_id", "2")),
    }

    tags = config.get("tags", [])
    if tags:
        snippet["tags"] = tags

    body = {
        "snippet": snippet,
        "status": build_status(config),
    }

    media = MediaFileUpload(
        str(video_path),
        chunksize=8 * 1024 * 1024,
        resumable=True,
        mimetype="video/*",
    )

    print(f"Uploading: {video_path.name}")
    print(f"Title: {title}")
    print(f"Requested privacy: {body['status']['privacyStatus']}")
    if body["status"].get("publishAt"):
        print(f"Scheduled publishAt: {body['status']['publishAt']}")

    request = youtube.videos().insert(
        part="snippet,status",
        body=body,
        media_body=media,
        notifySubscribers=bool(config.get("notify_subscribers", True)),
    )

    response = resumable_upload(request)
    video_id = response["id"]
    print(f"Upload complete. Video ID: {video_id}")
    return video_id


def set_thumbnail(youtube, video_id: str, thumbnail: str | None) -> None:
    if not thumbnail:
        print("No thumbnail configured; skipping custom thumbnail.")
        return

    thumb_path = Path(thumbnail).expanduser().resolve()
    if not thumb_path.exists():
        raise FileNotFoundError(f"Thumbnail not found: {thumb_path}")

    media = MediaFileUpload(str(thumb_path), mimetype="image/png", resumable=False)
    youtube.thumbnails().set(videoId=video_id, media_body=media).execute()
    print(f"Thumbnail set: {thumb_path.name}")


def verify_upload(youtube, video_id: str) -> dict:
    resp = youtube.videos().list(
        part="snippet,status,processingDetails",
        id=video_id,
    ).execute()

    items = resp.get("items", [])
    if not items:
        raise RuntimeError("YouTube returned no video after upload.")

    video = items[0]
    status = video.get("status", {})
    processing = video.get("processingDetails", {})

    print("\nYouTube verification")
    print("--------------------")
    print(f"Video ID: {video_id}")
    print(f"Title: {video['snippet']['title']}")
    print(f"Actual privacy: {status.get('privacyStatus')}")
    print(f"Upload status: {status.get('uploadStatus')}")
    print(f"Processing status: {processing.get('processingStatus')}")
    print(f"URL: https://youtu.be/{video_id}")

    return video


def validate_channel(channel_id: str, channel_title: str, config: dict) -> None:
    expected_id = (config.get("expected_channel_id") or "").strip()
    expected_title = (config.get("expected_channel_title") or "").strip()

    print("\nAuthenticated YouTube channel")
    print("-----------------------------")
    print(f"Title: {channel_title}")
    print(f"Channel ID: {channel_id}")

    if expected_id and expected_id != channel_id:
        raise RuntimeError(
            f"WRONG CHANNEL. Expected channel ID {expected_id}, "
            f"but OAuth is connected to {channel_id} ({channel_title})."
        )

    if expected_title and expected_title.casefold() != channel_title.casefold():
        raise RuntimeError(
            f"WRONG CHANNEL. Expected title '{expected_title}', "
            f"but OAuth is connected to '{channel_title}'."
        )

    if not expected_id:
        raise RuntimeError(
            "\nSafety stop: expected_channel_id is blank in the config.\n"
            f"Put this channel ID into youtube_publish.json:\n\n"
            f'  "expected_channel_id": "{channel_id}"\n\n'
            "Then run the upload again. This prevents publishing to the wrong channel."
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="youtube_publish.json")
    parser.add_argument(
        "--client-secrets",
        default=os.getenv(
            "YOUTUBE_CLIENT_SECRETS",
            "secrets/youtube_oauth_client.json",
        ),
    )
    parser.add_argument(
        "--token",
        default=os.getenv(
            "YOUTUBE_TOKEN_FILE",
            "secrets/youtube_token.json",
        ),
    )
    parser.add_argument(
        "--auth-only",
        action="store_true",
        help="Authorize and print the connected channel without uploading.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Skip interactive confirmation before upload.",
    )
    args = parser.parse_args()

    config_path = Path(args.config)
    config = load_json(config_path) if config_path.exists() else {}

    creds = get_credentials(Path(args.client_secrets), Path(args.token))
    youtube = get_youtube(creds)
    channel_id, channel_title = get_authenticated_channel(youtube)

    print("\nAuthenticated YouTube channel")
    print("-----------------------------")
    print(f"Title: {channel_title}")
    print(f"Channel ID: {channel_id}")

    if args.auth_only:
        print("\nAuthorization is working. No upload was performed.")
        return 0

    if not config:
        raise FileNotFoundError(
            f"Publish config not found: {config_path.resolve()}"
        )

    validate_channel(channel_id, channel_title, config)

    if not args.yes:
        answer = input(
            f"\nPublish '{config['title']}' to '{channel_title}'? Type PUBLISH: "
        ).strip()
        if answer != "PUBLISH":
            print("Cancelled.")
            return 1

    video_id = upload_video(youtube, config)
    set_thumbnail(youtube, video_id, config.get("thumbnail"))
    video = verify_upload(youtube, video_id)

    requested_privacy = (
        "private (scheduled)"
        if config.get("publish_at")
        else config.get("privacy", "public")
    )
    actual_privacy = video.get("status", {}).get("privacyStatus")

    if requested_privacy == "public" and actual_privacy != "public":
        print(
            "\nWARNING: You requested PUBLIC, but YouTube reports "
            f"'{actual_privacy}'. New/unverified YouTube API projects may be "
            "restricted to private uploads until Google's API compliance audit "
            "is completed."
        )

    print("\nDONE")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nCancelled.")
        raise SystemExit(130)
    except Exception as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
