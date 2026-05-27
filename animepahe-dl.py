#!/usr/bin/env python3
"""
animepahe-dl.py — Python replacement for animepahe-dl.sh
Uses animepahe-dl-tmux==1.3.5 | Base URL: animepahe.pw
"""

import argparse
import os
import re
import sys

from animepahe_tmux.utils import constants

constants.set_base_url("https://animepahe.pw")

from animepahe_tmux.api.client import AnimePaheAPI
from animepahe_tmux.api.downloader import Downloader
from bs4 import BeautifulSoup

MAX_SIZE_MB = 350


def _title_score(query: str, candidate: str) -> float:
    def _norm(s):
        return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()
    q, c = _norm(query), _norm(candidate)
    if not q or not c:
        return 0.0
    qt, ct = set(q.split()), set(c.split())
    if not qt:
        return 0.0
    score = len(qt & ct) / len(qt)
    if q == c:
        score += 1.0
    elif c.startswith(q):
        score += 0.5
    score -= 0.05 * max(0, len(ct - qt) - 2)
    return score


def main():
    parser = argparse.ArgumentParser(description="AnimePahe downloader (animepahe.pw)")
    parser.add_argument("-a", dest="anime", required=True, help="Anime name")
    parser.add_argument("-e", dest="episode", type=int, required=True, help="Episode number")
    parser.add_argument("-r", dest="resolution", default="720", help="Resolution: 360/720/1080/best")
    parser.add_argument("-t", dest="threads", type=int, default=1, help="Download threads")
    parser.add_argument("-d", dest="debug", action="store_true", help="Debug mode")
    parser.add_argument("-s", dest="slug", default=None, help="Anime slug (skip search)")
    parser.add_argument("-o", dest="audio", default="jpn", help="Audio language: jpn/eng")
    args = parser.parse_args()

    api = AnimePaheAPI()
    downloader = Downloader(api)

    # --- Find anime ---
    if args.slug:
        anime_slug = args.slug
        anime_title = args.anime
    else:
        print(f"[INFO] Searching for '{args.anime}'...", file=sys.stderr)
        results = api.search(args.anime)
        if not results:
            print(f"[ERROR] No results found for '{args.anime}'", file=sys.stderr)
            sys.exit(1)

        best = sorted(
            results,
            key=lambda r: _title_score(args.anime, r.get("title", "")),
            reverse=True,
        )[0]
        anime_slug = best.get("session") or best.get("slug", "")
        anime_title = best.get("title", args.anime)
        print(f"[INFO] Matched: {anime_title} (slug={anime_slug})", file=sys.stderr)

    # --- Fetch episodes ---
    print(f"[INFO] Fetching episode list...", file=sys.stderr)
    episodes = api.fetch_episode_data(anime_title, anime_slug)
    if not episodes:
        print(f"[ERROR] No episodes found for '{anime_title}'", file=sys.stderr)
        sys.exit(1)

    ep_data = next(
        (ep for ep in episodes if int(float(ep.get("episode", -1))) == args.episode),
        None,
    )
    if not ep_data:
        print(f"[WARNING] Episode {args.episode} not found!", file=sys.stderr)
        sys.exit(1)

    ep_session = ep_data["session"]
    print(f"[INFO] Found episode {args.episode} (session={ep_session})", file=sys.stderr)

    # --- Size check (parse button text from the play page) ---
    play_url = f"{constants.get_base_url()}/play/{anime_slug}/{ep_session}"
    resp = api._request(play_url)
    if resp:
        soup = BeautifulSoup(resp.data, "html.parser")
        buttons = soup.find_all("button", attrs={"data-src": True, "data-av1": "0"})
        for btn in buttons:
            btn_res = btn.get("data-resolution") or "0"
            if btn_res == args.resolution or args.resolution == "best":
                btn_text = btn.get_text()
                m = re.search(r"\(([0-9.]+)(MB|GB)\)", btn_text)
                if m:
                    size_val = float(m.group(1))
                    size_unit = m.group(2)
                    if size_unit == "GB" or (size_unit == "MB" and size_val > MAX_SIZE_MB):
                        print(
                            f"[WARNING] SKIPPING: File size {size_val}{size_unit} "
                            f"exceeds limit {MAX_SIZE_MB}MB.",
                            file=sys.stderr,
                        )
                        sys.exit(2)
                    else:
                        print(
                            f"[INFO] File size check passed: {size_val}{size_unit}",
                            file=sys.stderr,
                        )
                break

    # --- Get stream URL ---
    print(
        f"[INFO] Getting stream URL ({args.resolution}p, audio={args.audio})...",
        file=sys.stderr,
    )
    stream_url = api.get_stream_url(anime_slug, ep_session, args.resolution, args.audio)
    if not stream_url:
        other_audio = "eng" if args.audio == "jpn" else "jpn"
        print(
            f"[WARNING] Audio '{args.audio}' not found, trying '{other_audio}'...",
            file=sys.stderr,
        )
        stream_url = api.get_stream_url(anime_slug, ep_session, args.resolution, other_audio)
    if not stream_url:
        print(
            f"[ERROR] Could not find stream for ep {args.episode} at {args.resolution}p",
            file=sys.stderr,
        )
        sys.exit(1)

    # --- Get playlist URL ---
    print(f"[INFO] Resolving playlist URL...", file=sys.stderr)
    playlist_url = api.get_playlist_url(stream_url)
    if not playlist_url:
        print(f"[ERROR] Could not get playlist URL from {stream_url}", file=sys.stderr)
        sys.exit(1)

    print(f"[INFO] Playlist: {playlist_url}", file=sys.stderr)

    # --- Download ---
    safe_title = re.sub(r"[^\w ,\-\+\(\)]", "_", anime_title)
    work_dir = os.getcwd()
    episode_dir = os.path.join(work_dir, safe_title, str(args.episode))
    os.makedirs(episode_dir, exist_ok=True)

    playlist_path = downloader.fetch_playlist(playlist_url, episode_dir)
    if not playlist_path:
        print("[ERROR] Failed to download playlist", file=sys.stderr)
        sys.exit(1)

    print(f"[INFO] Downloading episode {args.episode} segments...", file=sys.stderr)
    success = downloader.download_from_playlist_cli(playlist_path, args.threads)
    if not success:
        print("[ERROR] Segment download failed", file=sys.stderr)
        sys.exit(1)

    output_path = os.path.join(work_dir, safe_title, f"{args.episode}.mp4")
    print(f"[INFO] Compiling video -> {output_path}", file=sys.stderr)
    success = downloader.compile_video(episode_dir, output_path)
    if not success:
        print("[ERROR] Video compilation failed", file=sys.stderr)
        sys.exit(1)

    print(f"[INFO] Done: {output_path}", file=sys.stderr)


if __name__ == "__main__":
    main()
