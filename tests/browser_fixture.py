"""Serve two local, synthetic employer application forms for browser verification."""

import argparse
import hashlib
import html
import json
import threading
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


FORM = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Test internship</title></head>
<body><main>
<p>Local test form. Use synthetic data only.</p>
<h1>{title}</h1><p>Example Company · Applications open</p>
<form method="post" action="{action}" enctype="multipart/form-data">
  <p><label>First name <input name="first_name" required></label></p>
  <p><label>Email <input name="email" type="email" required></label></p>
  <p><label>Graduation year <select name="graduation_year" required>
    <option disabled selected value="">Select a year</option>
    <option value="2027">2027</option><option value="2028">2028</option>
  </select></label></p>
  <p><label>Why this role? <textarea name="why" required maxlength="600"></textarea></label></p>
  <p><label>Résumé <input name="resume" type="file" accept=".pdf" required></label></p>
  <p><label>Portfolio <input name="portfolio" type="url"></label></p>
  {conditional}
  <p><label><input name="attest" type="checkbox" value="yes" required> I confirm these details are accurate.</label></p>
  <button type="submit">Submit application</button>
</form></main>
<script>
const upload = document.querySelector('input[name="resume"]');
const extra = document.getElementById('conditional');
if (extra) upload.addEventListener('change', () => {{
  extra.hidden = upload.files.length === 0;
  extra.querySelector('input').required = !extra.hidden;
}});
</script></body></html>"""


class FixtureServer(ThreadingHTTPServer):
    def __init__(self, address):
        super().__init__(address, Handler)
        self.submissions = []
        self.lock = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    def respond(self, body, content_type, status=200):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path in {"/greenhouse", "/lever"}:
            conditional = ""
            if path == "/lever":
                conditional = (
                    '<p id="conditional" hidden><label>Availability start date '
                    '<input name="start_date" type="date"></label></p>'
                )
            body = FORM.format(
                title="Software Engineering Intern" if path == "/greenhouse" else "Data Intern",
                action=f"/submit{path}",
                conditional=conditional,
            )
            self.respond(body, "text/html")
        elif path == "/submissions":
            with self.server.lock:
                payload = json.dumps(self.server.submissions)
            self.respond(payload, "application/json")
        else:
            self.respond("Unknown fixture", "text/plain", status=404)

    def do_POST(self):
        path = urlsplit(self.path).path
        if path not in {"/submit/greenhouse", "/submit/lever"}:
            self.respond("Unknown fixture", "text/plain", status=404)
            return
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 4_000_000:
            self.respond("Invalid fixture upload size", "text/plain", status=400)
            return
        raw = self.rfile.read(size)
        content_type = self.headers.get("Content-Type", "")
        message = BytesParser(policy=policy.default).parsebytes(
            f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode() + raw
        )
        fields = {}
        files = {}
        for part in message.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if part.get_filename():
                contents = part.get_payload(decode=True)
                files[name] = {"name": part.get_filename(), "sha256": hashlib.sha256(contents).hexdigest()}
            else:
                fields[name] = part.get_payload(decode=True).decode("utf-8")
        with self.server.lock:
            receipt = f"TEST-{len(self.server.submissions) + 1:03}"
            self.server.submissions.append({"path": path, "fields": fields, "files": files, "receipt": receipt})
        self.respond(
            "<!doctype html><html lang=\"en\"><title>Application received</title>"
            f"<main><h1>Application received</h1><p>Confirmation {html.escape(receipt)}</p></main></html>",
            "text/html",
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ready-file", type=Path, required=True)
    args = parser.parse_args()
    with FixtureServer(("127.0.0.1", 0)) as server:
        args.ready_file.write_text(f"http://127.0.0.1:{server.server_port}\n", encoding="utf-8")
        server.serve_forever()


if __name__ == "__main__":
    main()
