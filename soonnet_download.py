#!/usr/bin/env python3
"""Download original lossless photos from a public Soonnet album page."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen


API_URL = (
    "https://api.soonnet.org/api/services/app/"
    "PhotoGalleryConfigAppSerivce/GetPhotoGalleryList"
)

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0 Safari/537.36"
)


@dataclass(frozen=True)
class AlbumRequest:
    source_url: str
    album_id: int
    page: int
    page_size: int
    sorting: str
    sort_asc: str
    active_name: str

    @property
    def skip_count(self) -> int:
        return (self.page - 1) * self.page_size


@dataclass(frozen=True)
class PhotoDownload:
    index: int
    photo_id: int
    filename: str
    url: str


def positive_int(value: str, field_name: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ValueError(f"{field_name} must be an integer: {value!r}") from exc
    if parsed < 1:
        raise ValueError(f"{field_name} must be greater than 0: {value!r}")
    return parsed


def first_query_value(query: dict[str, list[str]], key: str, default: str = "") -> str:
    values = query.get(key)
    if not values:
        return default
    return values[0]


def parse_album_url(url: str) -> AlbumRequest:
    parsed = urlparse(url)
    query = parse_qs(parsed.query, keep_blank_values=True)

    album_raw = first_query_value(query, "id")
    if not album_raw:
        raise ValueError("Album URL must include an id query parameter.")

    active_name = first_query_value(query, "activename")
    current_size = first_query_value(query, "currentSize")

    return AlbumRequest(
        source_url=url,
        album_id=positive_int(album_raw, "id"),
        page=positive_int(first_query_value(query, "currentPage", "1"), "currentPage"),
        page_size=(
            positive_int(current_size, "currentSize")
            if current_size
            else 50
            if active_name == "photo"
            else 36
        ),
        sorting=first_query_value(query, "Sorting"),
        sort_asc=first_query_value(query, "sortASC", "ascending") or "ascending",
        active_name=active_name,
    )


def album_payload(album: AlbumRequest, number: str | None = None) -> dict[str, Any]:
    payload = {
        "Id": album.album_id,
        "SkipCount": album.skip_count,
        "MaxResultCount": album.page_size,
        "SGL_PG_CPublicshare": True,
        "Sorting": album.sorting,
        "sortASC": album.sort_asc,
        "SGL_AddTimerDate": "",
    }
    if number:
        payload["SGL_PG_LPhotoKey"] = number
    return payload


def apply_number_search_confirmation(
    album: AlbumRequest, number: str | None
) -> AlbumRequest:
    if number and album.page != 1:
        return replace(album, page=1)
    return album


def request_json(payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    request = Request(
        API_URL,
        data=body,
        headers={
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json;charset=UTF-8",
            "User-Agent": DEFAULT_USER_AGENT,
        },
        method="POST",
    )
    with urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def extract_photo_page(data: dict[str, Any]) -> tuple[int, list[dict[str, Any]]]:
    if not data.get("success"):
        error = data.get("error") or {}
        raise RuntimeError(error.get("message") or "Soonnet API returned success=false")

    result = data.get("result") or {}
    page_detail = result.get("photoGalleryListDtl") or {}
    total_count = int(page_detail.get("totalCount") or 0)
    items = page_detail.get("items") or []
    if not isinstance(items, list):
        raise RuntimeError("Soonnet API response did not include a photo item list.")
    return total_count, items


def fetch_album_items(
    album: AlbumRequest,
    number: str | None,
    timeout: float,
    max_items: int | None,
) -> tuple[int, list[dict[str, Any]], int]:
    data = request_json(album_payload(album, number=number), timeout=timeout)
    total_count, items = extract_photo_page(data)

    if not number:
        return total_count, items, 1

    pages_fetched = 1
    all_items = list(items)
    seen_ids = {item.get("id") for item in all_items}

    while len(all_items) < total_count:
        if max_items is not None and len(all_items) >= max_items:
            break

        next_album = replace(album, page=album.page + pages_fetched)
        data = request_json(album_payload(next_album, number=number), timeout=timeout)
        latest_total_count, page_items = extract_photo_page(data)
        total_count = latest_total_count
        pages_fetched += 1

        if not page_items:
            break

        new_item_count = 0
        for item in page_items:
            item_id = item.get("id")
            if item_id in seen_ids:
                continue
            all_items.append(item)
            seen_ids.add(item_id)
            new_item_count += 1

        if new_item_count == 0:
            break

    return total_count, all_items, pages_fetched


def sanitize_filename_part(value: str) -> str:
    value = value.strip()
    value = re.sub(r"[^A-Za-z0-9._-]+", "_", value)
    value = value.strip("._")
    return value or "photo"


def extension_from_item(item: dict[str, Any]) -> str:
    raw = str(item.get("sgL_PG_LPhotoOldExtensionName") or ".jpg").strip()
    if not raw:
        return ".jpg"
    if not raw.startswith("."):
        raw = "." + raw
    cleaned = re.sub(r"[^A-Za-z0-9]+", "", raw[1:])
    return f".{cleaned or 'jpg'}"


def is_lossless_download_url(url: str) -> bool:
    query = parse_qs(urlparse(url).query)
    return first_query_value(query, "LokDLT").lower() == "l"


def get_lossless_url(item: dict[str, Any]) -> str | None:
    urls = item.get("downUrl") or []
    if not isinstance(urls, list):
        return None
    for url in urls:
        if isinstance(url, str) and is_lossless_download_url(url):
            return url
    return None


def build_downloads(items: list[dict[str, Any]], limit: int | None) -> tuple[list[PhotoDownload], list[str]]:
    downloads: list[PhotoDownload] = []
    skipped: list[str] = []

    selected_items = items[:limit] if limit is not None else items
    for index, item in enumerate(selected_items, start=1):
        photo_id = item.get("id")
        photo_name = str(item.get("sgL_PG_LPhotoName") or photo_id or "photo")
        url = get_lossless_url(item)

        if not isinstance(photo_id, int):
            skipped.append(f"item {index}: missing numeric photo id")
            continue
        if not url:
            skipped.append(f"{photo_id}: missing LokDLT=l download URL")
            continue

        filename = (
            f"{index:03d}_{photo_id}_"
            f"{sanitize_filename_part(photo_name)}{extension_from_item(item)}"
        )
        downloads.append(
            PhotoDownload(index=index, photo_id=photo_id, filename=filename, url=url)
        )

    return downloads, skipped


def output_dir_for(album: AlbumRequest, output: str | None, number: str | None) -> Path:
    if output:
        return Path(output).expanduser()
    if number:
        return Path("downloads") / f"soonnet_{album.album_id}_number_{sanitize_filename_part(number)}"
    return Path("downloads") / f"soonnet_{album.album_id}_page_{album.page}"


def download_file(
    photo: PhotoDownload,
    destination: Path,
    timeout: float,
    retries: int,
    overwrite: bool,
) -> str:
    if destination.exists() and destination.stat().st_size > 0 and not overwrite:
        return "skipped"

    request = Request(
        photo.url,
        headers={
            "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
            "User-Agent": DEFAULT_USER_AGENT,
        },
        method="GET",
    )

    last_error: Exception | None = None
    tmp_destination = destination.with_name(destination.name + ".part")

    for attempt in range(1, retries + 1):
        try:
            with urlopen(request, timeout=timeout) as response:
                content_type = response.headers.get("Content-Type", "")
                if "text/html" in content_type.lower():
                    raise RuntimeError(f"unexpected HTML response for {photo.photo_id}")

                with tmp_destination.open("wb") as file:
                    while True:
                        chunk = response.read(1024 * 128)
                        if not chunk:
                            break
                        file.write(chunk)

            if tmp_destination.stat().st_size == 0:
                raise RuntimeError(f"empty download for {photo.photo_id}")
            os.replace(tmp_destination, destination)
            return "downloaded"
        except (HTTPError, URLError, OSError, RuntimeError) as exc:
            last_error = exc
            if tmp_destination.exists():
                tmp_destination.unlink()
            if attempt < retries:
                time.sleep(min(2 * attempt, 5))

    raise RuntimeError(str(last_error) if last_error else "download failed")


def print_header(
    album: AlbumRequest,
    total_count: int,
    item_count: int,
    output_dir: Path,
    number: str | None,
    source_page: int,
    pages_fetched: int,
) -> None:
    print(f"Album id: {album.album_id}")
    print(f"Page: {album.page}")
    print(f"Page size: {album.page_size}")
    print(f"Skip count: {album.skip_count}")
    if number:
        print(f"Bib number search: {number}")
        print("Number search scope: all filtered photos")
        print(f"Search result pages fetched: {pages_fetched}")
        if source_page != album.page:
            print(f"Number search confirmation reset page: {source_page} -> {album.page}")
    print(f"Album total reported by API: {total_count}")
    print(f"Items loaded for download: {item_count}")
    print(f"Output directory: {output_dir}")


def run(args: argparse.Namespace) -> int:
    source_album = parse_album_url(args.url)
    number = normalize_optional_text(args.number)
    album = apply_number_search_confirmation(source_album, number)
    total_count, items, pages_fetched = fetch_album_items(
        album,
        number=number,
        timeout=args.timeout,
        max_items=args.max,
    )

    output_dir = output_dir_for(album, args.output, number=number)
    downloads, skipped_before_download = build_downloads(items, args.max)

    print_header(
        album,
        total_count=total_count,
        item_count=len(items),
        output_dir=output_dir,
        number=number,
        source_page=source_album.page,
        pages_fetched=pages_fetched,
    )
    if args.max is not None:
        print(f"Max downloads requested: {args.max}")
    print(f"Lossless URLs found: {len(downloads)}")

    if skipped_before_download:
        print("")
        print("Items without usable lossless URL:")
        for message in skipped_before_download:
            print(f"  - {message}")

    if args.dry_run:
        print("")
        print("Dry run only. Planned files:")
        for photo in downloads:
            print(f"  {photo.filename}")
            print(f"    {photo.url}")
        return 0 if downloads else 1

    output_dir.mkdir(parents=True, exist_ok=True)

    downloaded = 0
    skipped = 0
    failed: list[str] = []

    for photo in downloads:
        destination = output_dir / photo.filename
        try:
            status = download_file(
                photo,
                destination,
                timeout=args.timeout,
                retries=args.retries,
                overwrite=args.overwrite,
            )
            if status == "downloaded":
                downloaded += 1
                print(f"[downloaded] {photo.filename}")
            else:
                skipped += 1
                print(f"[skipped]    {photo.filename}")
        except RuntimeError as exc:
            failed.append(f"{photo.filename}: {exc}")
            print(f"[failed]     {photo.filename}: {exc}", file=sys.stderr)

        if args.delay > 0:
            time.sleep(args.delay)

    print("")
    print("Summary:")
    print(f"  Downloaded: {downloaded}")
    print(f"  Skipped existing: {skipped}")
    print(f"  Failed: {len(failed)}")
    print(f"  Missing lossless URL: {len(skipped_before_download)}")

    if failed:
        print("")
        print("Failed files:")
        for message in failed:
            print(f"  - {message}")

    return 1 if failed or not downloads else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Download original lossless photos from a Soonnet album page."
    )
    parser.add_argument("url", help="Soonnet albumviewPhotostream URL")
    parser.add_argument(
        "-o",
        "--output",
        help="Output directory. Defaults to downloads/soonnet_<album_id>_page_<page>/",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print planned downloads without writing image files.",
    )
    parser.add_argument(
        "--max",
        type=positive_cli_int,
        help="Limit the number of photos processed from the current page.",
    )
    parser.add_argument(
        "--number",
        "--bib",
        "--photo-key",
        dest="number",
        help=(
            "Filter by the bib number search box on the album page. "
            "Equivalent to entering a number and pressing confirm, so the "
            "search starts from page 1 and downloads all filtered photos. "
            "Leading zeroes are preserved, for example --number 030."
        ),
    )
    parser.add_argument(
        "--delay",
        type=non_negative_float,
        default=0.5,
        help="Seconds to wait between downloads. Default: 0.5",
    )
    parser.add_argument(
        "--retries",
        type=positive_cli_int,
        default=3,
        help="Download retry count per file. Default: 3",
    )
    parser.add_argument(
        "--timeout",
        type=positive_float,
        default=30.0,
        help="HTTP timeout in seconds. Default: 30",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing non-empty files instead of skipping them.",
    )
    return parser


def positive_cli_int(value: str) -> int:
    return positive_int(value, "value")


def normalize_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        raise ValueError("number must not be empty")
    return stripped


def positive_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"must be a number: {value!r}") from exc
    if parsed <= 0:
        raise argparse.ArgumentTypeError(f"must be greater than 0: {value!r}")
    return parsed


def non_negative_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"must be a number: {value!r}") from exc
    if parsed < 0:
        raise argparse.ArgumentTypeError(f"must be greater than or equal to 0: {value!r}")
    return parsed


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        return run(args)
    except (HTTPError, URLError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
