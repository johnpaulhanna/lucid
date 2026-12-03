"""Compare scripted inputs with raw inputs using synthetic, local fixtures."""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from reportlab.pdfgen import canvas


SKILL = Path(__file__).resolve().parents[1]


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return str(path)


def script(work, name, *args):
    env = {**os.environ, "LUCID_HOME": str(work / "state")}
    command = [sys.executable, str(SKILL / "scripts" / name), *map(str, args)]
    result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=45)
    if result.returncode:
        raise RuntimeError(f"{name} {args[0]} failed: {result.stdout.strip() or result.stderr.strip()}")
    return json.loads(result.stdout)


def make_search(work):
    expected = [f"greenhouse:example:{n}" for n in range(1, 6)]
    jobs = []
    for n in range(1, 21):
        jobs.append({
            "job_key": f"greenhouse:example:{n}",
            "status": "open" if n <= 6 else "closed",
            "role": "Engineering Intern",
            "company": "Synthetic Example Company",
            "url": f"https://job-boards.greenhouse.io/example/jobs/{n}",
            "deadline": f"2027-02-{n:02}",
            "marketing_footer": "Parking, building amenities, and newsletter links. " * 18,
        })
    raw = [jobs[0], *jobs]
    short = script(work, "postings.py", "select", "--input", write_json(work / "postings.json", raw))
    question = (
        'From the supplied candidate records, return the first five unique open job keys in order. '
        'Return JSON only with the key "job_keys".'
    )
    return question, raw, short, {"job_keys": expected}


def make_resume(work):
    evidence = "Capstone project: Built a bicycle-route optimizer using Dijkstra's algorithm."
    raw = ["Synthetic résumé for Casey Example."]
    pdf_path = work / "synthetic-resume.pdf"
    pdf = canvas.Canvas(str(pdf_path), invariant=1)
    for index in range(10):
        page = [f"Project and workshop archive, page {index + 1}"]
        page.extend(
            f"Archived workshop {index + 1}.{line}: documented setup and reading notes."
            for line in range(1, 28)
        )
        if index == 6:
            page.append(evidence)
        raw.extend(page)
        text = pdf.beginText(42, 745)
        for line in page:
            text.textLine(line)
        pdf.drawText(text)
        pdf.showPage()
    pdf.save()
    short = script(work, "profile.py", "evidence", "--resume", pdf_path,
                   "--query", "capstone bicycle-route optimizer", "--limit", 2)
    question = 'Which algorithm did the applicant use for the bicycle-route optimizer? Return JSON only with the key "algorithm".'
    return question, raw, short, {"algorithm": "Dijkstra's algorithm"}


def make_revision(work):
    form_url = "https://job-boards.greenhouse.io/example/jobs/1"
    before = "I built a route optimizer."
    after = "I built a bicycle-route optimizer."
    fields = [{"id": "why", "label": "Why this role?", "kind": "textarea", "required": True}]
    answers = {"why": {"value": before, "source": "drafted"}}
    for n in range(1, 13):
        key = f"text_{n}"
        fields.append({"id": key, "label": f"Background question {n}", "kind": "textarea", "required": False})
        answers[key] = {"value": "Synthetic background about project work and collaboration. " * 10, "source": "drafted"}
    body = {
        "job": {"job_key": "greenhouse:example:1", "company": "Example Company", "title": "Intern",
                "listing_url": form_url, "apply_url": form_url},
        "fields": fields,
        "answers": answers,
    }
    prepared = script(work, "draft.py", "prepare", "--input", write_json(work / "draft.json", body))
    patch = {"answers": {"why": {"value": after, "source": "drafted"}}}
    updated = script(work, "draft.py", "revise", prepared["draft_id"], "--patch",
                     write_json(work / "patch.json", patch))
    question = 'Which single field ID is affected by the requested revision? Return JSON only with the key "changed_field".'
    changed = {"changed_fields": updated["changed_fields"]}
    return question, {"draft": body, "requested_update": patch}, changed, {"changed_field": "why"}


