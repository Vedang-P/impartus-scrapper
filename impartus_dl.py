#!/usr/bin/env python3
"""
Robust Impartus lecture downloader.

This downloader uses:
- API login for JWT auth
- curl for fetching playlists, keys, and segments with the same headers the
  Impartus player expects
- openssl for AES-128-CBC decryption without padding

Example:
  python3 impartus_dl.py https://a.impartus.com/ilc/#/video/7121601 -q 720p
"""

from __future__ import annotations

import argparse
import concurrent.futures
import getpass
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

BASE_URL = "https://a.impartus.com"
CREDS_FILE = Path(__file__).parent / ".impartus_creds.json"


def login(username: str, password: str, base_url: str) -> str:
    data = json.loads(
        subprocess.check_output(
            [
                "curl",
                "-sS",
                f"{base_url}/api/auth/signin",
                "-H",
                "Content-Type: application/json",
                "--data",
                json.dumps({"username": username, "password": password}),
            ]
        )
    )
    token = data.get("token") or data.get("JWT") or data.get("jwt")
    if not token:
        raise RuntimeError(f"Could not find token in response: {data}")
    return token


def load_or_login(username_arg: str | None = None, password_arg: str | None = None, base_url_arg: str | None = None) -> tuple[str, str]:
    if username_arg and password_arg:
        base_url = (base_url_arg or BASE_URL).rstrip("/")
        return login(username_arg, password_arg, base_url), base_url

    if CREDS_FILE.exists():
        saved = json.loads(CREDS_FILE.read_text())
        token = login(saved["username"], saved["password"], saved.get("base_url", BASE_URL))
        return token, saved.get("base_url", BASE_URL)

    print("Impartus login")
    username = input("Email/username: ").strip()
    password = getpass.getpass("Password: ")
    base_url = input(f"Base URL [{BASE_URL}]: ").strip().rstrip("/") or BASE_URL
    save = input("Save credentials for future runs? [y/N] ").strip().lower()

    token = login(username, password, base_url)
    if save == "y":
        CREDS_FILE.write_text(json.dumps({"username": username, "password": password, "base_url": base_url}))
        CREDS_FILE.chmod(0o600)
    return token, base_url


def extract_ttid(video_url: str) -> str:
    match = re.search(r"/video/(\d+)", video_url)
    if match:
        return match.group(1)
    if video_url.strip().isdigit():
        return video_url.strip()
    raise SystemExit(f"Could not extract video ID from: {video_url}")


def curl_fetch(
    url: str,
    headers: dict[str, str],
    out_path: Path | None = None,
    retry_count: int = 0,
    max_time: int = 60,
) -> bytes:
    cmd = [
        "curl",
        "-sS",
        "--fail",
        "--location",
        "--connect-timeout",
        "20",
        "--max-time",
        str(max_time),
    ]
    if retry_count:
        cmd.extend(["--retry", str(retry_count), "--retry-all-errors"])
    for key, value in headers.items():
        cmd.extend(["-H", f"{key}: {value}"])
    cmd.append(url)
    if out_path is not None:
        cmd.extend(["-o", str(out_path)])
        subprocess.run(cmd, check=True)
        return out_path.read_bytes()
    return subprocess.check_output(cmd)


def quality_label(url: str, bandwidth: int) -> str:
    match = re.search(r"(\d{3,4})x(\d{3,4})", url)
    if match:
        return f"{match.group(2)}p"
    if bandwidth >= 800_000:
        return "720p"
    if bandwidth >= 250_000:
        return "480p"
    return f"{bandwidth}bps"


def parse_master_playlist(text: str) -> list[dict[str, str | int]]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    streams: list[dict[str, str | int]] = []
    for idx, line in enumerate(lines):
        if not line.startswith("#EXT-X-STREAM-INF"):
            continue
        bandwidth = int((re.search(r"BANDWIDTH=(\d+)", line) or [None, 0])[1])
        if idx + 1 >= len(lines):
            continue
        url = lines[idx + 1]
        if url.startswith("http"):
            streams.append({"bandwidth": bandwidth, "url": url, "label": quality_label(url, bandwidth)})
    return streams


def parse_media_playlist(text: str) -> tuple[str, list[str]]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    key_url = None
    segments: list[str] = []
    for line in lines:
        if line.startswith("#EXT-X-KEY"):
            match = re.search(r'URI="([^"]+)"', line)
            if match:
                key_url = match.group(1)
        elif line.startswith("http"):
            segments.append(line)
    if not key_url or not segments:
        raise RuntimeError("Playlist did not contain a usable key URL and segments.")
    return key_url, segments


def api_json(url: str, headers: dict[str, str]) -> object:
    return json.loads(curl_fetch(url, headers, max_time=60).decode())


def resolve_ttid(identifier: str, token: str, base_url: str) -> str:
    headers = {"Authorization": f"Bearer {token}"}
    subjects = api_json(f"{base_url}/api/subjects", headers)
    if not isinstance(subjects, list):
        subjects = subjects.get("data") or subjects.get("subjects") or []

    for subject in subjects:
        subject_id = subject.get("subjectId")
        session_id = subject.get("sessionId")
        if not subject_id or not session_id:
            continue
        lectures = api_json(f"{base_url}/api/subjects/{subject_id}/lectures/{session_id}", headers)
        if not isinstance(lectures, list):
            lectures = lectures.get("data") or lectures.get("lectures") or []
        for lecture in lectures:
            if str(lecture.get("ttid")) == identifier or str(lecture.get("videoId")) == identifier:
                return str(lecture["ttid"])

    return identifier


