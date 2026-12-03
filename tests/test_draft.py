import contextlib
import importlib.util
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from pypdf import PdfReader


LOCATION = Path(__file__).resolve().parents[1] / "scripts" / "draft.py"
SPEC = importlib.util.spec_from_file_location("internship_draft", LOCATION)
draft = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(draft)


class DraftTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, {"LUCID_HOME": str(self.root / "private")})
        env.start()
        self.addCleanup(env.stop)
        self.resume = self.root / "approved-resume.txt"
        self.resume.write_text("approved attachment", encoding="utf-8")
        self.url = "https://jobs.lever.co/example/mock/apply"
        self.data = {
            "job": {"job_key": "lever:example:mock", "company": "Example", "title": "Engineering Intern",
                    "listing_url": "https://jobs.lever.co/example/mock", "apply_url": self.url},
            "fields": [
                {"id": "name", "label": "Your name", "kind": "text", "required": True},
                {"id": "ack", "label": "Privacy consent", "kind": "consent", "required": False,
                 "constraints": {"notice": "Visible consent wording"}},
                {"id": "interest", "label": "Your interest", "kind": "textarea", "required": True},
                {"id": "resume", "label": "Résumé file", "kind": "file", "required": True},
                {"id": "letter", "label": "Cover letter", "kind": "file", "required": True},
                {"id": "term", "label": "Term", "kind": "select", "required": False,
                 "options": ["Summer", "Fall"]},
            ],
            "answers": {
                "name": {"value": "Candidate Example", "source": "resume"},
                "ack": {"value": False, "source": "confirmed"},
                "interest": {"value": "First line.\nSecond line.", "source": "drafted"},
                "resume": {"value": str(self.resume), "source": "resume"},
                "letter": {"value": {"filename": "cover-letter.pdf", "text": "Full text.\nYours, Candidate"},
                           "source": "drafted"},
            },
        }

    def call(self, *args):
        return draft.execute(draft.parser().parse_args(args))

    def put(self, name, value):
        target = self.root / name
        target.write_text(json.dumps(value), encoding="utf-8")
        return str(target)

    def prepare(self):
        return self.call("prepare", "--input", self.put("draft.json", self.data))

    def form(self):
        return {"apply_url": self.url, "fields": self.data["fields"]}

    def begin(self, draft_id, *, form=None):
        return self.call("begin", draft_id, "--approval", f"Submit draft {draft_id}", "--form",
                         self.put("live.json", form or self.form()))

    def observed(self, approved):
        values = dict(approved["values"])
        for key in ("resume", "letter"):
            values[key] = Path(values[key]).name
        return self.form() | {"values": values}

    def before_click(self, approved, observed=None):
        return self.call("before-click", approved["draft_id"], "--attempt", approved["attempt_id"],
                         "--observed", self.put("observed.json", observed or self.observed(approved)))

    def test_pdf_and_single_field_revision(self):
        first = self.prepare()
        pdf = PdfReader(first["pdf_path"])
        preview = "\n".join(page.extract_text() for page in pdf.pages)
        for exact in ("Candidate Example", "From your résumé", "Not checked", "Visible consent wording",
                      "Full text.", "Left blank", "First line.", "Second line."):
            self.assertIn(exact, preview)
        change = {"answers": {"interest": {"value": "Revised example.", "source": "drafted"}}}
        new = self.call("revise", first["draft_id"], "--patch", self.put("patch.json", change))
        self.assertEqual(new["changed_fields"], ["interest"])
        with self.assertRaisesRegex(draft.DraftError, "was replaced"):
            self.begin(first["draft_id"])
        approved = self.begin(new["draft_id"])
        letter = PdfReader(approved["values"]["letter"])
        self.assertIn("Full text.", letter.pages[0].extract_text())
        self.assertEqual(approved["values"]["interest"], "Revised example.")

    def test_drift_invalidates_approval_and_checks_fingerprint(self):
        candidate = self.prepare()
        changed_form = self.form() | {"apply_url": self.url + "?branch=new"}
        with self.assertRaisesRegex(draft.DraftError, "destination changed"):
            self.begin(candidate["draft_id"], form=changed_form)
        approved = self.begin(candidate["draft_id"])
        late = self.observed(approved)
        late["fields"] = late["fields"] + [{"id": "new", "kind": "text", "label": "New question", "required": True}]
        with self.assertRaisesRegex(draft.DraftError, "live form changed"):
            self.before_click(approved, late)
        self.resume.write_text("different attachment", encoding="utf-8")
        with self.assertRaisesRegex(draft.DraftError, "Attachment.*changed"):
            self.before_click(approved)
        self.call("cancel", candidate["draft_id"], "--attempt", approved["attempt_id"], "--reason", "New required field")
        with self.assertRaisesRegex(draft.DraftError, "no longer awaiting approval"):
            self.begin(candidate["draft_id"])

    def test_click_once_and_record_observed_receipt(self):
        candidate = self.prepare()
        approved = self.begin(candidate["draft_id"])
        unexpected = self.observed(approved)
        unexpected["values"]["ack"] = True
        with self.assertRaisesRegex(draft.DraftError, "values differ.*ack"):
            self.before_click(approved, unexpected)
        self.assertEqual(self.before_click(approved)["status"], "click_pending")
        with self.assertRaisesRegex(draft.DraftError, "click_pending"):
            self.before_click(approved)
        self.assertEqual(self.call("history")["history"][0]["status"], "unconfirmed")
        with self.assertRaisesRegex(draft.DraftError, "click_pending"):
            self.prepare()
        record = ["record", candidate["draft_id"], "--attempt", approved["attempt_id"]]
        self.call(*record, "--outcome", "unconfirmed")
        wrong = {"url": self.url, "text": "Submission error. Please try again."}
        with self.assertRaisesRegex(draft.DraftError, "does not establish"):
            self.call(*record, "--outcome", "confirmed", "--evidence", self.put("wrong.json", wrong))
        observation = {"url": self.url + "/thank-you", "text": "Thank you for applying!", "reference": "Test receipt 42"}
        done = self.call(*record, "--outcome", "confirmed", "--evidence", self.put("receipt.json", observation))
        self.assertEqual(done["status"], "confirmed")
        self.assertEqual(done["receipt"]["reference"], "Test receipt 42")
        with self.assertRaisesRegex(draft.DraftError, "confirmed"):
            self.prepare()

    def test_parallel_begin_has_one_winner(self):
        candidate = self.prepare()["draft_id"]
        live = self.put("live.json", self.form())

        def try_begin():
            with contextlib.suppress(draft.DraftError):
                return self.call("begin", candidate, "--approval", f"Submit draft {candidate}", "--form", live)
            return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: try_begin(), range(2)))
        self.assertEqual(sum(outcome is not None for outcome in outcomes), 1)

    def test_unresolved_answer_blocks_begin(self):
        del self.data["answers"]["name"]
        candidate = self.prepare()
        self.assertEqual(candidate["missing_required"], ["name"])
        with self.assertRaisesRegex(draft.DraftError, "Required answers"):
            self.begin(candidate["draft_id"])

    def test_masked_email_requires_the_exact_approved_write(self):
        self.data["fields"].append({"id": "email", "label": "Email", "kind": "email", "required": True})
        self.data["answers"]["email"] = {"value": "candidate@example.com", "source": "confirmed"}
        candidate = self.prepare()
        approved = self.begin(candidate["draft_id"])
        observed = self.observed(approved)
        observed["values"]["email"] = "<redacted>"
        with self.assertRaisesRegex(draft.DraftError, "email"):
            self.before_click(approved, observed)
        observed["masked_writes"] = {"email": "other@example.com"}
        with self.assertRaisesRegex(draft.DraftError, "email"):
            self.before_click(approved, observed)
        observed["masked_writes"]["email"] = "candidate@example.com"
        self.assertEqual(self.before_click(approved, observed)["status"], "click_pending")

    def test_long_answer_starts_on_first_page(self):
        answer = "\n\n".join(f"Paragraph {index}: " + "Full application response text. " * 12 for index in range(20))
        self.data["answers"]["interest"]["value"] = answer
        pdf = PdfReader(self.prepare()["pdf_path"])
        self.assertGreater(len(pdf.pages), 1)
        self.assertIn("Paragraph 0:", pdf.pages[0].extract_text())
        self.assertIn("Paragraph 19:", "\n".join(page.extract_text() for page in pdf.pages))


if __name__ == "__main__":
    unittest.main()
