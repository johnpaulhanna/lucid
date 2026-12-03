#!/usr/bin/env python3
"""Keep reusable facts local and return only the evidence a form needs."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date
import fcntl
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import unicodedata
from urllib.parse import urlsplit


ALIASES = {
    "first_name": ("first name", "given name", "legal first name"),
    "last_name": ("last name", "family name", "surname", "legal last name"),
    "full_name": ("name", "full name", "your full name", "candidate name", "legal full name"),
    "preferred_name": ("preferred name", "preferred first name"),
    "email": ("email", "email address", "your email", "your email address", "confirm email", "confirm email address"),
    "phone": ("phone", "phone number", "mobile number", "mobile phone number", "your phone number"),
    "city": ("city", "current city"),
    "state": ("state", "current state", "province", "state province"),
    "country": ("country", "country of residence", "current country"),
    "postal_code": ("zip code", "postal code", "zip postal code"),
    "address": ("address", "street address", "address line 1"),
    "address_line_2": ("address line 2", "apartment suite unit"),
    "current_location": ("location city", "current location", "where are you currently located"),
    "linkedin_url": ("linkedin", "linkedin url", "linkedin profile", "linkedin profile url", "linkedin profile link"),
    "github_url": ("github", "github url", "github profile", "github profile url"),
    "portfolio_url": ("portfolio", "portfolio url", "portfolio link", "website", "personal website", "personal website url"),
    "school": ("school", "university", "college", "school name", "university name", "college university", "current university"),
    "degree": ("degree", "degree type", "degree level"),
    "major": ("major", "field of study", "academic major", "major field of study"),
    "graduation_month": ("graduation month", "expected graduation month"),
    "graduation_year": ("graduation year", "expected graduation year"),
    "graduation_date": ("graduation date", "expected graduation date", "anticipated graduation date", "graduation month and year"),
    "start_date": ("start date", "earliest start date", "available start date", "when can you start"),
    "resume": ("resume", "cv", "resume cv", "curriculum vitae", "attach your resume", "upload your resume", "upload resume"),
    "cover_letter": ("cover letter", "attach your cover letter", "upload cover letter", "upload your cover letter"),
    "us_work_authorized": (
        "are you legally authorized to work in the united states",
        "are you authorized to work in the united states",
        "are you legally authorized to work in the us",
        "are you authorized to work in the us",
    ),
    "us_sponsorship_required": (
        "will you now or in the future require sponsorship to work in the united states",
        "will you now or in the future require visa sponsorship to work in the united states",
    ),
}
KINDS = {
    "text", "textarea", "email", "tel", "url", "number", "date", "select",
    "radio", "multiselect", "checkbox", "consent", "file",
}
OPTION_KINDS = {"select", "radio", "multiselect"}
ANSWER_SOURCES = {"confirmed", "resume", "drafted"}
WORD_PATTERN = re.compile(r"[^\W_]+", re.UNICODE)
FACT_PATTERN = re.compile(r"[a-z][a-z0-9_]*\Z")
EMAIL_PATTERN = re.compile(r"[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Z0-9-]+(?:\.[A-Z0-9-]+)+", re.IGNORECASE)
PHONE_PATTERN = re.compile(r"(?<!\d)(?:\+?1[ .-]?)?(?:\(\d{3}\)|\d{3})[ .-]+\d{3}[ .-]\d{4}(?!\d)")
LINKEDIN_PATTERN = re.compile(r"(?:https?://)?(?:[A-Z0-9-]+\.)?linkedin\.com/in/[A-Z0-9_%/-]+", re.IGNORECASE)
GITHUB_PATTERN = re.compile(r"(?:https?://)?(?:www\.)?github\.com/[A-Z0-9-]+(?=\s|$|[.,;:)])", re.IGNORECASE)
STOP_WORDS = set("a an and as at be by for from in is it of on or that the this to was with would your you".split())
CONFIRMATION_TERMS = {
    "accommodation", "attest", "authorization", "certify", "citizenship", "consent", "criminal", "disability", "ethnicity",
    "gender", "nationality", "pronouns", "race", "salary", "sponsor", "sponsorship", "veteran", "visa",
}
WRITING_HINTS = (
    "why ", "tell us ", "describe ", "what interests ", "how have you ", "give an example ",
    "what motivates ", "what makes you ", "share an example ", "briefly explain ",
)


class ProfileError(ValueError):
    pass


@dataclass(frozen=True)
class Fact:
    value: object
    source: str
    source_detail: str

    def as_answer(self) -> dict:
        return {"value": self.value, "source": self.source, "source_detail": self.source_detail}


def normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    stripped = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(WORD_PATTERN.findall(stripped))


FIELD_KEYS = {normalize(label): key for key, labels in ALIASES.items() for label in labels}


def home() -> Path:
    if custom := os.environ.get("LUCID_HOME"):
        return Path(custom).expanduser().resolve()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Lucid"
    data_home = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return (data_home / "lucid").expanduser().resolve()


def read_json(path: Path) -> object:
    with path.open(encoding="utf-8") as source:
        return json.load(source)


def write_private(path: Path, contents: bytes) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    file_descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(file_descriptor, "wb") as destination:
            destination.write(contents)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def write_json(path: Path, data: object) -> None:
    contents = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    write_private(path, contents.encode("utf-8"))


def fact_value(value: object) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, (bool, int)):
        return True
    return isinstance(value, list) and bool(value) and all(isinstance(item, str) and item.strip() for item in value)


def read_facts(data: object, default_detail: str) -> dict[str, Fact]:
    raw = data.get("facts") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        raise ProfileError("Facts must be a JSON object under 'facts'.")
    facts = {}
    for key, entry in raw.items():
        if not FACT_PATTERN.fullmatch(key):
            raise ProfileError(f"Invalid fact key: {key}")
        if isinstance(entry, dict):
            value = entry.get("value")
            source = entry.get("source", "confirmed")
            detail = entry.get("source_detail", default_detail)
        else:
            value, source, detail = entry, "confirmed", default_detail
        if not fact_value(value) or not isinstance(source, str) or source not in ANSWER_SOURCES or not isinstance(detail, str):
            raise ProfileError(f"Invalid value or source for '{key}'.")
        facts[key] = Fact(value, source, detail or default_detail)
    return facts


def current_profile() -> dict:
    path = home() / "profile.json"
    if not path.exists():
        return {"facts": {}}
    data = read_json(path)
    facts = read_facts(data, "Confirmed local profile")
    if any(fact.source != "confirmed" for fact in facts.values()):
        raise ProfileError("The local profile must contain only confirmed facts.")
    if "resume_path" in data and not isinstance(data["resume_path"], str):
        raise ProfileError("The saved résumé path must be a string.")
    return data


def resume_payload(path: Path) -> tuple[str, bytes]:
    contents = path.read_bytes()
    if b"%PDF-" not in contents[:1024]:
        raise ProfileError("The selected résumé is not a PDF.")
    return hashlib.sha256(contents).hexdigest(), contents


def extract_resume(path: Path) -> tuple[str, list[str]]:
    digest, contents = resume_payload(path)
    cache = home() / "resume-cache" / f"{digest}.json"
    if cache.is_file():
        pages = read_json(cache)
        if isinstance(pages, list) and all(isinstance(page, str) for page in pages):
            return digest, pages

    try:
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError
    except ImportError as error:
        raise ProfileError("PDF extraction needs pypdf. Use the Codex bundled Python runtime.") from error
    try:
        document = PdfReader(io.BytesIO(contents))
        if document.is_encrypted and not document.decrypt(""):
            raise ProfileError("The résumé is password protected. Provide an unlocked copy or relevant text.")
        pages = [page.extract_text() or "" for page in document.pages]
    except PdfReadError as error:
        raise ProfileError("The résumé could not be read. Try another PDF or provide the relevant text.") from error

    write_json(cache, pages)
    return digest, pages


def resume_facts(pages: list[str]) -> dict[str, Fact]:
    if not pages:
        return {}
    header = "\n".join(pages[0].splitlines()[:12])[:1600]
    fields = {
        "email": EMAIL_PATTERN,
        "phone": PHONE_PATTERN,
        "linkedin_url": LINKEDIN_PATTERN,
        "github_url": GITHUB_PATTERN,
    }
    matches = {}
    for key, pattern in fields.items():
        found = list(dict.fromkeys(match.group().rstrip("/") for match in pattern.finditer(header)))
        if len(found) == 1:
            value = found[0]
            if key.endswith("_url") and not value.casefold().startswith(("https://", "http://")):
                value = f"https://{value}"
            matches[key] = Fact(value, "resume", "Résumé, page 1")
    return matches


def relevant_evidence(pages: list[str], query: str, limit: int) -> list[dict]:
    query_words = set(normalize(query).split()) - STOP_WORDS
    if not query_words:
        return []
    ranked = []
    for page_number, page in enumerate(pages, start=1):
        for line in page.splitlines():
            line = " ".join(line.split())
            for snippet in re.findall(r".{1,280}(?:\s|$)|.{1,280}", line):
                snippet = snippet.strip()
                score = len(set(normalize(snippet).split()) & query_words)
                if score:
                    ranked.append((score, page_number, snippet))
    ranked.sort(key=lambda match: (-match[0], match[1]))
    matches = []
    seen = set()
    for _, page_number, snippet in ranked:
        if snippet not in seen:
            matches.append({"page": page_number, "text": snippet, "source": "resume"})
            seen.add(snippet)
        if len(matches) == limit:
            break
    return matches


def field_inventory(data: object) -> list[dict]:
    raw = data.get("fields") if isinstance(data, dict) else data
    if not isinstance(raw, list):
        raise ProfileError("Form inventory must contain a 'fields' array.")
    fields = []
    seen = set()
    for entry in raw:
        if not isinstance(entry, dict):
            raise ProfileError("Each form field must be a JSON object.")
        field_id = entry.get("id", entry.get("field_id"))
        label, kind, required = entry.get("label"), entry.get("kind", entry.get("type")), entry.get("required")
        if (not isinstance(field_id, str) or not field_id.strip() or field_id in seen
            or not isinstance(label, str) or not label.strip() or not isinstance(kind, str)
            or kind not in KINDS or not isinstance(required, bool)):
            raise ProfileError("Every field needs a unique id, visible label, supported kind, and required flag.")
        raw_options = entry.get("options", [])
        if not isinstance(raw_options, list):
            raise ProfileError(f"Options for '{label}' must be a list.")
        options = [option.get("label") if isinstance(option, dict) else option for option in raw_options]
        if not all(isinstance(option, str) and option for option in options):
            raise ProfileError(f"Options for '{label}' need visible labels.")
        seen.add(field_id)
        fields.append({"id": field_id, "label": label, "kind": kind, "required": required, "options": options})
    return fields


def exact_option(value: object, options: list[str]) -> str | None:
    if isinstance(value, bool):
        value = "yes" if value else "no"
    if isinstance(value, int):
        value = str(value)
    if not isinstance(value, str):
        return None
    if value in options:
        return value
    matches = [option for option in options if option.casefold().strip() == value.casefold().strip()]
    if len(matches) == 1:
        return matches[0]
    return None


def split_url(value: str):
    try:
        return urlsplit(value)
    except ValueError:
        return None


def mapped_value(value: object, field: dict) -> object | None:
    kind, options = field["kind"], field["options"]
    if kind in {"select", "radio"}:
        return exact_option(value, options)
    if kind == "multiselect":
        if not isinstance(value, list):
            return None
        matched = [exact_option(item, options) for item in value]
        if all(item is not None for item in matched):
            return list(dict.fromkeys(matched))
        return None
    if kind == "checkbox":
        return value if isinstance(value, bool) else None
    if kind == "consent":
        return None
    if kind in {"text", "textarea", "number"} and isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str) or not value.strip():
        return None
    if kind == "email" and not EMAIL_PATTERN.fullmatch(value):
        return None
    if kind == "url":
        parsed = split_url(value)
        if not parsed or parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None or parsed.password is not None:
            return None
    if kind == "number":
        try:
            if not math.isfinite(float(value)):
                return None
        except ValueError:
            return None
    if kind == "date":
        try:
            if date.fromisoformat(value).isoformat() != value:
                return None
        except ValueError:
            return None
    return value


def fact_identity(value: object, key: str) -> str:
    if isinstance(value, str):
        if key == "email":
            return value.strip().casefold()
        if key == "phone":
            digits = re.sub(r"\D", "", value)
            return digits[1:] if len(digits) == 11 and digits.startswith("1") else digits
        if key in {"linkedin_url", "github_url"}:
            parsed = split_url(value if "://" in value else f"https://{value}")
            if parsed:
                host = (parsed.hostname or "").casefold().removeprefix("www.")
                return f"{host}{parsed.path.rstrip('/')}?{parsed.query}"
        return value.strip()
    if isinstance(value, list):
        value = sorted(value)
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def try_match(field: dict, candidates: list[Fact], key: str) -> tuple[Fact | None, str]:
    if field["kind"] == "consent":
        return None, "needs_confirmation"
    if not candidates:
        return None, "missing_fact"
    mapped = [(fact, mapped_value(fact.value, field)) for fact in candidates]
    identities = {fact_identity(value if value is not None else fact.value, key) for fact, value in mapped}
    if len(identities) > 1:
        return None, "conflicting_facts"
    for fact, value in mapped:
        if value is not None:
            return Fact(value, fact.source, fact.source_detail), "matched"
    return None, "unsupported_value"


def pick_resume(explicit: Path | None, profile: dict) -> Path | None:
    saved = profile.get("resume_path")
    if explicit is not None:
        return explicit.expanduser().resolve()
    return Path(saved).expanduser().resolve() if saved else None


def match_form(args: argparse.Namespace) -> dict:
    profile = current_profile()
    saved_facts = read_facts(profile, "Confirmed local profile")
    supplied_facts = read_facts(read_json(args.facts), "Current application") if args.facts else {}
    fields = field_inventory(read_json(args.form))
    resume = pick_resume(args.resume, profile)
    resume_status = "not_provided"
    extracted = {}
    if resume is not None:
        try:
            _, pages = extract_resume(resume)
            extracted = resume_facts(pages)
            resume_status = "ready" if any(page.strip() for page in pages) else "needs_text"
        except (ProfileError, OSError):
            resume_status = "unreadable"

    answers = {}
    needs_input = []
    needs_writing = []
    matched_count = 0
    optional_unanswered = 0
    for field in fields:
        field_id, label, kind = field["id"], field["label"], field["kind"]
        normalized = normalize(label).removesuffix(" required").removesuffix(" optional")
        key = FIELD_KEYS.get(normalized, "")
        sources = [supplied_facts, saved_facts, extracted] if key else []
        candidates = [source[key] for source in sources if key in source]
        if kind == "file":
            candidates = []
            if key == "resume" and resume_status in {"ready", "needs_text"}:
                candidates = [Fact(str(resume), "resume", "Selected résumé PDF")]
        matched, reason = try_match(field, candidates, key)
        if matched is not None:
            answers[field_id] = matched.as_answer()
            matched_count += 1
            continue

        is_required = field["required"]
        answers[field_id] = {"source": "unresolved" if is_required else "skipped", "value": None}
        if not is_required:
            optional_unanswered += 1
            continue
        sensitive_prompt = bool(set(normalized.split()) & CONFIRMATION_TERMS)
        if sensitive_prompt and not key:
            reason = "needs_confirmation"
        item = {"id": field_id, "label": label, "reason": reason}
        if key:
            item["key"] = key
        writing_prompt = kind in {"text", "textarea"} and normalized.startswith(WRITING_HINTS)
        if not sensitive_prompt and (key == "cover_letter" or writing_prompt):
            needs_writing.append({**item, "reason": "needs_draft"})
        else:
            needs_input.append(item)

    output = args.output.expanduser().resolve()
    write_json(output, {"answers": answers})
    return {
        "output": str(output), "matched_count": matched_count, "needs_input": needs_input,
        "needs_writing": needs_writing, "optional_unanswered_count": optional_unanswered, "resume_status": resume_status,
    }


def show_profile(_args: argparse.Namespace) -> dict:
    data = current_profile()
    return {
        "profile": str(home() / "profile.json"),
        "saved_keys": sorted(data["facts"]),
        "resume_saved": bool(data.get("resume_path")),
    }


def save_profile(args: argparse.Namespace) -> dict:
    if args.facts is None and args.resume is None:
        raise ProfileError("Provide confirmed facts with --facts or your selected PDF with --resume.")
    facts = read_facts(read_json(args.facts), "Confirmed by applicant") if args.facts else {}
    if any(fact.source != "confirmed" for fact in facts.values()):
        raise ProfileError("Only facts the applicant confirmed can be saved in the reusable profile.")
    state = home()
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(state / ".profile.lock", os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(descriptor, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = current_profile()
        if args.resume:
            digest, contents = resume_payload(args.resume.expanduser().resolve())
            resume = state / "resumes" / digest / args.resume.name
            write_private(resume, contents)
            data["resume_path"] = str(resume)
        data["facts"].update({key: fact.value for key, fact in facts.items()})
        write_json(state / "profile.json", data)
    return {"profile": str(state / "profile.json"), "updated_keys": sorted(facts), "resume_saved": bool(args.resume)}


def show_evidence(args: argparse.Namespace) -> dict:
    resume = pick_resume(args.resume, current_profile())
    if resume is None:
        raise ProfileError("Provide a résumé PDF with --resume or choose one to reuse first.")
    digest, pages = extract_resume(resume)
    if not any(page.strip() for page in pages):
        return {"resume_sha256": digest, "status": "needs_text", "matches": []}
    matches = relevant_evidence(pages, args.query, args.limit)
    return {"resume_sha256": digest, "status": "ready" if matches else "no_match", "matches": matches}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    show = subcommands.add_parser("show", help="Show the editable profile path and saved field names.")
    show.set_defaults(handler=show_profile)
    save = subcommands.add_parser("save", help="Save facts and a résumé only after the applicant opts in.")
    save.add_argument("--facts", type=Path)
    save.add_argument("--resume", type=Path)
    save.set_defaults(handler=save_profile)
    evidence = subcommands.add_parser("evidence", help="Return only résumé excerpts relevant to a question.")
    evidence.add_argument("--resume", type=Path)
    evidence.add_argument("--query", required=True)
    evidence.add_argument("--limit", type=int, choices=range(1, 11), default=4)
    evidence.set_defaults(handler=show_evidence)
    match = subcommands.add_parser("match", help="Map confirmed facts to form fields and report what remains.")
    match.add_argument("--form", type=Path, required=True)
    match.add_argument("--facts", type=Path)
    match.add_argument("--resume", type=Path)
    match.add_argument("--output", type=Path, required=True)
    match.set_defaults(handler=match_form)
    args = parser.parse_args()
    try:
        print(json.dumps(args.handler(args), ensure_ascii=False, separators=(",", ":")))
    except (OSError, ValueError) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False, separators=(",", ":")), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
