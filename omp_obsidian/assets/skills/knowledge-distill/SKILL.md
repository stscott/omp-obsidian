---
name: knowledge-distill
description: Record verified, reusable findings at meaningful milestones or handoff, or when asked to remember a durable decision.
---

Work only within the approved vault scope and with permission to edit. Never store secrets, sensitive data, prompts, transcripts or routine activity.

1. What should a future session do differently, and why? If nothing durable changed, skip the edit. At handoff still use `skill://knowledge-curate` for relevant issues.
2. Use `skill://knowledge-recall` and `omp-obsidian --vault @VAULT@ find --private WORD ...` to locate the canonical note. For consequential changes or competing interpretations use `omp-obsidian --vault @VAULT@ evidence --term "old phrase" --term "new phrase" "Question"` as in recall. Verify authority, date and scope against the latest user direction and primary evidence, such as a decision record or measurement. Clarify ambiguous intent; don't save an unsupported conclusion. A generated flag isn't proof.
3. Update that Markdown note in place. State the current decision first with date, scope, reasoning and source. Preserve the prior decision, rationale and source as dated history, mark it **Superseded** and link it directly to the replacement. Specify what changed and where the old rule still applies. For a distinct new topic only, choose a unique descriptive title under `Notes/`, add a `[[Title]]` link from `Home.md` and connect related notes. Don't edit `Archive/` or generated review content.
4. Rerun the private search and open `omp-obsidian --vault @VAULT@ note "Title"` to verify the evidence is retrievable. Report unresolved uncertainty. Keep any approved chronological handoff separate in `Journal.md` via `omp-obsidian --vault @VAULT@ log "Short summary"`.
