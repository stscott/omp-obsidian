---
name: knowledge-distill
description: Record verified, reusable findings at meaningful milestones or handoff, or when asked to remember a durable decision.
---

Work only within the approved vault scope and with permission to edit. Never store secrets, sensitive data, prompts, transcripts or routine activity.

1. What should a future session do differently, and why? If nothing durable changed, skip the edit. At handoff still use `skill://knowledge-curate` for relevant issues.
2. Use `skill://knowledge-recall` and `omp-obsidian --vault @VAULT@ find --private WORD ...` to locate the canonical note. Check the latest user direction and authoritative source, such as a decision record or measurement. A generated flag isn't proof.
3. Update that Markdown note in place. Include date, scope, reasoning, outcome and a source reference. Mark superseded advice explicitly and preserve relevant history. For a distinct new topic only, choose a unique descriptive title under `Notes/`, add a `[[Title]]` link from `Home.md` and connect related notes. Don't edit `Archive/` or generated review content.
4. Rerun the private search and open `omp-obsidian --vault @VAULT@ note "Title"` to verify the evidence is retrievable. Report unresolved uncertainty. Keep any approved chronological handoff separate in `Journal.md` via `omp-obsidian --vault @VAULT@ log "Short summary"`.
