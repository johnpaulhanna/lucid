#!/usr/bin/env python3
"""Check public job records and reduce candidates to a compact shortlist."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from html import unescape
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


MAX_RESPONSE_BYTES = 2_000_000
GREENHOUSE_API = "https://boards-api.greenhouse.io/v1/boards"
GREENHOUSE_WEB = "job-boards.greenhouse.io"
GREENHOUSE_HOSTS = {GREENHOUSE_WEB, "boards.greenhouse.io", "boards-api.greenhouse.io"}
LEVER_HOSTS = {
    "api.lever.co": "us",
    "jobs.lever.co": "us",
    "api.eu.lever.co": "eu",
    "jobs.eu.lever.co": "eu",
}
TRACKING_PARAMETERS = {"fbclid", "gh_src", "lever-source", "source", "ref"}
PRIVATE_PARAMETERS = {"token", "access_token", "api_key", "key", "password", "secret", "signature"}
SLUG = r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}"
POST_ID = r"[0-9]{1,20}"
UUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"


@dataclass(frozen=True)
class Posting:
    provider: str
    board: str
    posting_id: str
    region: str = "us"

    @property
    def key(self):
        board = self.board.casefold()
        posting_id = self.posting_id.casefold()
        if self.provider == "greenhouse":
            return f"greenhouse:{board}:{posting_id}"
        return f"lever:{self.region}:{board}:{posting_id}"

    @property
    def lever_suffix(self):
        return ".eu.lever.co" if self.region == "eu" else ".lever.co"

    @property
    def url(self):
        if self.provider == "greenhouse":
            return f"https://{GREENHOUSE_WEB}/{self.board}/jobs/{self.posting_id}"
        return f"https://jobs{self.lever_suffix}/{self.board}/{self.posting_id}"

    @property
    def board_api(self):
        if self.provider == "greenhouse":
            return f"{GREENHOUSE_API}/{self.board}"
        return f"https://api{self.lever_suffix}/v0/postings/{self.board}"

    @property
    def api_url(self):
        job_path = "jobs/" if self.provider == "greenhouse" else ""
        return f"{self.board_api}/{job_path}{self.posting_id}"


def web_url(value):
    if not isinstance(value, str) or len(value) > 2048:
        return None
    value = value.strip()
    if any(ord(character) <= 32 or ord(character) == 127 for character in value):
        return None
    try:
        url = urlsplit(value)
        if url.scheme not in {"https", "http"} or not url.hostname or url.username or url.password:
            return None
        if not re.fullmatch(r"[a-z0-9.-]+", url.hostname) or url.port not in {None, 80, 443}:
            return None
    except ValueError:
        return None
    return url


def identify(value):
    url = web_url(value)
    if url is None:
        return None
    path = url.path.rstrip("/")
    if url.hostname in GREENHOUSE_HOSTS:
        match = re.fullmatch(rf"/(?:v1/boards/)?({SLUG})/jobs/({POST_ID})", path)
        if match:
            return Posting("greenhouse", *match.groups())
        if path == "/embed/job_app":
            query = dict(parse_qsl(url.query))
            board, posting_id = query.get("for", ""), query.get("token", "")
            if re.fullmatch(SLUG, board) and re.fullmatch(POST_ID, posting_id):
                return Posting("greenhouse", board, posting_id)
    region = LEVER_HOSTS.get(url.hostname)
    if region:
        match = re.fullmatch(rf"/(?:v0/postings/)?({SLUG})/({UUID})(?:/apply)?", path)
        if match:
            return Posting("lever", *match.groups(), region=region)
    return None


def canonical_url(value):
    url = web_url(value)
    if url is None:
        return None
    params = sorted(
        (key, item)
        for key, item in parse_qsl(url.query, keep_blank_values=True)
        if key.casefold() not in TRACKING_PARAMETERS | PRIVATE_PARAMETERS
        and not key.casefold().startswith(("utm_", "x-amz-", "x-goog-"))
    )
    return urlunsplit((url.scheme, url.hostname, url.path.rstrip("/") or "/", urlencode(params), ""))


def text(value, limit):
    if isinstance(value, str):
        return " ".join(value.split())[:limit] or None
    return None


class VisibleText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = set()

    def handle_starttag(self, tag, _attrs):
        if tag in {"script", "style"}:
            self.hidden.add(tag)

    def handle_endtag(self, tag):
        self.hidden.discard(tag)

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def excerpt(value):
    if not isinstance(value, str):
        return None
    parser = VisibleText()
    parser.feed(unescape(value[:30_000]))
    return text(" ".join(parser.parts), 600)


class RefuseRedirects(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def read_json(url):
    """Fetch only provider URLs created by this module. Keep raw data off stdout."""
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "InternshipAssistant/1.0"})
    try:
        opener = build_opener(RefuseRedirects)
        with opener.open(request, timeout=7) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                return None, "The provider response exceeded the supported size."
            try:
                return json.loads(raw), None
            except (ValueError, RecursionError):
                return None, "The provider did not return a valid job record."
    except HTTPError as error:
        code = error.code
        error.close()
        return None, code
    except (OSError, URLError, ValueError):
        return None, "The public provider endpoint could not be reached."


def published_deadline(value, now):
    if not isinstance(value, str):
        return None, False
    try:
        if len(value) == 10:
            deadline = date.fromisoformat(value)
            return value, deadline < (now - timedelta(hours=12)).date()
        deadline = datetime.fromisoformat(value)
        return value, deadline.tzinfo is not None and deadline <= now
    except ValueError:
        return None, False


def provider_values(posting, response, include_excerpt, now):
    if posting.provider == "greenhouse":
        location = response.get("location")
        deadline, expired = published_deadline(response.get("application_deadline"), now)
        values = {
            "role": text(response.get("title"), 140),
            "company": text(response.get("company_name"), 120),
            "location": text(location.get("name"), 180) if isinstance(location, dict) else None,
            "apply_url": posting.url,
            "published_at": text(response.get("first_published"), 40),
            "deadline": deadline,
            "excerpt": excerpt(response.get("content")) if include_excerpt else None,
        }
    else:
        categories = response.get("categories")
        locations = categories.get("allLocations") if isinstance(categories, dict) else None
        if isinstance(locations, list):
            locations = "; ".join(location for location in locations if isinstance(location, str))
        main_location = categories.get("location") if isinstance(categories, dict) else None
        apply_url = response.get("applyUrl")
        apply_posting = identify(apply_url)
        expired = False
        values = {
            "role": text(response.get("text"), 140),
            "company": text(response.get("companyName"), 120),
            "location": text(locations or main_location, 180),
            "workplace": text(response.get("workplaceType"), 25),
            "apply_url": canonical_url(apply_url) if apply_posting == posting else posting.url + "/apply",
            "excerpt": excerpt(response.get("descriptionPlain")) if include_excerpt else None,
        }
    return {key: value for key, value in values.items() if value}, expired


def board_exists(posting, fetch):
    if posting.provider == "greenhouse":
        board, error = fetch(posting.board_api)
        return error is None and isinstance(board, dict) and bool(text(board.get("name"), 120))
    board, error = fetch(posting.board_api + "?mode=json&limit=1")
    return error is None and isinstance(board, list)


def check(value, include_excerpt=False, fetch=read_json, now=None):
    posting = identify(value)
    result = {"status": "unverified"}
    if posting is None:
        url = canonical_url(value)
        if url:
            result["url"] = url
        result["evidence"] = "Check the specific listing on the employer's official site."
        return result

    result.update(provider=posting.provider, job_key=posting.key, url=posting.url, evidence_url=posting.api_url)
    record, error = fetch(posting.api_url)
    if error == 410 or (error == 404 and board_exists(posting, fetch)):
        return dict(result, status="closed", evidence="The public job endpoint no longer lists this posting.")
    if error:
        evidence = f"The provider returned HTTP {error}." if isinstance(error, int) else error
        return dict(result, evidence=evidence)
    if not isinstance(record, dict) or str(record.get("id", "")).casefold() != posting.posting_id.casefold():
        return dict(result, evidence="The provider did not confirm the requested posting ID.")

    values, expired = provider_values(posting, record, include_excerpt, now or datetime.now(timezone.utc))
    result.update(values)
    if expired:
        return dict(result, status="closed", evidence="The official application deadline has passed.")
    if posting.provider == "greenhouse" and "internal_job_id" in record and record["internal_job_id"] is None:
        return dict(result, evidence="This is a public prospect posting. Verify the specific opening in the browser.")
    if not values.get("role"):
        return dict(result, evidence="The public record did not identify a role.")
    return dict(result, status="open", evidence="The provider's public board lists this exact posting.")


RESULT_LIMITS = {
    "role": 140, "company": 120, "location": 180, "workplace": 25, "deadline": 50,
    "published_at": 40, "evidence": 260, "eligibility": 280, "fit": 240, "term": 60, "excerpt": 600,
}


def compact_record(raw):
    if not isinstance(raw, dict):
        return None
    given_url = raw.get("url") or raw.get("apply_url")
    posting = identify(given_url)
    url = posting.url if posting else canonical_url(given_url)
    if url is None:
        return None
    record = {key: value for key, cap in RESULT_LIMITS.items() if (value := text(raw.get(key), cap))}
    status = raw.get("status")
    record.update(url=url, status=status if status in ("open", "closed") else "unverified")
    for key in ("apply_url", "evidence_url"):
        value = canonical_url(raw.get(key))
        if value:
            record[key] = value
    key = posting.key if posting else text(raw.get("job_key"), 180)
    if key:
        record["job_key"] = key
    if posting:
        record["provider"] = posting.provider
    return record


def words(value):
    return set(re.findall(r"\w+", value.casefold()))


def select(raw_records, limit=5, role="", location="", term="", include_unverified=False):
    records = [record for item in raw_records if (record := compact_record(item))]
    allowed = {"open", "unverified"} if include_unverified else {"open"}
    candidates = [record for record in records if record["status"] in allowed]
    candidates.sort(key=lambda item: (item["status"] == "open", "job_key" in item, len(item)), reverse=True)
    by_key, by_url, unique = {}, {}, []
    for record in candidates:
        key, url = record.get("job_key"), record["url"]
        same_url = by_url.get(url)
        duplicate = by_key.get(key) if key else same_url
        if duplicate is None and same_url and not same_url.get("job_key"):
            duplicate = same_url
        if duplicate is not None:
            for field, value in record.items():
                duplicate.setdefault(field, value)
            by_url.setdefault(url, duplicate)
            if key:
                by_key[key] = duplicate
            continue
        unique.append(record)
        by_url.setdefault(url, record)
        if key:
            by_key[key] = record

    role_terms, location_terms, dates = words(role), words(location), words(term)

    def priority(record):
        return (
            record["status"] == "open",
            len(role_terms & words(record.get("role", ""))),
            len(location_terms & words(record.get("location", "") + " " + record.get("workplace", ""))),
            len(dates & words(record.get("term", "") + " " + record.get("role", ""))),
        )

    unique.sort(key=priority, reverse=True)
    return {
        "results": unique[:limit],
        "considered": len(records),
        "duplicates": len(candidates) - len(unique),
        "remaining": max(0, len(unique) - limit),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    verify = commands.add_parser("check", help="Check specific public posting URLs.")
    verify.add_argument("urls", nargs="+")
    verify.add_argument("--excerpt", action="store_true", help="Include a short source description.")
    shortlist = commands.add_parser("select", help="Deduplicate and rank records in a local JSON file.")
    shortlist.add_argument("--input", type=Path, required=True)
    shortlist.add_argument("--limit", type=int, default=5)
    shortlist.add_argument("--role", default="")
    shortlist.add_argument("--location", default="")
    shortlist.add_argument("--term", default="")
    shortlist.add_argument("--include-unverified", action="store_true")
    args = parser.parse_args()
    if args.command == "check":
        with ThreadPoolExecutor(max_workers=min(5, len(args.urls))) as pool:
            results = list(pool.map(lambda url: check(url, args.excerpt), args.urls))
        output = {"checked_at": datetime.now(timezone.utc).isoformat(), "results": results}
    else:
        if args.limit < 1:
            parser.error("--limit must be positive")
        try:
            with args.input.open("rb") as source:
                raw = source.read(10_000_001)
            if len(raw) > 10_000_000:
                parser.error("candidate file exceeds 10 MB")
            records = json.loads(raw)
        except (ValueError, OSError, RecursionError):
            parser.error("unable to read candidate JSON")
        if isinstance(records, dict):
            records = records.get("results")
        if not isinstance(records, list):
            parser.error("candidate JSON must be an array or a results object")
        output = select(records, args.limit, args.role, args.location, args.term, args.include_unverified)
    print(json.dumps(output, ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
