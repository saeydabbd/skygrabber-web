import os
import random
import re
import urllib.parse
import xml.etree.ElementTree as ET
from flask import Flask, jsonify, render_template, request
import requests

app = Flask(__name__)

DEFAULT_KEYWORDS = [
    "mp3", "pdf", "epub", "wallpaper", "album", "remix",
    "soundtrack", "podcast", "pack", "nature", "space", "music",
    "archive", "collection", "lossless", "book", "art",
]

DEFAULT_JUNK_KEYWORDS = [
    "yts", "yify", "rarbg", "1337x", "torrentgalaxy", "psa.", "__ia_", "_thumb",
]

DEFAULT_TRACKERS = [
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://tracker.openbittorrent.com:6969/announce",
]

RSS_FEEDS = [
    "https://nyaa.si/?page=rss",
    "https://subsplease.org/rss/?t&r=720",
]


def is_junk_title(title: str, junk_list: list[str]) -> bool:
    low = (title or "").lower().strip()
    if not low or low.startswith("www."):
        return True
    return any(bad in low for bad in junk_list)


def build_magnet(info_hash: str, title: str) -> str:
    ih = info_hash.strip().lower()
    dn = f"&dn={urllib.parse.quote(title)}" if title else ""
    tr = "".join(f"&tr={urllib.parse.quote(t)}" for t in DEFAULT_TRACKERS)
    return f"magnet:?xt=urn:btih:{ih}{dn}{tr}"


def format_size(size_bytes: int) -> str:
    if not size_bytes or size_bytes <= 0:
        return "غير محدد"
    val = float(size_bytes)
    for unit in ["B", "KB", "MB", "GB"]:
        if val < 1024.0:
            return f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{val:.1f} TB"


def extract_ext(title: str) -> str:
    if "." in title:
        candidate = title.rsplit(".", 1)[-1].lower().strip()
        if 1 <= len(candidate) <= 6 and candidate.isalnum():
            return candidate
    return "pack"


def fetch_from_apibay(
    keywords: list[str],
    max_bytes: float,
    min_seeders: int,
    allowed_exts: set[str] | None,
    junk_list: list[str],
    seen_hashes: set[str],
    limit: int,
) -> tuple[list[dict], list[str]]:
    found: list[dict] = []
    used_kw: list[str] = []

    for kw in keywords:
        if len(found) >= limit:
            break
        try:
            resp = requests.get(
                "https://apibay.org/q.php",
                params={"q": kw},
                timeout=12,
                headers={"User-Agent": "Mozilla/5.0 SkyGrabber-Web/2.0"},
            )
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, list) or not data:
                continue

            used_kw.append(kw)
            random.shuffle(data)

            for row in data:
                if not isinstance(row, dict):
                    continue
                ih = str(row.get("info_hash") or "").strip().lower()
                title = str(row.get("name") or "").strip()
                seeders = int(row.get("seeders") or 0)
                size_bytes = int(row.get("size") or 0)

                if len(ih) != 40 or ih == "0" * 40 or seeders < min_seeders:
                    continue
                if ih in seen_hashes or is_junk_title(title, junk_list):
                    continue
                if size_bytes > 0 and size_bytes > max_bytes:
                    continue

                ext = extract_ext(title)
                low_title = title.lower()
                if allowed_exts and not (
                    ext in allowed_exts
                    or any(f".{e}" in low_title or e in low_title for e in allowed_exts)
                ):
                    continue

                seen_hashes.add(ih)
                found.append({
                    "title": title,
                    "info_hash": ih,
                    "magnet": build_magnet(ih, title),
                    "size_bytes": size_bytes,
                    "size_text": format_size(size_bytes),
                    "seeders": seeders,
                    "ext": ext,
                    "keyword": kw,
                    "source": "API",
                })
                if len(found) >= limit:
                    break
        except Exception as exc:
            app.logger.warning("API hunt error (%s): %s", kw, exc)

    return found, used_kw


