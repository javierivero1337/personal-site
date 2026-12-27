#!/usr/bin/env python3
"""Refresh data/reads.json and img/covers from a Goodreads library CSV export.

Usage:
  python3 scripts/sync_reads.py
  python3 scripts/sync_reads.py --csv data/goodreads_library_export.csv
  python3 scripts/sync_reads.py --years 6
  python3 scripts/sync_reads.py --force-covers
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from threading import Lock

try:
    from PIL import Image
except ImportError as exc:  # pragma: no cover
    raise SystemExit("Pillow is required. Install with: pip install pillow") from exc

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CSV_CANDIDATES = [
    ROOT / "data" / "goodreads_library_export.csv",
    ROOT / "data" / "goodreads.csv",
]
READS_JSON = ROOT / "data" / "reads.json"
COVERS_DIR = ROOT / "img" / "covers"
COVER_WIDTH = 280
WEBP_QUALITY = 80
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
JSONLD_RE = re.compile(
    r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.I | re.S,
)

print_lock = Lock()
ol_lock = Lock()
ol_timestamps: list[float] = []


def log(message: str) -> None:
    with print_lock:
        print(message, flush=True)


def clean_isbn(value: str | None) -> str:
    raw = (value or "").strip()
    if raw.startswith('="') and raw.endswith('"'):
        raw = raw[2:-1]
    raw = raw.replace("-", "").replace(" ", "").strip()
    if raw in {"", '""'}:
        return ""
    return raw


def parse_rating(value: str | None) -> float:
    try:
        rating = float(value or 0)
    except ValueError:
        return 0.0
    return rating if rating > 0 else 0.0


def parse_pages(value: str | None) -> int | None:
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        pages = int(float(raw))
    except ValueError:
        return None
    return pages if pages > 0 else None


def parse_date_read(value: str | None) -> tuple[str | None, int | None]:
    raw = (value or "").strip()
    if not raw:
        return None, None
    for fmt in ("%Y/%m/%d", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            parsed = datetime.strptime(raw, fmt)
            return parsed.strftime("%Y-%m-%d"), parsed.year
        except ValueError:
            continue
    year_match = re.match(r"(\d{4})", raw)
    if year_match:
        return raw, int(year_match.group(1))
    return raw, None


def find_csv(explicit: str | None) -> Path:
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_absolute():
            path = (Path.cwd() / path).resolve()
        if not path.exists():
            raise SystemExit(f"CSV not found: {path}")
        return path
    for candidate in DEFAULT_CSV_CANDIDATES:
        if candidate.exists():
            return candidate
    csvs = sorted((ROOT / "data").glob("*.csv"))
    if len(csvs) == 1:
        return csvs[0]
    raise SystemExit(
        "No Goodreads CSV found. Pass --csv or place a file at data/goodreads_library_export.csv"
    )


def load_read_books(csv_path: Path, years: int = 6, as_of_year: int | None = None) -> list[dict]:
    with csv_path.open(newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.DictReader(handle))

    books = []
    seen: set[str] = set()
    for row in rows:
        if (row.get("Exclusive Shelf") or "").strip() != "read":
            continue
        book_id = (row.get("Book Id") or "").strip()
        if not book_id or book_id in seen:
            continue
        seen.add(book_id)
        date_read, year = parse_date_read(row.get("Date Read"))
        author = (row.get("Author") or "").strip()
        extra = (row.get("Additional Authors") or "").strip()
        if extra:
            author = f"{author}, {extra}" if author else extra
        books.append(
            {
                "bookId": book_id,
                "title": (row.get("Title") or "").strip(),
                "author": author,
                "rating": parse_rating(row.get("My Rating")),
                "dateRead": date_read,
                "year": year,
                "pages": parse_pages(row.get("Number of Pages")),
                "goodreadsUrl": f"https://www.goodreads.com/book/show/{book_id}",
                "isbn13": clean_isbn(row.get("ISBN13")),
                "isbn": clean_isbn(row.get("ISBN")),
            }
        )
    current_year = as_of_year or datetime.now().year
    min_year = current_year - years + 1
    dated = [
        book
        for book in books
        if book["year"] is not None and min_year <= book["year"] <= current_year
    ]
    dated.sort(key=lambda b: (b["year"] or 0, b["dateRead"] or "", b["title"].lower()), reverse=True)
    return dated


def request(url: str, timeout: int = 30) -> tuple[int, bytes, str]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,image/avif,image/webp,image/*,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            content_type = response.headers.get("Content-Type", "")
            return response.status, response.read(), content_type
    except urllib.error.HTTPError as err:
        return err.code, err.read() if err.fp else b"", err.headers.get("Content-Type", "") if err.headers else ""
    except Exception:
        return 0, b"", ""


def request_with_retry(url: str, attempts: int = 4, timeout: int = 30) -> tuple[int, bytes, str]:
    delay = 1.0
    last = (0, b"", "")
    for attempt in range(attempts):
        status, body, content_type = request(url, timeout=timeout)
        last = (status, body, content_type)
        if status == 200 and body:
            return last
        if status in {404, 410}:
            return last
        time.sleep(delay)
        delay *= 2
    return last


def extract_goodreads_image(html: str) -> str | None:
    for match in JSONLD_RE.finditer(html):
        try:
            data = json.loads(match.group(1))
        except json.JSONDecodeError:
            continue
        candidates = data if isinstance(data, list) else [data]
        for item in candidates:
            if not isinstance(item, dict):
                continue
            image = item.get("image")
            if isinstance(image, list) and image:
                image = image[0]
            if isinstance(image, dict):
                image = image.get("url")
            if isinstance(image, str) and image.startswith("http") and "nophoto" not in image:
                return image
    og = re.search(r'property=["\']og:image["\']\s+content=["\']([^"\']+)["\']', html)
    if og and "nophoto" not in og.group(1):
        return og.group(1)
    return None


def fetch_goodreads_cover_url(book_id: str) -> str | None:
    status, body, _ = request_with_retry(f"https://www.goodreads.com/book/show/{book_id}")
    if status != 200 or not body:
        return None
    html = body.decode("utf-8", "replace")
    return extract_goodreads_image(html)


def wait_for_open_library_slot() -> None:
    # Open Library ISBN cover lookups are limited to 100 requests / 5 minutes.
    while True:
        with ol_lock:
            now = time.time()
            while ol_timestamps and now - ol_timestamps[0] > 300:
                ol_timestamps.pop(0)
            if len(ol_timestamps) < 90:
                ol_timestamps.append(now)
                return
            sleep_for = 300 - (now - ol_timestamps[0]) + 0.25
        time.sleep(max(sleep_for, 0.5))


def fetch_open_library_cover(isbn: str) -> bytes | None:
    if not isbn:
        return None
    wait_for_open_library_slot()
    url = f"https://covers.openlibrary.org/b/isbn/{isbn}-L.jpg?default=false"
    status, body, content_type = request_with_retry(url, attempts=3, timeout=25)
    if status != 200 or not body:
        return None
    if "gif" in content_type and len(body) < 100:
        return None
    if len(body) < 800:
        return None
    return body


def download_image(url: str) -> bytes | None:
    status, body, content_type = request_with_retry(url, attempts=3, timeout=25)
    if status != 200 or not body or len(body) < 800:
        return None
    if "text/html" in content_type:
        return None
    return body


def save_cover(image_bytes: bytes, dest: Path) -> bool:
    try:
        image = Image.open(BytesIO(image_bytes))
        image.load()
    except Exception:
        return False
    if image.width < 40 or image.height < 40:
        return False
    if image.mode not in {"RGB", "L"}:
        image = image.convert("RGB")
    elif image.mode == "L":
        image = image.convert("RGB")
    if image.width > COVER_WIDTH:
        height = max(1, round(image.height * (COVER_WIDTH / image.width)))
        image = image.resize((COVER_WIDTH, height), Image.Resampling.LANCZOS)
    dest.parent.mkdir(parents=True, exist_ok=True)
    image.save(dest, "WEBP", quality=WEBP_QUALITY, method=6)
    return dest.exists() and dest.stat().st_size > 400


def resolve_cover(book: dict, force: bool) -> str | None:
    dest = COVERS_DIR / f"{book['bookId']}.webp"
    rel = f"img/covers/{book['bookId']}.webp"
    if dest.exists() and dest.stat().st_size > 400 and not force:
        return rel

    image_bytes = None
    cover_url = fetch_goodreads_cover_url(book["bookId"])
    if cover_url:
        image_bytes = download_image(cover_url)

    if image_bytes is None:
        for isbn in (book.get("isbn13"), book.get("isbn")):
            image_bytes = fetch_open_library_cover(isbn or "")
            if image_bytes:
                break

    if image_bytes and save_cover(image_bytes, dest):
        return rel
    if dest.exists() and dest.stat().st_size > 400:
        return rel
    return None


def public_book(book: dict, cover: str | None) -> dict:
    return {
        "bookId": book["bookId"],
        "title": book["title"],
        "author": book["author"],
        "rating": book["rating"],
        "dateRead": book["dateRead"],
        "year": book["year"],
        "pages": book["pages"],
        "goodreadsUrl": book["goodreadsUrl"],
        "cover": cover,
    }


def prune_unused_covers(book_ids: set[str]) -> None:
    if not COVERS_DIR.exists():
        return
    for path in COVERS_DIR.glob("*.webp"):
        if path.stem not in book_ids:
            path.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync Goodreads reads into data/reads.json")
    parser.add_argument("--csv", help="Path to a Goodreads library export CSV")
    parser.add_argument("--force-covers", action="store_true", help="Redownload every cover")
    parser.add_argument("--workers", type=int, default=3, help="Concurrent cover fetch workers")
    parser.add_argument("--skip-covers", action="store_true", help="Only rebuild JSON; keep existing covers")
    parser.add_argument(
        "--years",
        type=int,
        default=6,
        help="Keep dated reads from the last N calendar years (default: 6)",
    )
    parser.add_argument(
        "--as-of-year",
        type=int,
        default=None,
        help="Calendar year used as the end of the --years window (default: current year)",
    )
    args = parser.parse_args()
    if args.years < 1:
        raise SystemExit("--years must be at least 1")

    csv_path = find_csv(args.csv)
    as_of_year = args.as_of_year or datetime.now().year
    min_year = as_of_year - args.years + 1
    books = load_read_books(csv_path, years=args.years, as_of_year=as_of_year)
    log(
        f"Loaded {len(books)} read-shelf books from {csv_path} "
        f"({min_year}-{as_of_year}; undated and older years excluded)"
    )

    COVERS_DIR.mkdir(parents=True, exist_ok=True)
    READS_JSON.parent.mkdir(parents=True, exist_ok=True)

    covers: dict[str, str | None] = {}
    if args.skip_covers:
        for book in books:
            dest = COVERS_DIR / f"{book['bookId']}.webp"
            covers[book["bookId"]] = (
                f"img/covers/{book['bookId']}.webp" if dest.exists() else None
            )
    else:
        workers = max(1, min(args.workers, 4))
        done = 0
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(resolve_cover, book, args.force_covers): book for book in books
            }
            for future in as_completed(futures):
                book = futures[future]
                try:
                    covers[book["bookId"]] = future.result()
                except Exception as err:
                    log(f"Cover failed for {book['bookId']} ({book['title']}): {err}")
                    covers[book["bookId"]] = None
                done += 1
                if done % 25 == 0 or done == len(books):
                    have = sum(1 for value in covers.values() if value)
                    log(f"Covers {done}/{len(books)} processed, {have} saved")

    public = [public_book(book, covers.get(book["bookId"])) for book in books]
    payload = {
        "generatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "fromYear": min_year,
        "toYear": as_of_year,
        "count": len(public),
        "books": public,
    }
    READS_JSON.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    prune_unused_covers({book["bookId"] for book in books})

    missing = sum(1 for book in public if not book["cover"])
    log(f"Wrote {READS_JSON.relative_to(ROOT)} ({len(public)} books, {missing} without covers)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
