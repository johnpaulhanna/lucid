#!/usr/bin/env python3
"""Store review drafts and guard the transition to a single browser submit."""

import argparse
import fcntl
import hashlib
import html
import json
import math
import os
import re
import sys
import tempfile
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit


TEXT_KINDS = {"text", "textarea", "email", "tel", "url", "number", "date"}
CHOICE_KINDS = {"select", "radio", "multiselect"}
BOOLEAN_KINDS = {"checkbox", "consent"}
KINDS = TEXT_KINDS | CHOICE_KINDS | BOOLEAN_KINDS | {"file"}
MASKABLE_KINDS = {"text", "email", "tel", "url", "textarea"}
SOURCE_LABELS = {
    "confirmed": "Confirmed by you",
    "resume": "From your résumé",
    "drafted": "Drafted for this application",
    "skipped": "Left blank",
    "unresolved": "Needs confirmation",
}
RECEIPT = re.compile(
    r"thank(?:s| you) for (?:applying|your application|submitting your application)"
    r"|(?:your )?application (?:has been |was )?(?:successfully )?(?:submitted|received|sent)"
    r"|(?:successfully submitted|we(?:['’]ve| have)? (?:successfully )?received) your application",
    re.IGNORECASE,
)
REJECTION = re.compile(
    r"\b(?:not submitted|not received|could not|couldn['’]t|unable to|failed to|try again)\b",
    re.IGNORECASE,
)


class DraftError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise DraftError(message)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def state_root():
    override = os.environ.get("LUCID_HOME")
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Lucid"
    xdg_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return xdg_home.expanduser().resolve() / "lucid"


def read_json(path):
    try:
        with Path(path).open(encoding="utf-8") as stream:
            return json.load(stream)
    except (OSError, ValueError) as error:
        raise DraftError(f"Could not read valid JSON from {Path(path).name}.") from error


def atomic_json(path, value):
    descriptor, temp_name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    finally:
        Path(temp_name).unlink(missing_ok=True)