def select_stream(streams: list[dict[str, str | int]], wanted_quality: str | None) -> dict[str, str | int]:
    if not streams:
        raise RuntimeError("No quality streams found.")
    if wanted_quality:
        for stream in streams:
            if str(stream["label"]).lower() == wanted_quality.lower():
                return stream
        labels = ", ".join(str(stream["label"]) for stream in streams)
        raise RuntimeError(f"Requested quality {wanted_quality!r} not found. Available: {labels}")
    return max(streams, key=lambda stream: int(stream["bandwidth"]))


def decrypt_key(raw_key: bytes) -> str:
    usable = raw_key if len(raw_key) == 16 else raw_key[-16:][::-1]
    if len(usable) != 16:
        raise RuntimeError(f"Unexpected key length: {len(raw_key)} bytes")
    return usable.hex()


def download_segment(
    index: int,
    url: str,
    headers: dict[str, str],
    key_hex: str,
    workdir: Path,
) -> None:
    enc_path = workdir / f"seg_{index:04d}.enc"
    ts_path = workdir / f"seg_{index:04d}.ts"
    if ts_path.exists():
        return
    curl_fetch(url, headers, out_path=enc_path, retry_count=8, max_time=240)
    iv_hex = f"{index:032x}"
    subprocess.run(
        [
            "openssl",
            "enc",
            "-d",
            "-aes-128-cbc",
            "-nopad",
            "-K",
            key_hex,
            "-iv",
            iv_hex,
            "-in",
            str(enc_path),
            "-out",
            str(ts_path),
        ],
        check=True,
    )
    enc_path.unlink(missing_ok=True)


def sanitize_filename(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "-", name).strip()


def build_output_name(ttid: str, quality: str) -> str:
    return sanitize_filename(f"lecture_{ttid}_{quality}.ts")


def concat_segments(workdir: Path, output_path: Path) -> None:
    part_files = sorted(workdir.glob("seg_*.ts"))
    with output_path.open("wb") as out_fh:
        for part in part_files:
            out_fh.write(part.read_bytes())


def maybe_remux_ts_to_mkv(ts_path: Path) -> Path:
    mkv_path = ts_path.with_suffix(".mkv")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(ts_path), "-c", "copy", str(mkv_path)], check=True)
    return mkv_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Download Impartus lecture videos")
    parser.add_argument("url", nargs="?", help="Video URL or ttid")
    parser.add_argument("-o", "--output", help="Output filename")
    parser.add_argument("-q", "--quality", help="Requested quality label such as 480p or 720p")
    parser.add_argument("--workers", type=int, default=8, help="Parallel segment downloads (default: 8)")
    parser.add_argument("--username", help="Impartus username/email")
    parser.add_argument("--password", help="Impartus password")
    parser.add_argument("--base-url", default=BASE_URL, help=f"Impartus base URL (default: {BASE_URL})")
    parser.add_argument("--logout", action="store_true", help="Delete saved credentials")
    args = parser.parse_args()

    if args.logout:
        CREDS_FILE.unlink(missing_ok=True)
        print("Credentials deleted.")
        return

    token, base_url = load_or_login(args.username, args.password, args.base_url)
    if not args.url:
        args.url = input("Video URL or ID: ").strip()

    raw_id = extract_ttid(args.url)
    ttid = resolve_ttid(raw_id, token, base_url)
    if raw_id != ttid:
        print(f"Resolved video ID {raw_id} -> lecture ttid {ttid}", flush=True)
    stream_headers: dict[str, str] = {}
    segment_headers = {
        "Authorization": f"Bearer {token}",
        "Origin": base_url,
        "Referer": f"{base_url}/ilc/",
        "User-Agent": "Mozilla/5.0",
    }

    master_url = f"{base_url}/api/fetchvideo?ttid={ttid}&token={token}&type=index.m3u8"
    print("Fetching master playlist...", flush=True)
    master_text = curl_fetch(master_url, stream_headers).decode()
    streams = parse_master_playlist(master_text)
    stream = select_stream(streams, args.quality)
    quality = str(stream["label"])
    media_url = str(stream["url"])
    print(f"Selected quality: {quality}", flush=True)

    print("Fetching media playlist...", flush=True)
    media_text = curl_fetch(media_url, stream_headers).decode()
    key_url, segments = parse_media_playlist(media_text)
    print("Fetching decryption key...", flush=True)
    key_hex = decrypt_key(curl_fetch(key_url, segment_headers))

    workdir = Path.home() / "Downloads" / f".impartus_{ttid}_{quality}"
    workdir.mkdir(parents=True, exist_ok=True)
    output_name = args.output or build_output_name(ttid, quality)
    output_ts = Path(output_name).expanduser()
    if not output_ts.is_absolute():
        output_ts = Path.cwd() / output_ts
    if output_ts.suffix.lower() != ".ts":
        output_ts = output_ts.with_suffix(".ts")

    total = len(segments)
    print(f"Downloading {total} segments to {output_ts} ...", flush=True)
    completed = 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        future_map = {
            pool.submit(download_segment, idx, seg_url, segment_headers, key_hex, workdir): idx
            for idx, seg_url in enumerate(segments)
        }
        for future in concurrent.futures.as_completed(future_map):
            future.result()
            completed += 1
            if completed % 10 == 0 or completed == total:
                print(f"{completed}/{total} segments complete", flush=True)

    concat_segments(workdir, output_ts)
    print(f"Saved TS: {output_ts}", flush=True)

    if shutil.which("ffmpeg"):
        try:
            mkv_path = maybe_remux_ts_to_mkv(output_ts)
            print(f"Saved MKV: {mkv_path}", flush=True)
        except subprocess.CalledProcessError:
            print("ffmpeg remux failed; keeping TS output.", file=sys.stderr)


if __name__ == "__main__":
    main()
