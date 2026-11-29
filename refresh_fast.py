"""Refresh the HTTP CCTV list using today's playback report and the existing TV line order."""

import argparse
import json
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median
from urllib.parse import urlsplit

from prepare_public import safe_entries
from verify_playback import decode


CHANNELS = [str(n) for n in range(1, 6)] + ["5+"] + [str(n) for n in range(6, 18)]


def channels(path):
    groups = defaultdict(list)
    for info, _, url in safe_entries(path):
        title = info.rsplit(",", 1)[-1].strip()
        number = re.match(r"CCTV[- ]?(1[0-7]|[1-9])(\+?)(?![\dK+])", title, re.I)
        address = urlsplit(url)
        if not number or address.scheme != "http" or any(s in title for s in ("美洲", "欧洲")):
            continue
        if address.hostname == "ali-m-l.cztv.com" and address.path.startswith("/channels/lantian/channel21/"):
            continue  # This endpoint returned a 2023 recording under the CCTV-13 label.
        channel = "".join(number.groups())
        if (channel, address.hostname, address.path) in {
            ("1", "120.237.39.10", "/tsfile/live/1015_1.m3u8"),
            ("5", "173.208.234.146", "/live/cctv5p.m3u8"),
            ("5", "221.226.51.220", "/newlive/live/hls/6/live.m3u8"),
        }:
            continue  # These addresses were visually confirmed to carry different channels.
        if channel in CHANNELS and url not in groups[channel]:
            groups[channel].append(url)
    return groups


def refresh(previous, candidate, report_path, output):
    seeds = channels(previous)
    fresh = channels(candidate)
    report = json.loads(report_path.read_text(encoding="utf-8"))
    # All three timings measure time to receive media on the runner.
    times = {}
    for entry in report["entries"]:
        if entry.get("decode", {}).get("ok") and entry.get("final_check", {}).get("ok"):
            checks = [*entry["checks"], entry["final_check"]]
            times[entry["url"]] = median(c["elapsed_ms"] for c in checks)

    # Fast local routes can be absent upstream. Recheck just those without a fresh pass.
    missing = sorted({u for urls in seeds.values() for u in urls if u not in times})
    live = set(times)
    with ThreadPoolExecutor(max_workers=8) as pool:
        for url, result in zip(missing, pool.map(lambda u: decode("ffmpeg", u), missing)):
            if result["ok"]:
                live.add(url)

    lines = ["#EXTM3U"]
    for channel in CHANNELS:
        preferred = [u for u in seeds[channel] if u in live]
        additions = sorted((u for u in fresh[channel] if u in times), key=times.get)
        hosts = set()
        for url in [*preferred, *additions]:
            host = urlsplit(url).hostname
            if host in hosts:
                continue
            suffix = f"（备用{len(hosts)}）" if hosts else ""
            title = f"CCTV-{channel}"
            lines.extend([f'#EXTINF:-1 tvg-name="{title}" group-title="央视",{title}{suffix}', url])
            hosts.add(host)
            if len(hosts) == 3:
                break
        if not hosts:
            print(f"没有可复核的 CCTV-{channel} 线路，保留上一版快线")
            return
    staging = output.with_suffix(".tmp")
    staging.write_text("\n".join(lines) + "\n", encoding="utf-8")
    staging.replace(output)
    print(f"快线已复核：{len(CHANNELS)} 个频道，{(len(lines) - 1) // 2} 条线路")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for arg in ("previous", "candidate", "report", "output"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    refresh(args.previous, args.candidate, args.report, args.output)
