# Find and check listings

## Choose a search direction

- Use the role, location or remote scope, term, and hard constraints the user already gave. If the role is clear, start as soon as the criteria support a useful search. A broad search is fine when the user explicitly asks for one.
- When the user starts looking and gives neither a role nor background, ask what kinds of roles or work interest them. Offer a LinkedIn profile, résumé, GitHub or portfolio link, or a short description of their skills, classes, or projects as optional ways to get suggestions. A short reply such as “software engineering and data” is enough to establish a direction. Ask for geography or term in the same message when those gaps would prevent a useful search.
- When the user gives background and leaves the role open, suggest up to three role types supported by it. Give a short reason for each and let the user pick or combine them. If they ask Lucid to choose and search, use the best-supported direction and state it. Treat experience and skills as evidence for fit while using the user's stated interests to guide which roles to pursue.
- Read only the relevant parts of materials the user supplies or asks you to reuse. For a résumé PDF, use the workspace Python runtime with `scripts/profile.py evidence --resume PATH --query 'skills projects experience coursework'` and request more focused excerpts as needed. Open supplied profile links directly. If a page requires sign-in or cannot be read, ask for the relevant section or a short summary. Use role titles, skill terms, and public job criteria in search queries. Keep names, contact details, profile URLs, and résumé text out of those queries.

## Find

1. Default to five openings and honor a requested count. Treat a missing eligibility detail as unknown.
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
