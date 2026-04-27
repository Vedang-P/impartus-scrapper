#!/usr/bin/env python3
"""
Impartus lecture video downloader.

Usage:
  python3 impartus_dl.py                          # interactive prompts
  python3 impartus_dl.py <video_url>              # single video
  python3 impartus_dl.py <video_url> -o out.mkv   # custom output name

The video URL looks like: https://a.impartus.com/ilc/#/video/7121601
"""

import argparse
import getpass
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import urllib.request
import urllib.error

BASE_URL = "https://a.impartus.com"
CREDS_FILE = Path(__file__).parent / ".impartus_creds.json"


# ---------- auth ----------

def login(username: str, password: str) -> str:
    url = f"{BASE_URL}/api/auth/signin"
    payload = json.dumps({"username": username, "password": password}).encode()
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        print(f"Login failed ({e.code}): {body}", file=sys.stderr)
        sys.exit(1)

    token = data.get("token") or data.get("JWT") or data.get("jwt")
    if not token:
        print(f"Could not find token in response: {data}", file=sys.stderr)
        sys.exit(1)
    return token


def load_or_login() -> tuple[str, str]:
    """Return (token, base_url). Saves creds for future runs."""
    if CREDS_FILE.exists():
        saved = json.loads(CREDS_FILE.read_text())
        print(f"Using saved credentials for {saved['username']} (delete {CREDS_FILE.name} to re-login)")
        token = login(saved["username"], saved["password"])
        return token, saved.get("base_url", BASE_URL)

    print("Impartus login")
    username = input("Email/username: ").strip()
    password = getpass.getpass("Password: ")
    save = input("Save credentials for future runs? [y/N] ").strip().lower()

    token = login(username, password)

    base_url = BASE_URL
    custom = input(f"Base URL [{BASE_URL}]: ").strip()
    if custom:
        base_url = custom.rstrip("/")

    if save == "y":
        CREDS_FILE.write_text(json.dumps({"username": username, "password": password, "base_url": base_url}))
        CREDS_FILE.chmod(0o600)
        print(f"Saved to {CREDS_FILE}")

    return token, base_url


# ---------- video info ----------

def get_lecture_info(ttid: str, token: str, base_url: str) -> dict:
    url = f"{base_url}/api/fetchvideo?ttid={ttid}&token={token}&type=index.m3u8"
    # First just confirm the stream URL is reachable
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req) as resp:
            # If we get an m3u8 back, the URL is valid
            content = resp.read(512).decode(errors="replace")
            if "#EXTM3U" in content or "m3u8" in resp.url:
                return {"stream_url": url, "ttid": ttid}
    except urllib.error.HTTPError as e:
        if e.code == 302:
            return {"stream_url": url, "ttid": ttid}
        print(f"Warning: stream check returned {e.code}", file=sys.stderr)
    return {"stream_url": url, "ttid": ttid}


def extract_ttid(video_url: str) -> str:
    match = re.search(r"/video/(\d+)", video_url)
    if not match:
        # maybe it's just the number
        if video_url.strip().isdigit():
            return video_url.strip()
        print(f"Could not extract video ID from: {video_url}", file=sys.stderr)
        sys.exit(1)
    return match.group(1)


# ---------- download ----------

def download(stream_url: str, output_path: str, token: str):
    output_path = str(Path(output_path).with_suffix("")) + ".mkv"
    print(f"\nDownloading → {output_path}")
    print("(This may take a while depending on lecture length)\n")

    cmd = [
        "ffmpeg",
        "-headers", f"Authorization: Bearer {token}\r\n",
        "-i", stream_url,
        "-c", "copy",          # no re-encode, just remux
        "-y",                  # overwrite if exists
        output_path,
    ]

    try:
        subprocess.run(cmd, check=True)
    except subprocess.CalledProcessError:
        print("\nffmpeg failed. Trying without auth header (some streams don't need it)...")
        cmd_no_auth = ["ffmpeg", "-i", stream_url, "-c", "copy", "-y", output_path]
        subprocess.run(cmd_no_auth, check=True)

    print(f"\nSaved: {output_path}")


# ---------- CLI ----------

def main():
    parser = argparse.ArgumentParser(description="Download Impartus lecture videos")
    parser.add_argument("url", nargs="?", help="Video URL or ttid (e.g. https://a.impartus.com/ilc/#/video/7121601)")
    parser.add_argument("-o", "--output", help="Output filename (default: <ttid>.mkv)")
    parser.add_argument("--logout", action="store_true", help="Delete saved credentials")
    args = parser.parse_args()

    if args.logout:
        if CREDS_FILE.exists():
            CREDS_FILE.unlink()
            print("Credentials deleted.")
        return

    token, base_url = load_or_login()
    print("Logged in successfully.\n")

    if not args.url:
        args.url = input("Video URL or ID: ").strip()

    ttid = extract_ttid(args.url)
    print(f"Video ID (ttid): {ttid}")

    info = get_lecture_info(ttid, token, base_url)
    stream_url = info["stream_url"]
    print(f"Stream URL: {stream_url}")

    output = args.output or f"lecture_{ttid}"
    download(stream_url, output, token)


if __name__ == "__main__":
    main()
