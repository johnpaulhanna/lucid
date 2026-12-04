# Lucid

Lucid is a Codex skill for finding internships and preparing applications you can review before sending. It verifies the opening, shows progress in chat and the browser, and gives you a PDF with the exact answers and attachments it proposes.

## Install

```sh
git clone https://github.com/johnpaulhanna/lucid.git
mkdir -p "$HOME/.agents/skills"
ln -s "$(cd lucid && pwd)" "$HOME/.agents/skills/lucid"
```

Open a new Codex chat and type `$lucid`. For visible form inspection, uploads, and submission, use the Codex desktop app with its in-app browser. Lucid uses the bundled workspace Python for PDFs when available. If you need a local Python environment, run these commands from the clone.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

## Use Lucid

| Enter in chat | Result |
| --- | --- |
| `$lucid help` | Show the available commands and how to use them. |
| `$lucid find` | Start with the roles you’re interested in. If you’re unsure, share LinkedIn, a résumé, a portfolio, or a few interests to get role suggestions. |
| `$lucid find software internships in New York for summer 2027` | Up to five verified openings by default, with links and brief fit notes. |
| `$lucid check <job links>` | Availability and evidence for each link. |
| `$lucid apply <job link>` | Review the opening and form, fill gaps from your answers, and prepare a PDF. Attach a résumé or paste profile links in the same message if useful. |
| `Change the graduation date to May 2027` | A new PDF revision with the changed field highlighted. |
| `Submit draft <ID>` | Send the reviewed version after checking the live form and approved attachments again. |

```text
Software Engineering Intern · Example Company

✓ Opening verified
✓ Form reviewed
● Need your graduation month and year
○ Review application PDF
○ Submit and verify receipt
```

Lucid supports browser submission for reviewable public Greenhouse and Lever forms. Account portals, CAPTCHA prompts, and forms whose fields or submission result cannot be observed may require a handoff. Confirmed submissions are recorded with the employer's receipt. When delivery is uncertain, Lucid checks for confirmation before any retry.

## Local data and model context

Lucid only saves a reusable profile when you ask. Drafts, profile data, the résumé extraction cache, PDFs, and submission history live in your user data directory. On macOS this is `~/Library/Application Support/Lucid`. You can set `LUCID_HOME` to use a different directory. Keep that directory outside the Git clone.

Three scripts handle listing normalization, résumé evidence and field matching, and application revisions and PDF rendering. The model receives compact records and relevant excerpts. Complete drafts stay on disk. Lucid shows the proposed values before entering personal data or uploading files to an employer.

## Develop and verify

From the clone, use the Python environment from installation or the bundled workspace Python.

```sh
python -m unittest discover -s tests -v
python tests/benchmark.py --payload-only
python tests/benchmark.py
```

The payload benchmark runs locally. The full benchmark uses the signed-in Codex CLI to compare input and output usage on synthetic search, long-résumé, and one-field-edit cases. It consumes model usage.

To exercise the browser with synthetic data, run `python tests/browser_fixture.py --ready-file /tmp/lucid-fixture-url` and open the saved URL with `/greenhouse` or `/lever` appended. The Greenhouse-style fixture returns a receipt on submission. The Lever-style fixture adds a required question after a résumé upload so you can test returning to review. For the draft helper's loopback-only test mode, set `LUCID_ALLOW_LOCAL=1` and point `LUCID_HOME` at a fresh temporary directory.
