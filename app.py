import os
import random
import urllib.parse
from flask import Flask, jsonify, render_template, request
import requests

app = Flask(__name__)

DEFAULT_KEYWORDS = [
    "mp3", "pdf", "epub", "wallpaper", "album", "remix",
    "soundtrack", "podcast", "pack", "nature", "space", "music",
]

JUNK_KEYWORDS = [
    "yts", "yify", "rarbg", "1337x", "torrentgalaxy", "psa.", "__ia_", "_thumb",
]

DEFAULT_TRACKERS = [
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
]


def is_junk_title(title: str) -> bool:
    low = (title or "").lower().strip()
    if not low or low.startswith("www."):
        return True
    return any(bad in low for bad in JUNK_KEYWORDS)


def build_magnet(info_hash: str, title: str) -> str:
    ih = info_hash.strip().lower()
    dn = f"&dn={urllib.parse.quote(title)}" if title else ""
    tr = "".join(f"&tr={urllib.parse.quote(t)}" for t in DEFAULT_TRACKERS)
    return f"magnet:?xt=urn:btih:{ih}{dn}{tr}"


def format_size(size_bytes: int) -> str:
    if not size_bytes or size_bytes <= 0:
        return "0 B"
    val = float(size_bytes)
    for unit in ["B", "KB", "MB", "GB"]:
        if val < 1024.0:
            return f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{val:.1f} TB"


def hunt_random_items(
    max_size_mb: float = 150.0,
    min_seeders: int = 5,
    allowed_exts: set[str] | None = None,
    limit: int = 15,
) -> tuple[list[dict], str]:
    max_bytes = max(1.0, max_size_mb) * 1024 * 1024
    sampled_keywords = random.sample(
        DEFAULT_KEYWORDS, k=min(3, len(DEFAULT_KEYWORDS))
    )
    results: list[dict] = []
    seen_hashes: set[str] = set()
    used_keywords: list[str] = []

    for kw in sampled_keywords:
        try:
            resp = requests.get(
                "https://apibay.org/q.php",
                params={"q": kw},
                timeout=12,
                headers={"User-Agent": "Mozilla/5.0 SkyGrabber-Web/1.0"},
            )
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, list) or not data:
                continue

            used_keywords.append(kw)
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
                if ih in seen_hashes or is_junk_title(title):
                    continue
                if size_bytes > 0 and size_bytes > max_bytes:
                    continue

                ext = title.rsplit(".", 1)[-1].lower() if "." in title else "pack"
                low_title = title.lower()
                if allowed_exts and not (
                    ext in allowed_exts
                    or any(f".{e}" in low_title or e in low_title for e in allowed_exts)
                ):
                    continue

                seen_hashes.add(ih)
                results.append({
                    "title": title,
                    "info_hash": ih,
                    "magnet": build_magnet(ih, title),
                    "size_bytes": size_bytes,
                    "size_text": format_size(size_bytes),
                    "seeders": seeders,
                    "ext": ext,
                    "keyword": kw,
                })

                if len(results) >= limit:
                    return results, ", ".join(used_keywords)
        except Exception as exc:
            app.logger.warning("Hunt error for '%s': %s", kw, exc)

    return results, ", ".join(used_keywords)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/hunt", methods=["POST"])
def api_hunt():
    payload = request.get_json(silent=True) or {}
    max_size_mb = float(payload.get("max_size_mb") or 150)
    min_seeders = int(payload.get("min_seeders") or 5)
    raw_exts = str(payload.get("exts") or "").strip().lower()
    limit = max(1, min(30, int(payload.get("limit") or 15)))

    allowed_exts = (
        {e.strip().lstrip(".") for e in raw_exts.split(",") if e.strip()}
        if raw_exts
        else None
    )

    items, used_kw = hunt_random_items(
        max_size_mb=max_size_mb,
        min_seeders=min_seeders,
        allowed_exts=allowed_exts,
        limit=limit,
    )
    return jsonify({
        "ok": True,
        "count": len(items),
        "keywords": used_kw,
        "items": items,
    })


@app.route("/health")
def health():
    return jsonify({"status": "ok"})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