def measure(codex, work, model, effort, prompt):
    command = [codex, "exec", "--json", "--ephemeral", "--ignore-user-config", "--skip-git-repo-check",
               "-c", f'model_reasoning_effort="{effort}"', "-C", str(work)]
    if model:
        command.extend(["--model", model])
    result = subprocess.run(command + ["-"], input=prompt, text=True, capture_output=True, timeout=120)
    events = []
    for line in result.stdout.splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    usage = [event["usage"] for event in events if event.get("type") == "turn.completed" and "usage" in event]
    messages = [event["item"]["text"] for event in events if event.get("type") == "item.completed"
                and event.get("item", {}).get("type") == "agent_message"]
    if result.returncode or not usage or not messages:
        errors = [str(event.get("message", event.get("error", ""))) for event in events
                  if event.get("type") in {"error", "turn.failed"}]
        return {"error": " ".join(dict.fromkeys(errors))[:300] or f"No usage result (exit {result.returncode})"}
    answer_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", messages[-1].strip())
    try:
        answer = json.loads(answer_text)
    except json.JSONDecodeError:
        answer = answer_text
    return {
        "answer": answer,
        "peak_turn_input_tokens": max(item.get("input_tokens", 0) for item in usage),
        "total_input_tokens": sum(item.get("input_tokens", 0) for item in usage),
        "total_cached_input_tokens": sum(item.get("cached_input_tokens", 0) for item in usage),
        "total_output_tokens": sum(item.get("output_tokens", 0) for item in usage),
        "tool_calls": sum(event.get("type") == "item.completed" and event.get("item", {}).get("type") in
                          {"command_execution", "mcp_tool_call", "web_search"} for event in events),
    }


def run_case(codex, work, model, effort, mode, question, raw, compact, expected, payload_only):
    comparison = {"case": mode}
    for name, data in (("baseline", raw), ("scripted", compact)):
        encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        prompt = f"{question}\nUse only the supplied fixture data. Do not use tools.\n\n{encoded}"
        metrics = {"largest_payload_bytes": len(encoded.encode())}
        if not payload_only:
            metrics.update(measure(codex, work, model, effort, prompt))
            metrics["matches_expected"] = metrics.pop("answer", None) == expected
        comparison[name] = metrics
    return comparison


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--model", help="Use the same explicit Codex model for all runs.")
    parser.add_argument("--effort", default="low", choices=("low", "medium", "high"))
    parser.add_argument("--payload-only", action="store_true", help="Measure byte sizes without model calls.")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="internship-benchmark-") as directory:
        work = Path(directory)
        cases = [("search", *make_search(work)), ("long_resume", *make_resume(work)), ("one_field_edit", *make_revision(work))]
        results = [run_case(args.codex, work, args.model, args.effort, *case, args.payload_only) for case in cases]
    aggregate = {}
    if not args.payload_only:
        for mode in ("baseline", "scripted"):
            runs = [result[mode] for result in results]
            if all("peak_turn_input_tokens" in run for run in runs):
                aggregate[mode] = {
                    "peak_turn_input_tokens": max(run["peak_turn_input_tokens"] for run in runs),
                    "total_input_tokens": sum(run["total_input_tokens"] for run in runs),
                    "total_output_tokens": sum(run["total_output_tokens"] for run in runs),
                }
    print(json.dumps({"model": args.model or "Codex default", "effort": args.effort,
                      "aggregate": aggregate, "results": results}, indent=2))
    for result in results:
        before = result["baseline"]
        after = result["scripted"]
        if after["largest_payload_bytes"] >= before["largest_payload_bytes"]:
            return 1
        if not args.payload_only and not all(run["matches_expected"] for run in (before, after)):
            return 1
    if not args.payload_only:
        if set(aggregate) != {"baseline", "scripted"}:
            return 1
        if any(aggregate["scripted"][key] >= aggregate["baseline"][key]
               for key in ("peak_turn_input_tokens", "total_input_tokens")):
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
