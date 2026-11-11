---
name: quick
description: Capture spur-of-the-moment ideas or tasks as inert Teletraan proposals, one or many at a time. Use for /quick, quick capture, jot this down, add to the backlog, braindump, /braindump, dump these, or several half-formed ideas at once. Capture only; never admit, execute, research, draft, or publish.
---

# /quick: inert proposal capture

Take everything after `/quick` as the capture text. If it is empty, ask for the one-liner. If Matthew asked for a braindump, ask instead: "What's on your mind? One idea per line, or a stream of consciousness. I'll sort it."

## One item or many

One line or one paragraph is one item. Several lines, bullets or clearly separate thoughts are many items: split them, and run every step below once per item. Speed over polish. Never discard an item, even a weak one, and do not over-edit Matthew's words.

## Per item

Strip legacy AFK markers from the saved text. Preserve Matthew's wording. If the text starts with `goal:` or `task:` (case-insensitive, prefix only), strip the marker and label the proposal source as runnable intent. Otherwise label it as a content idea.

Create a JSON input with exactly this shape. Teletraan requires non-empty `title`, `body`, `source.type` and `source.ref` (`normalizeProposal` in `~/projects/teletraan-core/src/domain/contracts.mjs`) and silently drops every other `source` field, so the date, lane and label must be encoded in `source.ref`:

```json
{
  "proposalId": "Q-YYYYMMDD-HHMMSS-<short-slug>",
  "title": "<one-line title, max 500 bytes>",
  "body": "<full capture text, Matthew's wording>",
  "source": {
    "type": "quick-capture",
    "ref": "quick:YYYY-MM-DD;lane=<build|content|info>;intent=<runnable-intent|content-idea>"
  }
}
```

When capturing several items, add a `-<n>` index after the slug so proposal IDs filed in the same second stay unique. If the capture text names a URL or file path, append it to `ref` as `;origin=<url-or-path>` (max 2000 bytes total). Submit it with:

```text
node ~/projects/teletraan-core/src/cli/teletraan.mjs propose INPUT.json
```

The result must say `liveTask: false`. Do not call `admit`, acquire a lease, start an agent, or create a fallback live queue. If proposal capture fails, append the original text under `## Quick capture` in `~/vault/content-backlog.md` and report the failure.

Confirm with one line per item giving the proposal ID and title (for many items, also the count filed and any that fell back to the backlog), stating that it is inert and awaits Matthew: it is filed in the Teletraan work service, where it becomes work only through a Metroplex card and his Yes (Path B in `~/.claude/rules/external-llm-dispatch.md`).