def fetch_from_rss(
    allowed_exts: set[str] | None,
    junk_list: list[str],
    seen_hashes: set[str],
    limit: int,
) -> list[dict]:
    found: list[dict] = []
    if limit <= 0:
        return found

    feeds = list(RSS_FEEDS)
    random.shuffle(feeds)

    for feed_url in feeds:
        if len(found) >= limit:
            break
        try:
            resp = requests.get(
                feed_url,
                timeout=10,
                headers={"User-Agent": "Mozilla/5.0 SkyGrabber-Web/2.0"},
            )
            resp.raise_for_status()
            root = ET.fromstring(resp.text)
            items = root.findall(".//item")
            random.shuffle(items)

            for item in items:
                title = (item.findtext("title") or "").strip()
                raw_xml = ET.tostring(item, encoding="unicode")
                m = re.search(r"urn:btih:([a-fA-F0-9]{40})", raw_xml)
                if not m:
                    continue

                ih = m.group(1).lower()
                if ih in seen_hashes or is_junk_title(title, junk_list):
                    continue

                ext = extract_ext(title)
                low_title = title.lower()
                if allowed_exts and not (
                    ext in allowed_exts
                    or any(f".{e}" in low_title or e in low_title for e in allowed_exts)
                ):
                    continue

                seen_hashes.add(ih)
                found.append({
                    "title": title,
                    "info_hash": ih,
                    "magnet": build_magnet(ih, title),
                    "size_bytes": 0,
                    "size_text": "RSS",
                    "seeders": 10,
                    "ext": ext,
                    "keyword": "rss",
                    "source": "RSS",
                })
                if len(found) >= limit:
                    break
        except Exception as exc:
            app.logger.warning("RSS hunt error (%s): %s", feed_url, exc)

    return found


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/hunt", methods=["POST"])
def api_hunt():
    payload = request.get_json(silent=True) or {}

    max_size_mb = float(payload.get("max_size_mb") or 250)
    min_seeders = int(payload.get("min_seeders") or 5)
    limit = max(1, min(40, int(payload.get("limit") or 15)))
    use_rss = bool(payload.get("use_rss", True))

    raw_exts = str(payload.get("exts") or "").strip().lower()
    allowed_exts = (
        {e.strip().lstrip(".") for e in raw_exts.split(",") if e.strip()}
        if raw_exts
        else None
    )

    raw_keywords = str(payload.get("keywords") or "").strip()
    if raw_keywords:
        pool = [k.strip() for k in raw_keywords.split(",") if k.strip()]
    else:
        pool = list(DEFAULT_KEYWORDS)

    sampled_kw = random.sample(pool, k=min(4, len(pool))) if pool else ["music"]

    raw_junk = str(payload.get("junk_keywords") or "").strip().lower()
    extra_junk = [j.strip() for j in raw_junk.split(",") if j.strip()]
    junk_list = list(set(DEFAULT_JUNK_KEYWORDS + extra_junk))

    exclude_hashes = {
        str(h).strip().lower()
        for h in (payload.get("seen_hashes") or [])
        if isinstance(h, str)
    }

    max_bytes = max(1.0, max_size_mb) * 1024 * 1024
    items, used_kw = fetch_from_apibay(
        keywords=sampled_kw,
        max_bytes=max_bytes,
        min_seeders=min_seeders,
        allowed_exts=allowed_exts,
        junk_list=junk_list,
        seen_hashes=exclude_hashes,
        limit=limit,
    )

    if use_rss and len(items) < limit:
        rss_items = fetch_from_rss(
            allowed_exts=allowed_exts,
            junk_list=junk_list,
            seen_hashes=exclude_hashes,
            limit=limit - len(items),
        )
        items.extend(rss_items)

    random.shuffle(items)

    return jsonify({
        "ok": True,
        "count": len(items),
        "keywords": ", ".join(used_kw) if used_kw else "RSS",
        "items": items,
    })


@app.route("/health")
def health():
    return jsonify({"status": "ok"})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
