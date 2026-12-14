import os
import random
import re
import urllib.parse
import xml.etree.ElementTree as ET
from flask import Flask, jsonify, render_template, request
import requests

app = Flask(__name__)

KEYWORDS = [
    "mp3", "pdf", "epub", "wallpaper", "album", "remix",
    "soundtrack", "podcast", "pack", "nature", "space", "music",
    "archive", "collection", "lossless", "book", "art",
]

JUNK_KEYWORDS = [
    "yts", "yify", "rarbg", "1337x", "torrentgalaxy", "psa.", "__ia_", "_thumb",
]

TRACKERS = [
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://tracker.openbittorrent.com:6969/announce",
    "udp://tracker.leechers-paradise.org:6969/announce",
]

RSS_FEEDS = [
    "https://nyaa.si/?page=rss",
    "https://subsplease.org/rss/?t&r=720",
    "https://sukebei.nyaa.si/?page=rss",
    "https://tokyotosho.info/rss.php",
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json,application/xml,text/xml,application/rss+xml,*/*;q=0.8",
}


def is_junk(title: str) -> bool:
    low = (title or "").lower().strip()
    if not low or low.startswith("www."):
        return True
    return any(bad in low for bad in JUNK_KEYWORDS)


def make_magnet(info_hash: str, title: str) -> str:
    ih = info_hash.strip().lower()
    dn = f"&dn={urllib.parse.quote(title)}" if title else ""
    tr = "".join(f"&tr={urllib.parse.quote(t)}" for t in TRACKERS)
    return f"magnet:?xt=urn:btih:{ih}{dn}{tr}"


def fmt_size(size_bytes: int) -> str:
    if not size_bytes or size_bytes <= 0:
        return "RSS"
    val = float(size_bytes)
    for unit in ["B", "KB", "MB", "GB"]:
        if val < 1024.0:
            return f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{val:.1f} TB"


def parse_size_to_bytes(size_str: str) -> int:
    if not size_str:
        return 0
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(B|KB|MB|GB|TB|KiB|MiB|GiB|TiB)", size_str, re.I)
    if not m:
        return 0
    num = float(m.group(1))
    unit = m.group(2).upper()
    mult = {
        "B": 1,
        "KB": 1024,
        "KIB": 1024,
        "MB": 1024 ** 2,
        "MIB": 1024 ** 2,
        "GB": 1024 ** 3,
        "GIB": 1024 ** 3,
        "TB": 1024 ** 4,
        "TIB": 1024 ** 4,
    }.get(unit, 1)
    return int(num * mult)


def fetch_apibay_items(
    sampled_keywords: list[str],
    max_bytes: float,
    min_seeders: int,
    seen: set[str],
    limit: int,
) -> tuple[list[dict], list[str], int]:
    items = []
    used_kw = []
    blocked_403 = 0

    for kw in sampled_keywords:
        if len(items) >= limit:
            break
        try:
            resp = requests.get(
                "https://apibay.org/q.php",
                params={"q": kw},
                timeout=10,
                headers=HEADERS,
            )
            if resp.status_code == 403:
                blocked_403 += 1
                continue
            resp.raise_for_status()
            rows = resp.json()
            if not isinstance(rows, list) or not rows:
                continue

            used_kw.append(kw)
            random.shuffle(rows)
            for r in rows:
                if not isinstance(r, dict):
                    continue
                ih = str(r.get("info_hash") or "").strip().lower()
                title = str(r.get("name") or "").strip()
                seeders = int(r.get("seeders") or 0)
                size_bytes = int(r.get("size") or 0)

                if len(ih) != 40 or ih == "0" * 40 or seeders < min_seeders:
                    continue
                if ih in seen or is_junk(title):
                    continue
                if size_bytes > 0 and size_bytes > max_bytes:
                    continue

                seen.add(ih)
                items.append({
                    "title": title,
                    "info_hash": ih,
                    "magnet": make_magnet(ih, title),
                    "size_bytes": size_bytes,
                    "size_text": fmt_size(size_bytes),
                    "seeders": seeders,
                    "keyword": kw,
                    "source": "API",
                })
                if len(items) >= limit:
                    break
        except Exception as exc:
            app.logger.warning("API grab error (%s): %s", kw, exc)

    return items, used_kw, blocked_403


def fetch_rss_items(
    sampled_keywords: list[str],
    max_bytes: float,
    seen: set[str],
    limit: int,
) -> tuple[list[dict], list[str]]:
    items = []
    matched_kws = []
    if limit <= 0:
        return items, matched_kws

    feeds = list(RSS_FEEDS)
    random.shuffle(feeds)
    kw_low = [k.lower().strip() for k in sampled_keywords if k.strip()]

    for feed_url in feeds:
        if len(items) >= limit:
            break
        try:
            resp = requests.get(feed_url, timeout=10, headers=HEADERS)
            resp.raise_for_status()
            root = ET.fromstring(resp.text)
            entries = root.findall(".//item")
            random.shuffle(entries)

            for entry in entries:
                title = (entry.findtext("title") or "").strip()
                desc = (entry.findtext("description") or "").strip()
                raw_xml = ET.tostring(entry, encoding="unicode")

                m = re.search(r"urn:btih:([a-fA-F0-9]{40})", raw_xml, re.I)
                if not m:
                    continue

                ih = m.group(1).lower()
                if len(ih) != 40 or ih == "0" * 40:
                    continue
                if ih in seen or is_junk(title):
                    continue

                sz_bytes = parse_size_to_bytes(desc + " " + title)
                if sz_bytes > 0 and sz_bytes > max_bytes:
                    continue

                low_t = title.lower()
                hit_kw = next((k for k in kw_low if k in low_t), None)
                if hit_kw and hit_kw not in matched_kws:
                    matched_kws.append(hit_kw)

                seen.add(ih)
                items.append({
                    "title": title,
                    "info_hash": ih,
                    "magnet": make_magnet(ih, title),
                    "size_bytes": sz_bytes,
                    "size_text": fmt_size(sz_bytes),
                    "seeders": 10,
                    "keyword": hit_kw or "rss",
                    "source": "RSS",
                })
                if len(items) >= limit:
                    break
        except Exception as exc:
            app.logger.warning("RSS grab error (%s): %s", feed_url, exc)

    return items, matched_kws


def grab_torrents(max_size_mb: float = 150.0, min_seeders: int = 5, limit: int = 15):
    max_bytes = max(1.0, max_size_mb) * 1024 * 1024
    sampled_kw = random.sample(KEYWORDS, k=min(4, len(KEYWORDS)))
    seen = set()

    api_items, used_kw, blocked_403 = fetch_apibay_items(
        sampled_keywords=sampled_kw,
        max_bytes=max_bytes,
        min_seeders=min_seeders,
        seen=seen,
        limit=limit,
    )

    items = list(api_items)
    rss_kws = []

    if len(items) < limit:
        rss_items, rss_kws = fetch_rss_items(
            sampled_keywords=sampled_kw,
            max_bytes=max_bytes,
            seen=seen,
            limit=limit - len(items),
        )
        items.extend(rss_items)

    random.shuffle(items)
    all_kw = list(dict.fromkeys(used_kw + rss_kws))
    kw_label = ", ".join(all_kw) if all_kw else ", ".join(sampled_kw)

    note = ""
    if blocked_403 > 0 and not api_items:
        note = "apibay.org حجب خادم الاستضافة (403)، وتم الاعتماد على خلاصات BitTorrent RSS"

    return kw_label, items, note


@app.route("/")
def home():
    return render_template("index.html")


@app.route("/api/grab", methods=["POST"])
def api_grab():
    data = request.get_json(silent=True) or {}
    max_size_mb = float(data.get("max_size_mb") or 150)
    min_seeders = int(data.get("min_seeders") or 5)
    limit = max(1, min(30, int(data.get("limit") or 15)))

    kw, items, note = grab_torrents(
        max_size_mb=max_size_mb,
        min_seeders=min_seeders,
        limit=limit,
    )
    return jsonify({
        "ok": True,
        "keyword": kw,
        "count": len(items),
        "note": note,
        "items": items,
    })


@app.route("/health")
def health():
    return jsonify({"status": "ok"})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
