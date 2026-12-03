# Find and check listings

## Find

1. Reuse the supplied role, location or remote scope, term, and hard constraints. Ask only if missing criteria prevent a useful search. Default to five openings and honor a requested count. Treat a missing eligibility detail as unknown.
2. Search for focused variants using public job criteria. Use employer postings or their official hiring site as evidence. Aggregators can help discover links. Prefer compact results and open the strongest candidates first. Verify in small batches and stop after finding enough supported matches or after a focused broadening within the user's constraints.
3. Run `python3 scripts/postings.py check URL [URL ...]` for job-specific Greenhouse or Lever links. Open official pages as needed for closed notices, deadline, application route, role dates, eligibility, or geographic restrictions. Where the official API has a role and a job-specific hosted application link, use it as publication evidence. If there are conflicting signals or the user asks about the application form itself, check the live page. The helper's `--excerpt` option can include a short excerpt when helpful.
4. When combining results from several sources, write concise result records to a temporary JSON file as an array or `{"results": [...]}`. Preserve the helper's `job_key` and add only relevant evidence. Use `python3 scripts/postings.py select --input FILE --limit COUNT` for deduplication and selection. Use published requisition IDs or canonical URLs when possible and retain distinct openings with the same title. Set aside confirmed mismatches before ranking. Rank by fit and relevant confirmed eligibility, with deadline or recency as a tie-breaker.
5. Return the verified matches with checked date, official role and employer, location and work mode when known, deadline if published, a brief sourced fit or eligibility note, and a direct link. Flag important unknowns. If there are fewer verified matches than requested, give the supported count. Use a separate short note for unverified leads only when useful.

## Check

Run `postings.py check` for supported URLs in a batch, then use the official listing or application route for unsupported or ambiguous cases. Preserve input order and distinguish these outcomes:

- **Open** when the exact official posting is current, the job-specific application route is available, and there is no explicit closure or known passed deadline.
- **Closed** when the official source for that opening shows closure, the exact listing was removed, or an explicit application deadline passed.
- **Unverified** when access is blocked, a result points to a generic careers page, a redirect changes the posting, or the available evidence is otherwise insufficient.

Return the status, date checked, short reason, and best official URL for each item. Read no résumé or saved personal facts for a link check.