@contextmanager
def locked_store():
    root = state_root()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = root / "applications.json"
    lock_fd = os.open(root / ".applications.lock", os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(lock_fd, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        store = read_json(path) if path.exists() else {"latest": {}, "drafts": {}}
        yield root, path, store


def text(value, field, *, optional=False):
    if value is None and optional:
        return None
    require(isinstance(value, str) and value.strip(), f"{field} must be text.")
    require(
        not any(ord(char) < 32 and char not in "\n\r\t" for char in value),
        f"{field} contains an unsupported control character.",
    )
    return value.replace("\r\n", "\n").replace("\r", "\n")


def web_url(value, field):
    value = text(value, field)
    require(not any(char.isspace() for char in value), f"{field} contains whitespace.")
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        parsed.port  # Reject malformed ports before comparing origins later.
    except ValueError as error:
        raise DraftError(f"{field} is invalid.") from error
    fixture = (
        os.environ.get("LUCID_ALLOW_LOCAL") == "1"
        and os.environ.get("LUCID_HOME")
        and host in {"localhost", "127.0.0.1", "::1"}
    )
    require(host and parsed.username is None and parsed.password is None, f"{field} is invalid.")
    require(parsed.scheme == "https" or (fixture and parsed.scheme == "http"), f"{field} must use HTTPS.")
    return value


def normalize_job(job):
    require(isinstance(job, dict), "job must be an object.")
    normalized = {key: text(job.get(key), key) for key in ("job_key", "title", "company")}
    normalized.update({key: web_url(job.get(key), key) for key in ("listing_url", "apply_url")})
    return normalized


def normalize_fields(fields):
    require(isinstance(fields, list) and fields, "fields must be a nonempty list.")
    normalized, seen = [], set()
    for field in fields:
        require(isinstance(field, dict), "Each form field must be an object.")
        field_id = text(field.get("id"), "Field ID")
        require(field_id not in seen, f"Duplicate field ID {field_id}.")
        seen.add(field_id)
        label = text(field.get("label"), f"Label for {field_id}")
        kind = field.get("kind", field.get("type"))
        require(isinstance(kind, str) and kind in KINDS, f"Unsupported field kind for {field_id}.")
        required = field.get("required")
        require(isinstance(required, bool), f"required must be true or false for {field_id}.")
        options = field.get("options", [])
        require(isinstance(options, list), f"options must be a list for {field_id}.")
        labels = [text(option if not isinstance(option, dict) else option.get("label"), field_id) for option in options]
        if kind in CHOICE_KINDS:
            require(labels and len(set(labels)) == len(labels), f"Choice labels must be nonempty and unique for {field_id}.")
        else:
            require(not labels, f"Unexpected choice labels on {field_id}.")
        constraints = field.get("constraints", {})
        require(isinstance(constraints, dict), f"constraints must be an object for {field_id}.")
        if "notice" in constraints:
            text(constraints["notice"], f"Notice for {field_id}")
        normalized.append({"id": field_id, "label": label, "kind": kind, "required": required,
                           "options": labels, "constraints": constraints})
    return normalized


def attachment(path):
    path = Path(path).expanduser()
    require(path.is_absolute(), "Attachment paths must be absolute.")
    try:
        path = path.resolve(strict=True)
        require(path.is_file(), "The attachment must be a regular file.")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError as error:
        raise DraftError("Could not read the attachment. Select an available file.") from error
    return {"path": str(path), "name": path.name, "sha256": digest}


def normalize_value(field, value, *, observed=False):
    kind, field_id = field["kind"], field["id"]
    if value is None or value == "":
        if observed and kind in BOOLEAN_KINDS:
            return False
        if observed and kind == "multiselect":
            return []
        return None
    if kind in BOOLEAN_KINDS:
        require(isinstance(value, bool), f"{field_id} must be true or false.")
        return value
    if kind == "multiselect":
        require(isinstance(value, list) and all(isinstance(item, str) for item in value),
                f"{field_id} must contain listed choices.")
        require(len(set(value)) == len(value) and set(value).issubset(field["options"]),
                f"{field_id} contains a duplicate or unavailable option.")
        return [option for option in field["options"] if option in value]
    if kind in CHOICE_KINDS:
        require(isinstance(value, str) and value in field["options"], f"Choose a listed option for {field_id}.")
        return value
    if kind == "file" and isinstance(value, dict) and not observed:
        filename = text(value.get("filename"), "Generated PDF name")
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*\.pdf", filename), "Choose a simple PDF filename.")
        return {"filename": filename, "text": text(value.get("text"), "Generated attachment text")}
    value = text(value, f"Answer for {field_id}")
    if kind == "number":
        try:
            finite = math.isfinite(float(value))
        except ValueError:
            finite = False
        require(finite, f"{field_id} must be a number.")
    if kind == "date":
        try:
            valid_date = date.fromisoformat(value).isoformat() == value
        except ValueError:
            valid_date = False
        require(valid_date, f"{field_id} must use YYYY-MM-DD.")
    maximum = field["constraints"].get("maxlength")
    if kind in TEXT_KINDS and isinstance(maximum, int) and maximum >= 0:
        length = len(value.encode("utf-16-le")) // 2
        require(length <= maximum, f"Answer exceeds the allowed length for {field_id}.")
    return value


def missing(field, value):
    if not field["required"]:
        return False
    return value is None or value is False or value == []


def normalize_answers(fields, answers):
    require(isinstance(answers, dict), "answers must be an object keyed by field ID.")
    require(set(answers) <= {field["id"] for field in fields}, "An answer refers to an unknown field ID.")
    normalized = {}
    for field in fields:
        field_id = field["id"]
        answer = answers.get(field_id, {"value": None, "source": "unresolved" if field["required"] else "skipped"})
        require(isinstance(answer, dict), f"Answer for {field_id} must be an object.")
        value = normalize_value(field, answer.get("value"))
        source = answer.get("source")
        require(isinstance(source, str) and source in SOURCE_LABELS, f"Choose a supported source for {field_id}.")
        require(source in {"skipped", "unresolved"} if value is None else source not in {"skipped", "unresolved"},
                f"The value and source disagree for {field_id}.")
        if field["kind"] == "consent" and value is not None:
            require(source == "confirmed", f"Consent for {field_id} needs the user's stated choice.")
        require("attachment_text" not in answer,
                "Use a generated PDF value with filename and text to include an exact attachment transcript.")
        if isinstance(value, dict):
            require(source == "drafted", f"A generated attachment for {field_id} must be marked drafted.")
        normalized[field_id] = {"value": value, "source": source,
                                "source_detail": text(answer.get("source_detail"), "Source detail", optional=True)}
    return normalized


def render_pdf(path, title, subtitle, sections):
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import letter
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.pdfgen.canvas import Canvas
        from reportlab.platypus import CondPageBreak, Paragraph, SimpleDocTemplate, Spacer
    except ModuleNotFoundError as error:
        raise DraftError("ReportLab is required. Use the Codex bundled Python runtime.") from error

    normal_font, bold_font = "Helvetica", "Helvetica-Bold"
    for font_path in (Path("/System/Library/Fonts/Supplemental/Arial Unicode.ttf"),
                      Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")):
        if font_path.is_file():
            pdfmetrics.registerFont(TTFont("ApplicationBody", str(font_path)))
            normal_font = bold_font = "ApplicationBody"
            break
    ink, muted, accent = map(colors.HexColor, ("#182533", "#506171", "#1f5f59"))
    title_style = ParagraphStyle("Title", fontName=bold_font, fontSize=24, leading=29, textColor=ink, spaceAfter=10)
    subtitle_style = ParagraphStyle("Subtitle", fontName=normal_font, fontSize=9, leading=14, textColor=muted)
    label_style = ParagraphStyle("Label", fontName=bold_font, fontSize=11, leading=15, textColor=accent,
                                 spaceBefore=13, spaceAfter=3)
    body_style = ParagraphStyle("Body", fontName=normal_font, fontSize=10, leading=15, textColor=ink, spaceAfter=3)

    def markup(value):
        escaped = html.escape(value)
        escaped = re.sub(r" {2,}", lambda match: "&#160;" * (len(match[0]) - 1) + " ", escaped)
        return escaped.replace("\t", "&#160;" * 4).replace("\n", "<br/>")

    def footer(canvas, doc):
        canvas.setFont(normal_font, 8)
        canvas.setFillColor(muted)
        canvas.drawString(doc.leftMargin, 32, "Lucid")
        canvas.drawRightString(letter[0] - doc.rightMargin, 32, str(doc.page))

    story = [Paragraph(markup(title), title_style)]
    if subtitle:
        story += [Paragraph(markup(subtitle), subtitle_style), Spacer(1, 7)]
    for label, value, detail in sections:
        if label:
            heading = Paragraph(markup(label), label_style)
            label_height = heading.wrap(letter[0] - 116, letter[1])[1]
            story.extend([CondPageBreak(label_height + 50), heading])
        story.append(Paragraph(markup(value), body_style))
        if detail:
            story.append(Paragraph(markup(detail), subtitle_style))
    doc = SimpleDocTemplate(str(path), pagesize=letter, leftMargin=52, rightMargin=52, topMargin=49,
                            bottomMargin=51, title=title, author="Lucid")

    def canvas_factory(*args, **kwargs):
        kwargs["invariant"] = 1
        return Canvas(*args, **kwargs)

    doc.build(story, onFirstPage=footer, onLaterPages=footer, canvasmaker=canvas_factory)
    path.chmod(0o600)


def review_pdf(path, draft):
    job = draft["job"]
    status = "Incomplete - missing required answers" if draft["missing_required"] else "Ready for your review"
    subtitle = f"{job['company']} | Draft {draft['id']} | Revision {draft['revision']}\n{status}"
    sections = [("Employer application", job["apply_url"], None)]
    changed = set(draft["changed_fields"])
    for field in draft["fields"]:
        field_id = field["id"]
        answer = draft["answers"][field_id]
        value = answer["value"]
        label = ("Changed - " if field_id in changed else "") + field["label"]
        suffix = "Required" if field["required"] else "Optional"
        detail = f"{suffix} | {SOURCE_LABELS[answer['source']]}"
        if answer["source_detail"]:
            detail += f" | {answer['source_detail']}"
        notice = field["constraints"].get("notice")
        if notice:
            detail += f"\nConsent notice: {notice}"
        file = draft["attachments"].get(field_id)
        if file:
            display = f"Attachment: {file['name']}"
            if isinstance(value, dict):
                display += "\n\n" + value["text"]
        elif missing(field, value):
            display = "Required answer missing" if value is None else "Required selection incomplete"
        elif value is None or value == []:
            display = "Left blank"
        elif type(value) is bool:
            display = "Checked" if value else "Not checked"
        elif isinstance(value, list):
            display = "\n".join(value)
        else:
            display = value
        sections.append((label, display, detail))
    for removed in draft["removed_fields"]:
        sections.append(("Removed from this revision", removed, None))
    render_pdf(path, job["title"], subtitle, sections)


def get_draft(store, draft_id, *, latest=False):
    draft = store["drafts"].get(draft_id)
    require(draft is not None, "Draft ID was not found.")
    if latest:
        latest_id = store["latest"][draft["job"]["job_key"]]
        require(latest_id == draft_id, f"Draft {draft_id} was replaced. The latest draft is {latest_id}.")
    return draft


def summary(draft):
    return {key: draft[key] for key in ("id", "revision", "status", "pdf_path", "changed_fields",
                                       "removed_fields", "missing_required")} | {"draft_id": draft["id"]}


def make_draft(root, store, data, previous_id=None):
    require(isinstance(data, dict), "Draft input must be an object.")
    job = normalize_job(data.get("job"))
    fields = normalize_fields(data.get("fields"))
    answers = normalize_answers(fields, data.get("answers", {}))
    latest_id = store["latest"].get(job["job_key"])
    prior = None
    if latest_id:
        prior = get_draft(store, latest_id)
        require(prior["status"] in {"review", "canceled"},
                f"An application for this listing is {prior['status']}; inspect history before proceeding.")
        require(previous_id == latest_id, f"Revise the latest draft {latest_id} for this listing.")
    else:
        require(previous_id is None, "A revision must keep the same posting identity.")

    draft_id = "d-" + uuid.uuid4().hex[:12]
    folder = root / "drafts" / draft_id
    folder.parent.mkdir(exist_ok=True, mode=0o700)
    folder.mkdir(mode=0o700)
    attachments = {}
    for field in fields:
        field_id = field["id"]
        value = answers[field_id]["value"]
        if field["kind"] != "file" or value is None:
            continue
        if isinstance(value, dict):
            attachment_dir = folder / ("attachment-" + str(len(attachments) + 1))
            attachment_dir.mkdir(mode=0o700)
            generated = attachment_dir / value["filename"]
            render_pdf(generated, "Cover letter", f"{job['title']} | {job['company']}", [(None, value["text"], None)])
            attachments[field_id] = attachment(generated)
        else:
            attachments[field_id] = attachment(value)
            answers[field_id]["value"] = attachments[field_id]["path"]

    prior_fields = {field["id"]: field for field in prior["fields"]} if prior else {}
    changed = []
    if prior:
        for field in fields:
            field_id = field["id"]
            old_file = prior["attachments"].get(field_id, {})
            new_file = attachments.get(field_id, {})
            if (prior_fields.get(field_id) != field or prior["answers"].get(field_id) != answers[field_id]
                    or old_file.get("sha256") != new_file.get("sha256")):
                changed.append(field_id)
    pdf_path = folder / "application-review.pdf"
    draft = {"id": draft_id, "revision": prior["revision"] + 1 if prior else 1, "job": job, "fields": fields,
             "answers": answers, "attachments": attachments, "pdf_path": str(pdf_path), "status": "review",
             "created_at": now(), "changed_fields": changed,
             "removed_fields": [field["label"] for key, field in prior_fields.items() if key not in answers],
             "missing_required": [field["id"] for field in fields if missing(field, answers[field["id"]]["value"])]}
    review_pdf(pdf_path, draft)
    if prior:
        prior["status"] = "superseded"
    store["drafts"][draft_id] = draft
    store["latest"][job["job_key"]] = draft_id
    return summary(draft)


def revise(root, store, draft_id, patch):
    prior = get_draft(store, draft_id, latest=True)
    require(isinstance(patch, dict), "Revision patch must be an object.")
    require(patch and set(patch) <= {"job", "fields", "answers"}, "Patch job, fields, or answers.")
    require(isinstance(patch.get("job", {}), dict), "job patch must be an object.")
    require(isinstance(patch.get("answers", {}), dict), "answers patch must be an object.")
    fields = normalize_fields(patch.get("fields", prior["fields"]))
    field_ids = {field["id"] for field in fields}
    old_fields = {field["id"]: field for field in prior["fields"]}
    answers = {field["id"]: prior["answers"][field["id"]] for field in fields
               if old_fields.get(field["id"]) == field}
    require(set(patch.get("answers", {})) <= field_ids, "A replacement answer refers to an unknown field.")
    answers.update(patch.get("answers", {}))
    job = prior["job"] | patch.get("job", {})
    require(job["job_key"] == prior["job"]["job_key"], "A revision must keep the same posting identity.")
    return make_draft(root, store, {"job": job, "fields": fields, "answers": answers}, draft_id)


def check_live(draft, form):
    require(isinstance(form, dict), "Live form inventory must be an object.")
    require(web_url(form.get("apply_url"), "Live apply URL") == draft["job"]["apply_url"],
            "The live application destination changed. Generate a new review.")
    require(normalize_fields(form.get("fields")) == draft["fields"],
            "The live form changed. Generate a new review before submitting.")
    for file in draft["attachments"].values():
        actual = attachment(file["path"])
        require(actual == file, f"Attachment {file['name']} changed. Generate a new review.")


def intended_value(draft, field):
    key, kind = field["id"], field["kind"]
    if kind == "file" and key in draft["attachments"]:
        return draft["attachments"][key]["path"]
    return normalize_value(field, draft["answers"][key]["value"], observed=True)


def begin(store, draft_id, approval, form):
    draft = get_draft(store, draft_id, latest=True)
    require(draft["status"] == "review", "This draft is no longer awaiting approval. Check history.")
    require(approval.strip().casefold() == f"submit draft {draft_id}",
            "An explicit Submit draft command for this exact draft is required.")
    require(not draft["missing_required"], "Required answers are still missing.")
    check_live(draft, form)
    attempt_id = "a-" + uuid.uuid4().hex[:12]
    draft["attempt"] = {"id": attempt_id, "approved_at": now()}
    draft["status"] = "filling"
    return {"draft_id": draft_id, "attempt_id": attempt_id, "status": draft["status"],
            "values": {field["id"]: intended_value(draft, field) for field in draft["fields"]}}


def get_attempt(store, draft_id, attempt_id, states):
    draft = get_draft(store, draft_id, latest=True)
    require(draft.get("attempt", {}).get("id") == attempt_id, "The submission attempt ID did not match.")
    require(draft["status"] in states, f"The submission is {draft['status']}. Check history for the current state.")
    return draft


def before_click(store, draft_id, attempt_id, event):
    draft = get_attempt(store, draft_id, attempt_id, {"filling"})
    check_live(draft, event)
    observed = event.get("values")
    require(isinstance(observed, dict) and set(observed) == set(draft["answers"]),
            "Observe all live form values before submitting.")
    masked_writes = event.get("masked_writes", {})
    require(isinstance(masked_writes, dict) and masked_writes.keys() <= observed.keys(),
            "Masked writes must identify observed form fields.")
    mismatches = []
    for field in draft["fields"]:
        key = field["id"]
        expected = intended_value(draft, field)
        if field["kind"] == "file" and expected:
            expected = draft["attachments"][key]["name"]
        if key in masked_writes:
            matches = (field["kind"] in MASKABLE_KINDS and observed[key] == "<redacted>"
                       and expected is not None and masked_writes[key] == expected)
        else:
            matches = normalize_value(field, observed[key], observed=True) == expected
        if not matches:
            mismatches.append(key)
    require(not mismatches, "The live values differ from the draft for " + ", ".join(mismatches) + ".")
    draft["attempt"]["click_authorized_at"] = now()
    draft["status"] = "click_pending"
    return {"draft_id": draft_id, "attempt_id": attempt_id, "status": draft["status"]}


def verify_receipt(draft, evidence):
    require(isinstance(evidence, dict), "A confirmed submission requires an observed receipt.")
    url = web_url(evidence.get("url"), "Receipt URL")
    message = text(evidence.get("text"), "Observed receipt text")
    require(RECEIPT.search(message) and not REJECTION.search(message),
            "The visible message does not establish that the application was received.")
    approved = urlsplit(draft["job"]["apply_url"])
    actual = urlsplit(url)
    if (actual.scheme, actual.hostname, actual.port) != (approved.scheme, approved.hostname, approved.port):
        ats_roots = ("greenhouse.io", "lever.co")
        shared_ats = any(
            all(host == root or host.endswith("." + root) for host in (actual.hostname, approved.hostname))
            for root in ats_roots
        )
        require(shared_ats, "The receipt is outside the reviewed application site.")
    return {"url": url, "text": message, "reference": text(evidence.get("reference"), "Receipt reference", optional=True)}


def record(store, draft_id, attempt_id, outcome, evidence):
    draft = get_attempt(store, draft_id, attempt_id, {"click_pending", "unconfirmed"})
    if outcome == "confirmed":
        draft["attempt"]["receipt"] = verify_receipt(draft, evidence)
    draft["status"] = outcome
    draft["attempt"]["checked_at"] = now()
    return history_entry(draft)


def cancel(store, draft_id, attempt_id, reason):
    draft = get_attempt(store, draft_id, attempt_id, {"filling"})
    draft["attempt"]["cancel_reason"] = text(reason, "Cancellation reason")
    draft["status"] = "canceled"
    return summary(draft)


def history_entry(draft):
    job = draft["job"]
    status = draft["status"]
    attempt = draft.get("attempt", {})
    return {"draft_id": draft["id"], "job_key": job["job_key"], "role": job["title"], "company": job["company"],
            "status": "unconfirmed" if status == "click_pending" else status,
            "attempt_id": attempt.get("id"), "at": attempt.get("checked_at", attempt.get("approved_at", draft["created_at"])),
            "receipt": attempt.get("receipt")}


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    cmd = commands.add_parser("prepare")
    cmd.add_argument("--input", required=True)
    cmd.add_argument("--revise")
    cmd = commands.add_parser("revise")
    cmd.add_argument("draft_id")
    cmd.add_argument("--patch", required=True)
    commands.add_parser("show").add_argument("draft_id")
    cmd = commands.add_parser("begin")
    cmd.add_argument("draft_id")
    cmd.add_argument("--approval", required=True)
    cmd.add_argument("--form", required=True)
    cmd = commands.add_parser("before-click")
    cmd.add_argument("draft_id")
    cmd.add_argument("--attempt", required=True)
    cmd.add_argument("--observed", required=True)
    cmd = commands.add_parser("record")
    cmd.add_argument("draft_id")
    cmd.add_argument("--attempt", required=True)
    cmd.add_argument("--outcome", choices=("confirmed", "unconfirmed"), required=True)
    cmd.add_argument("--evidence")
    cmd = commands.add_parser("cancel")
    cmd.add_argument("draft_id")
    cmd.add_argument("--attempt", required=True)
    cmd.add_argument("--reason", required=True)
    cmd = commands.add_parser("history")
    cmd.add_argument("--job-key")
    cmd.add_argument("--limit", type=int, default=10)
    return cli


def execute(args):
    with locked_store() as (root, path, store):
        match args.command:
            case "prepare":
                result = make_draft(root, store, read_json(args.input), args.revise)
            case "revise":
                result = revise(root, store, args.draft_id, read_json(args.patch))
            case "show":
                return summary(get_draft(store, args.draft_id))
            case "begin":
                result = begin(store, args.draft_id, args.approval, read_json(args.form))
            case "before-click":
                result = before_click(store, args.draft_id, args.attempt, read_json(args.observed))
            case "record":
                evidence = read_json(args.evidence) if args.evidence else None
                result = record(store, args.draft_id, args.attempt, args.outcome, evidence)
            case "cancel":
                result = cancel(store, args.draft_id, args.attempt, args.reason)
            case "history":
                require(args.limit > 0, "History limit must be positive.")
                ids = store["latest"].values() if not args.job_key else [store["latest"].get(args.job_key)]
                entries = [history_entry(store["drafts"][draft_id]) for draft_id in ids if draft_id]
                return {"history": sorted(entries, key=lambda entry: entry["at"], reverse=True)[:args.limit]}
        atomic_json(path, store)
        return result


def main():
    try:
        result = execute(parser().parse_args())
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
    except (DraftError, OSError, ValueError) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
