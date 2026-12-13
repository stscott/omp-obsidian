# omp-obsidian

Give [oh-my-pi (omp)](https://github.com/can1357/oh-my-pi) a project memory you can read in [Obsidian](https://obsidian.md/). Save a decision once, find the line that explains it later, and check that the line is still retrievable after the notes change.

The vault is a directory of Markdown files. Obsidian can be closed. The CLI needs no model for literal search, journal entries or review. Semantic search is an optional local CPU model. There is no server, Obsidian plugin or hosted inference service to configure.

**Want to build your own version?** The [original setup prompt](omp-obsidian.txt) is a design brief, not an installation step. It asks an agent to make broad changes. Review it first; don't run it on top of this installation.

**Already have a vault?** The [standalone omp skill](skills/omp-obsidian/SKILL.md) is a script-free guide for working with ordinary Markdown. It works without this Python package. Choose that for guidance alone, or install the toolkit below for local search, automated checks and the three specialized skills.

## Try it without changing omp

Use Python 3.11 or newer on Linux. The examples use [uv](https://docs.astral.sh/uv/) and a dedicated vault. The first block installs only the CLI, not skills or timers.

```sh
git clone https://github.com/stscott/omp-obsidian.git
cd omp-obsidian
uv venv --python 3.12
source .venv/bin/activate
uv pip install .
export OMP_OBSIDIAN_VAULT="$HOME/Documents/OMP Knowledge"
omp-obsidian init
omp-obsidian note Home
omp-obsidian find --literal canal
```

The starter vault follows **Lantern Loop**, a fictional print shop making a walking map. Try the canal lookup above: the crew left a shortcut off the map because the lock gate closes at sunset. The answer lives in `Notes/Route survey.md`, not in an agent's chat history. The six notes and 21 benchmark questions are examples, not instructions for your real projects.

In Obsidian, choose **Open folder as vault** and select `Documents/OMP Knowledge`. Start at `Home.md`. You can also work entirely in a terminal. Pass `--vault PATH` **before** a command to override the environment variable. Installed skills and timers use the absolute paths of the vault and the virtual environment. Uninstall before moving either.

Start with a new folder. `init --adopt` explicitly opts an existing folder into the workflow and adds missing starter files. Back up the folder first. Use only a vault whose contents you are comfortable sharing with your agent.

## One decision, end to end

Write a short journal entry at the end of a task. Use safe summaries, not pasted conversations. These are fictional examples:

```sh
omp-obsidian log 'Atlas decision: keep the map cache on disk. A cold rebuild exceeded our startup target.'
omp-obsidian review --dry-run
omp-obsidian handoff
```

Verify the reason against the original measurement. In Obsidian, create `Notes/Atlas.md` with the decision, date and evidence. Link it from `Home.md` with `[[Atlas]]`. Now try:

```sh
omp-obsidian find --literal map cache
omp-obsidian note Atlas
```

Results cite a file and line. Open the note before relying on a match. Search skips the journal, generated review, home page, archive, hidden files and symlinks. The journal records what happened; an edited, sourced note records what to do next.

## Optional: search by meaning

```sh
uv pip install '.[semantic]'
omp-obsidian model
omp-obsidian check --dry-run
```

`model` downloads the tokenizer and quantized ONNX weights for [BAAI's BGE-small-en-v1.5](https://huggingface.co/BAAI/bge-small-en-v1.5) from [Xenova's export](https://huggingface.co/Xenova/bge-small-en-v1.5). The revision and SHA-256 digests are pinned. Model files are not included in this repository. Search runs locally using [ONNX Runtime](https://onnxruntime.ai/); it never fetches a missing model in response to a query.

`find` tries literal matches first and falls back to semantic suggestions. Use `--literal` for identifiers, `--semantic` for paraphrases and `--private` to skip miss accounting. Similarity is not confidence that a claim is true. A search can return nothing.

## When a decision depends on the answer

Use `find` for routine lookups. Use `evidence` when the wrong answer would change a decision, when two notes disagree, or when a term could mean several things.

```sh
omp-obsidian evidence --term canal --term "lock gate" "Why did we leave the shortcut off the map?"
```

With the local model, this shows context from up to three candidate notes, even when similarity is too low for ordinary search. These are leads, not answers. A literal term check can expose another meaning outside the shortlist. Read the cited sources and check which project, date and decision each applies to. A signed correction can outweigh a newer informal report.

If two interpretations would lead to different actions, ask which one was intended. If the notes do not establish an answer, say so. When a decision changes, keep the old rationale with its date, mark it superseded and link to its replacement. Link back from the new decision. The command does not rewrite notes or infer which account is true.

## Optional: install the agent workflow

Read the [skills](omp_obsidian/assets/skills/) and [extension](omp_obsidian/assets/omp-obsidian.js) before installing. These affect the default omp profile across projects. Only install them where one shared vault is appropriate.

```sh
omp-obsidian install
# Alternatively, on Linux with a systemd user manager and semantic search set up:
omp-obsidian install --schedule
```

Restart existing omp sessions to load the new extension. The interactive reminder points agents to three skills. It does not send another model request or write facts into your vault.

| Skill | When to use it |
| --- | --- |
| `knowledge-recall` | Before a decision, search for prior attempts and check the cited evidence. |
| `knowledge-distill` | At a milestone, save what changed, why, and how to verify it. |
| `knowledge-curate` | Investigate stale advice, contradictions, duplicate notes and retrieval misses. |

Skills guide the agent; they don't guarantee that it saves every finding. The toolkit doesn't crawl your chat history. Work without a journal entry or note isn't captured automatically.

### What runs on a schedule?

- **Hourly — `omp-obsidian review`.** Compare the last 14 UTC days of `Journal.md` to current notes. Write possible gaps, conflicts, stale advice and retrieval health to `Knowledge review.md`. These are heuristic leads, not corrections. Verify them before editing a note. Keep your own comments outside the generated section.
- **Weekly — `omp-obsidian check`.** Run the local semantic benchmark. The review reports the result. Check the timers with `systemctl --user list-timers 'omp-obsidian-*'`. Without systemd, run both commands manually or schedule them yourself.

### Test the evidence, not just the filename

`Benchmarks.json` pairs questions with supporting passages. Replace the fictional cases with your own when you replace the starter notes. `path` is relative to the vault; `evidence` must appear on one line. Add unrelated questions to make sure search can abstain.

```json
[
  {"query": "Why persist map tiles between launches?", "path": "Notes/Atlas.md", "evidence": "A cold rebuild exceeded our startup target"},
  {"query": "How long does a lunar eclipse last?", "negative": true}
]
```

Use `check --dry-run` to preview. A recorded run must find supporting lines in the top three for at least 70% of positive questions, reject all negative controls and retain the evidence and previously passing ranks. A failed run does not lower the baseline. Inspect changed notes and retrieval behavior before changing an answer key.

For a positive case, optionally add `"wrong"` with a distinctive quote from an obsolete decision or disputed report. Use a different line from the expected evidence. If the misleading passage outranks the right one or is returned without it, the check flags a regression. A lower-ranked distractor is worth reviewing but is not itself a failure. These are checks against examples you supply, not automatic fact-checking.

On the untouched Lantern Loop vault, v0.2.0 with the pinned CPU model found the expected passage first for **14 of 18** questions. The other four were still missing in the top three. All three unrelated questions returned no suggestions. Neither of the two annotated misleading passages ranked ahead of the correct evidence. That's a small reproducible example, not an accuracy guarantee for your vault. Run `omp-obsidian check --dry-run` before replacing the examples to compare.

To run the tests from the checkout, use `python -m unittest discover -s tests`. To include real inference, install the semantic extra, run `omp-obsidian model`, and set `OMP_OBSIDIAN_TEST_MODEL` to the directory it prints before running the tests.

## Privacy and removal

Local search does **not** make a hosted coding agent private. Text the agent reads may enter its provider's context. Don't mix unrelated workspaces, secrets or private correspondence. `--private` skips aggregate accounting; it cannot hide command arguments from shell history. Failed lookups are counted by broad topic, not saved as query text. Don't publish your vault or local state with a fork.

```sh
# Use the same vault and environment as installation.
omp-obsidian uninstall
```

This removes owned integration files and timers, not the vault. Check any reported local modifications before removing the virtual environment. Keep your own backups. Cloud sync, Git commits and backups are not configured for you.

The local model stays under `${XDG_CACHE_HOME:-~/.cache}/omp-obsidian/`. Per-vault state (including vectors, aggregate counts and benchmark results) stays under `${XDG_STATE_HOME:-~/.local/state}/omp-obsidian/`. Treat this as private data. Uninstall integrations before clearing their state. These parent directories may serve more than one vault.

## Related work

These are useful alternatives and background reading, not required installations.

- [Andrej Karpathy's LLM Wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) describes maintaining an interlinked wiki over source material. [pi-llm-wiki](https://github.com/zosmaai/pi-llm-wiki) implements that pattern for pi.
- [Obsidian Skills](https://github.com/obsidianmd/obsidian-skills) teaches agents Obsidian Markdown, Bases and Canvas. The skills here focus on deciding what to retain and when to recheck it.
- [Basic Memory](https://github.com/basicmachines-co/basic-memory) is worth exploring for Markdown knowledge shared across MCP clients.
- [QMD](https://github.com/tobi/qmd) combines full-text and vector retrieval with local reranking. Consider it if searching document collections is your main goal.
- [omp skills](https://omp.sh/docs/skills) are the native mechanism used here. For a separate review step before installing third-party skills, see [skillvet](https://github.com/stscott/skillvet).

## License

[MIT](LICENSE) for this toolkit. Third-party applications, libraries and model weights retain their own licenses. This is an independent project, not an official Obsidian or omp distribution.
