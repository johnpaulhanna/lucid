from datetime import datetime, timezone
import unittest

from scripts import postings


GREENHOUSE = "https://boards.greenhouse.io/example/jobs/12345"
LEVER_ID = "d9428888-122b-11e1-b85c-61cd3cbb3210"
LEVER = f"https://jobs.eu.lever.co/example/{LEVER_ID}"


class CheckPostingsTests(unittest.TestCase):
    def test_copies_of_greenhouse_link_share_identity_and_never_send_query_data(self):
        source_url = GREENHOUSE + "?utm_source=example&access_token=private"
        calls = []

        def fetch(url):
            calls.append(url)
            return {
                "id": 12345,
                "title": "Backend Engineering Intern",
                "company_name": "Example",
                "internal_job_id": 99,
                "content": "&lt;p&gt;" + "word " * 20_000 + "&lt;/p&gt;",
            }, None

        result = postings.check(source_url, fetch=fetch)
        self.assertEqual(calls, ["https://boards-api.greenhouse.io/v1/boards/example/jobs/12345"])
        self.assertEqual(result["status"], "open")
        self.assertEqual(result["job_key"], "greenhouse:example:12345")
        self.assertNotIn("excerpt", result)
        self.assertNotIn("private", str(result))
        self.assertLessEqual(len(postings.check(source_url, include_excerpt=True, fetch=fetch)["excerpt"]), 600)

    def test_lever_apply_links_use_the_correct_region_and_omit_unpublished_dates(self):
        dated = 1_730_000_000_000

        def fetch(url):
            self.assertEqual(url, f"https://api.eu.lever.co/v0/postings/example/{LEVER_ID}")
            return {
                "id": LEVER_ID,
                "text": "Data Intern",
                "categories": {"allLocations": ["Paris", "Berlin"]},
                "applyUrl": LEVER + "/apply",
                "createdAt": dated,
            }, None

        result = postings.check(LEVER + "/apply", fetch=fetch)
        self.assertEqual(result["status"], "open")
        self.assertEqual(result["location"], "Paris; Berlin")
        self.assertEqual(result["job_key"], f"lever:eu:example:{LEVER_ID}")
        self.assertNotIn("published_at", result)

    def test_404_requires_an_existing_board(self):
        def expired_job(url):
            return ({"name": "Example"}, None) if url.endswith("/example") else (None, 404)

        self.assertEqual(postings.check(GREENHOUSE, fetch=expired_job)["status"], "closed")
        self.assertEqual(postings.check(GREENHOUSE, fetch=lambda _url: (None, 404))["status"], "unverified")
        self.assertEqual(postings.check(GREENHOUSE, fetch=lambda _url: (None, 403))["status"], "unverified")

    def test_explicit_past_deadline_and_wrong_id_are_distinguished(self):
        now = datetime(2026, 12, 3, 15, tzinfo=timezone.utc)
        response = {"id": 12345, "title": "Data Intern", "application_deadline": "2026-12-03T14:00:00Z"}
        self.assertEqual(postings.check(GREENHOUSE, fetch=lambda _url: (response, None), now=now)["status"], "closed")
        response["id"] = 12346
        self.assertEqual(postings.check(GREENHOUSE, fetch=lambda _url: (response, None), now=now)["status"], "unverified")

    def test_unknown_and_impersonating_hosts_are_never_fetched(self):
        def refuse(_url):
            raise AssertionError("Must not fetch an unsupported URL")

        for url in (
            "https://jobs.lever.co.bad.example/example/" + LEVER_ID,
            "https://user@jobs.lever.co/example/" + LEVER_ID,
            "http://localhost/secret",
        ):
            self.assertEqual(postings.check(url, fetch=refuse)["status"], "unverified")


class SelectPostingTests(unittest.TestCase):
    def test_deduplication_keeps_distinct_roles_and_omits_unverified_by_default(self):
        rows = [
            {"url": GREENHOUSE, "role": "Data Intern", "status": "open", "private": "omit this"},
            {"url": "https://job-boards.greenhouse.io/example/jobs/12345?utm_source=other", "role": "Data Intern", "status": "open"},
            {"url": GREENHOUSE[:-1] + "6", "role": "Data Intern", "status": "open"},
            {"url": "https://employer.example/unknown", "status": "unverified"},
            {"url": "https://employer.example/gone", "status": "closed"},
        ]
        result = postings.select(rows)
        self.assertEqual(result["duplicates"], 1)
        self.assertEqual({row["job_key"] for row in result["results"]}, {"greenhouse:example:12345", "greenhouse:example:12346"})
        self.assertNotIn("omit this", str(result))
        self.assertEqual(len(postings.select(rows, include_unverified=True)["results"]), 3)

    def test_preserves_generic_links_whose_query_values_identify_distinct_requisitions(self):
        rows = [
            {"url": "https://employer.example/jobs?id=1", "role": "Intern", "status": "open"},
            {"url": "https://employer.example/jobs?id=2", "role": "Intern", "status": "open"},
            {"url": "https://employer.example/jobs?utm_campaign=tracking&id=2", "role": "Intern", "status": "open"},
        ]
        self.assertEqual(len(postings.select(rows)["results"]), 2)
