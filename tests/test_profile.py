from pathlib import Path
import json
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "profile.py"


class ProfileTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "state"
        self.env = {**os.environ, "LUCID_HOME": str(self.home)}

    def write(self, name, data):
        path = self.root / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def command(self, *arguments, succeeds=True):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), *map(str, arguments)],
            env=self.env, capture_output=True, text=True, check=False,
        )
        if not succeeds:
            self.assertNotEqual(result.returncode, 0)
            return result
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_matches_confirmed_facts_and_returns_only_exceptions(self):
        facts = self.write("facts.json", {"facts": {"full_name": "Taylor Example", "graduation_year": 2028}})
        self.command("save", "--facts", facts)
        form = self.write("form.json", {"fields": [
            {"id": "name", "label": "Full name (required)", "kind": "text", "required": True},
            {"id": "year", "label": "Graduation year", "kind": "select", "required": True,
             "options": [{"value": "1", "label": "2028"}, {"value": "2", "label": "2029"}]},
            {"id": "interest", "label": "Why are you interested in this role?", "kind": "textarea", "required": True},
            {"id": "letter", "label": "Cover letter", "kind": "file", "required": True},
            {"id": "consent", "label": "I certify this information", "kind": "consent", "required": True},
            {"id": "voluntary", "label": "Voluntary demographic question", "kind": "select", "required": False,
             "options": ["Decline", "Other"]},
        ]})
        output = self.root / "matched.json"
        summary = self.command("match", "--form", form, "--output", output)
        self.assertEqual(summary["matched_count"], 2)
        self.assertEqual(summary["optional_unanswered_count"], 1)
        self.assertEqual([item["id"] for item in summary["needs_writing"]], ["interest", "letter"])
        self.assertEqual(summary["needs_input"][0]["reason"], "needs_confirmation")
        self.assertNotIn("Taylor Example", json.dumps(summary))
        manifest = json.loads(output.read_text())["answers"]
        self.assertEqual(manifest["year"]["value"], "2028")
        self.assertEqual(manifest["name"]["source"], "confirmed")
        self.assertEqual(manifest["voluntary"], {"source": "skipped", "value": None})
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)

    def test_conflicts_and_disallowed_options_need_user_input(self):
        saved = self.write("saved.json", {"facts": {"email": "first@example.test", "graduation_year": 2027}})
        incoming = self.write("incoming.json", {"facts": {"email": "second@example.test"}})
        self.command("save", "--facts", saved)
        form = self.write("form.json", {"fields": [
            {"id": "email", "label": "Email address", "kind": "email", "required": True},
            {"id": "graduation", "label": "Graduation year", "kind": "radio", "required": True, "options": ["2028"]},
        ]})
        summary = self.command("match", "--form", form, "--facts", incoming, "--output", self.root / "matched.json")
        self.assertEqual([item["reason"] for item in summary["needs_input"]], ["conflicting_facts", "unsupported_value"])
        self.assertNotIn("first@example.test", json.dumps(summary))
        self.assertNotIn("second@example.test", json.dumps(summary))

    def test_declines_to_save_unconfirmed_fact(self):
        facts = self.write("facts.json", {"facts": {"full_name": {"value": "Taylor Example", "source": "resume"}}})
        result = self.command("save", "--facts", facts, succeeds=False)
        self.assertIn("confirmed", result.stderr)
        self.assertFalse((self.home / "profile.json").exists())

    def test_extracts_relevant_evidence_once_and_reuses_opted_in_pdf(self):
        try:
            from reportlab.pdfgen import canvas
            import pypdf  # noqa: F401
        except ImportError:
            self.skipTest("PDF test requires bundled PDF libraries")
        resume = self.root / "Selected Resume.pdf"
        contents = canvas.Canvas(str(resume))
        contents.drawString(60, 750, "person@example.test")
        contents.drawString(60, 720, "Built a Python parser for astronomy data.")
        contents.showPage()
        contents.drawString(60, 750, "Unrelated coursework in public policy.")
        contents.save()

        result = self.command("evidence", "--resume", resume, "--query", "Python parser", "--limit", 1)
        self.assertEqual(result["matches"], [{
            "page": 1, "source": "resume", "text": "Built a Python parser for astronomy data.",
        }])
        self.assertNotIn("person@example.test", json.dumps(result))
        cache = self.home / "resume-cache" / (result["resume_sha256"] + ".json")
        last_write = cache.stat().st_mtime_ns
        self.command("save", "--resume", resume)
        resume.unlink()

        form = self.write("form.json", {"fields": [
            {"id": "cv", "label": "Résumé/CV", "kind": "file", "required": True},
            {"id": "email", "label": "Email", "kind": "email", "required": True},
        ]})
        output = self.root / "matched.json"
        summary = self.command("match", "--form", form, "--output", output)
        self.assertEqual(summary["matched_count"], 2)
        answers = json.loads(output.read_text())["answers"]
        self.assertEqual(answers["email"]["value"], "person@example.test")
        self.assertEqual(answers["email"]["source"], "resume")
        self.assertTrue(Path(answers["cv"]["value"]).is_file())
        self.assertEqual(cache.stat().st_mtime_ns, last_write)
        self.assertEqual(self.command("evidence", "--query", "impossible keyword")["status"], "no_match")


if __name__ == "__main__":
    unittest.main()
