# Mnemos Setup

This guide covers the production path: connect the MCP, get continuity, and
only opt into advanced infrastructure when you actually need it.

Mnemos is a continuity and identity layer for the agent itself — it carries
what the agent should know about *you and how you work together* across
sessions, and in testing it works as memory too (the README's "What it is, and
what it isn't"). It doesn't index your documents or search your codebase, and
it runs alongside whatever you already use for that.

---

## 1. Install

From PyPI:

```bash
pipx install "mnemos-continuity[mcp,embeddings]"
mnemos embeddings download
```

From a local checkout:

```bash
pip install -e ".[mcp,embeddings]"
mnemos embeddings download
```

On Linux, pip also brings PyTorch's graphics-card libraries, over 3 GB in all.
Mnemos doesn't need them; this installs without them, about 350 MB:

```bash
pipx install "mnemos-continuity[mcp,embeddings]" \
  --pip-args="--extra-index-url https://download.pytorch.org/whl/cpu"
```

Mnemos needs Python 3.10 or newer. The `embeddings` extra brings the local
model's libraries (PyTorch among them, a download of 200 to 250 MB on a Mac or
Windows), and `mnemos embeddings download` fetches the model once (about 90
MB). Already have memories? `mnemos embeddings index` makes them all searchable
by meaning at once ([more on meaning search](docs/guide.md#meaning-search)).
Meaning search needs both the libraries and the model. Without either, Mnemos
still works, but recall matches words only and no new belief is proposed; the
agent's wake and an empty recall say so, and `mnemos doctor` shows which mode
you're in (`Semantic:`). To keep recall to words on purpose without the agent
being told each session, set `MNEMOS_WORDS_ONLY_NOTICE=off` where its MCP
server and hooks run.

The distribution package is `mnemos-continuity`. The Python import package and CLI
command are still `mnemos`.

On a Mac, install it outside `~/Documents`, `~/Desktop` and `~/Downloads`, and
keep a checkout installed in place out of them too. macOS doesn't let background
jobs read those folders, so the upkeep and quiet hours setup schedules would fail
there on every run. Setup warns when it finds this.

---

## 2. Check Readiness

```bash
mnemos doctor
```

Doctor only looks: it creates nothing and changes nothing. It:

1. Resolves agent/person/project scope, and says whether its store exists.
2. Says whether upkeep and the quiet hours are scheduled, and where meaning
   search runs.
3. Prints the simple MCP tool list.
4. Once there is a store, shows whether a dedicated model provider is
   configured.

No OpenRouter key is required for baseline continuity.

---

## 3. Connect an MCP Client

### Claude Code

```bash
mnemos mcp install claude-code --write
```

This runs Claude Code's own `claude mcp add`. Then go on to step 4, which
finishes setup for Claude Code.

### Claude Desktop

```bash
mnemos mcp install claude --write
```

Then restart Claude Desktop. For Claude Desktop this is all of setup: it also
schedules upkeep between sessions (step 6). It turns no quiet hours on and asks
nothing about them; to see them or choose them, use the Settings on the agent's
page, or `mnemos hours` (step 6). `--no-upkeep` leaves the upkeep out.

To preview the config without writing:

```bash
mnemos mcp install claude
```

### Codex

```bash
mnemos mcp install codex
```

Run the printed `codex mcp add ...` command, then restart the Codex session.

### Cursor or Generic Clients

```bash
mnemos mcp install cursor
mnemos mcp install generic
```

Paste the printed JSON into the client's MCP config.

---

## 4. Make Continuity Automatic

Connecting the MCP gives the agent memory tools. Two mechanisms bring its memory
to it without anything triggered by hand, and ask it to keep what's durable.
Neither can make it keep anything: the hooks only bring memory in, and nothing
is kept unless the agent saves it. On Claude Code, the keep reminder (below)
asks once, in a session that did real work and kept nothing.

**Server instructions** ship with the MCP server and need no setup. Every MCP
client passes them to its agent: load context at session start, capture durable
things as they come up, correct rather than contradict.

**Session-start injection** is stronger, because it removes the tool call
entirely. On Claude Code:

```bash
mnemos hooks install --write
```

Memory is then injected before the agent's first turn. Preview it first with
`mnemos hooks install` (no `--write`).

The hook fails silent by design: empty, unreadable, or missing memory
contributes nothing and the session starts normally.

If you added only the server, or an agent set Mnemos up for you, the agent's
first session in Claude Code checks what is really on this machine: when
nothing loads its memory at session start, it says so plainly, asks once, and
runs setup itself with your yes. `mnemos doctor` shows the same (`Wake:`).
That session ends by walking you through the quiet hours, one at a time; an
agent that already had Mnemos does it in its next session.

That one command turns on everything setup turns on for Claude Code:

- **The wake:** memory before the first turn, and again after compaction.
- **The cue:** each message you send brings up to three memories that may bear
  on it, or nothing. Messages Claude Code writes itself, such as a background
  task's notice, bring nothing.
- **The keep reminder:** a `Stop` hook. Once a session, when the session did
  real work (ten tool calls, or six of your messages) and kept nothing in
  memory, it asks the agent as it stops whether something is worth keeping.
  "Nothing" is a fine answer, and it never asks twice.
- **Upkeep between sessions,** scheduled with your system's scheduler (step 6).
- **Not the quiet hours.** Setup turns none of them on and asks nothing.
  They're off until you choose them, one at a time: in its next session the
  agent tells you about each and sets up only the ones you want. Its own hour
  and our hour stay offline unless you let them go online, and a dream never
  does. They run your own Claude Code on its own, on your Claude plan, so what
  the agent thinks over in them goes to Anthropic; or, through the model
  endpoint your Claude Code is set to use, to whoever serves that model
  ([what, and how](docs/privacy-security.md#quiet-hours)). With no `claude`
  command they stay off.

To turn each off:

```bash
mnemos hooks install --no-prompt --write    # the cue
mnemos hooks install --no-stop --write      # the keep reminder
mnemos daemon uninstall --write             # upkeep, and the quiet hours with it
mnemos hours off all --write                # only the quiet hours
```

Turning the cue or the keep reminder off runs setup again without it, so it
schedules upkeep unless you add `--no-upkeep`. It leaves the quiet hours as they are.

To set up without scheduling upkeep at all: `mnemos hooks install --no-upkeep --write`.

On Codex, `mnemos hooks install codex --write` installs the wake and schedules
upkeep. Open `/hooks` in Codex to review the new hook.

---

## 5. Simple Mode

Simple mode is the default:

```bash
mnemos serve
```

It exposes only:

- `mnemos_context`
- `mnemos_handoff`
- `mnemos_capture`
- `mnemos_recall`
- `mnemos_correct`
- `mnemos_maintain`
- `mnemos_reflect`
- `mnemos_introduce`
- `mnemos_health`
- `mnemos_journal`
- `mnemos_note`
- `mnemos_page`

The user does not need to set up a database, choose tags, pass agent IDs, learn
engram/hypomnema terminology, configure OpenClaw, or supply a model key.

Optional visual-capable clients can ask `mnemos_context` for an identity graph:

```json
{
  "include_graph": true,
  "graph_max_nodes": 18
}
```

Mnemos still returns the normal continuity packet, plus an SVG image artifact
and structured graph data when the client can display it.

Optional scope:

```bash
mnemos serve --agent-id nova --person-id alex --project-scope mnemos
```

or:

```bash
MNEMOS_AGENT_ID=nova MNEMOS_PERSON_ID=alex MNEMOS_PROJECT_SCOPE=mnemos mnemos serve
```

---

## 6. Maintenance and Models

Mnemos maintenance has three levels:

1. **Local baseline**: always available. Runs decay, connection discovery,
   bookkeeping, promotion checks, correction handling, and reconsolidation
   updates with no provider key.
2. **Client-assisted**: future MCP sampling path for in-band model help during
   active tool calls when the client supports it.
3. **Dedicated background**: optional provider keys for richer deep maintenance
   and autonomous background work.

Dedicated provider example:

```bash
MNEMOS_LLM_PROVIDER=openrouter
OPENROUTER_API_KEY=...
MNEMOS_MODEL=anthropic/claude-sonnet-4-5
```

Deep maintenance can then be requested with:

```bash
mnemos_maintain(deep=true)
```

or from the CLI:

```bash
mnemos consolidate --deep
```

### Upkeep Between Sessions

Setup schedules upkeep with your system's scheduler (step 4, or step 3 for
Claude Desktop), so maintenance happens between sessions rather than only
while one is open: every 4 hours memories fade a little with time and related
ones are linked, and a deeper pass runs each night at 03:00. With no model
chosen for Mnemos, these are local passes only, and nothing leaves your
machine. By hand:

```bash
mnemos daemon install --write     # launchd, systemd, or crontab
mnemos daemon status
mnemos daemon uninstall --write   # off
```

`mnemos daemon install` with no `--write` prints exactly what it would
schedule. This requires no external agent runner. `mnemos doctor` reports
whether upkeep and the quiet hours are scheduled.

### Quiet Hours

Three hours between sessions that are the agent's own: its own hour, up to an
hour with nothing asked of it (08:00); our hour, up to half an hour for the
day's work (19:00, skipped on a day with no work); and the dream, up to twenty
minutes over its memory (03:30). Each runs your own Claude Code on its own,
with the agent's memory, on your Claude plan, so what the agent thinks over in
it goes to Anthropic: its words for the hour, short excerpts of its recent
memory, its wake, and whatever it reads or recalls
([more](docs/privacy-security.md#quiet-hours)). With any other model your
Claude Code reaches, it goes to whoever serves that model instead
([Quiet hours with any model](#quiet-hours-with-any-model)).

Setup turns none of them on and asks nothing. They're off until you choose
them, one at a time. In Claude Code, and inside Hermes, the agent walks you
through each in its next session and sets up only the ones you want. Its own
hour and our hour stay offline unless you let them go online; a dream never
goes online. To see them, or choose them yourself in Claude Code, use the
Settings on the agent's page, or:

```bash
mnemos hours                                # each hour as it is
mnemos hours on mine --at 07:30 --write     # one on, at a time you choose
mnemos hours on ours --online --write       # let one go online (never the dream)
mnemos hours off dream --write              # one off; upkeep stays
mnemos hours off all --write                # all off
```

Inside Hermes the hours are Hermes's own scheduled jobs, which the agent makes
and changes when you ask it; there `mnemos hours` and the page's Settings show
them but don't change them. They run on the model Hermes is set to use, not on
your Claude plan, and the `hermes cron create` lines for making them yourself
are in [hermes-plugin/README.md](hermes-plugin/README.md).

They need the `claude` command. Its location, and Mnemos's, are written into
the jobs when you install them, because a background job doesn't get your
shell's PATH.

### Quiet hours with any model

The hours run through Claude Code, and Claude Code can run a model that isn't
Claude through an Anthropic-compatible endpoint: Ollama (0.14 or later),
OpenRouter, LiteLLM, or a model maker's own (DeepSeek, Moonshot, z.ai). Each
hour runs as its memory's own model, whoever made it; for a mind you named
that signs with its name, it runs the model that mind last introduced itself
with, and wakes as its name.

1. Point Claude Code at the model's endpoint, in the `env` block of
   `~/.claude/settings.json` (or `$CLAUDE_CONFIG_DIR/settings.json`):

   ```json
   {
     "env": {
       "ANTHROPIC_BASE_URL": "https://ollama.com",
       "ANTHROPIC_AUTH_TOKEN": "your key"
     }
   }
   ```

   The hours load none of your other Claude Code settings; from this file they
   take only these variables (`ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN`,
   `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL`, the `ANTHROPIC_DEFAULT_*_MODEL`
   names, `ANTHROPIC_SMALL_FAST_MODEL`, `ANTHROPIC_CUSTOM_HEADERS`,
   `API_TIMEOUT_MS`). Put them here rather than in your shell's profile: a
   scheduled hour doesn't start from your shell. The key is never written into
   an hour's files or its record, and the hour's shell can't see it.
2. Optionally, choose the model the hours run, for every agent on this
   machine: `mnemos hours model <model-id> --write` (`mnemos hours model auto
   --write` goes back to each memory's own), or for one hour of this agent's,
   with `--hour mine`, `ours` or `dream`. `mnemos hours` shows the model, and
   the endpoint by its host.
3. Check it: `mnemos life --hour mine --dry-run` prints the model, who the hour
   is, and the endpoint's host.

Then what the agent thinks over in its hours goes to whoever serves that model,
and they spend that account's usage, not your Claude plan's. Anthropic doesn't
officially support non-Claude models through Claude Code; in practice it
works. The hours stay walled in the same way, because the wall is Claude
Code's own flags, whatever the model.

---

## 7. Advanced Mode

Use advanced mode for debugging, migration, research, or direct control:

```bash
mnemos serve --mode advanced
```

Advanced mode is simple mode, unchanged, plus tools for inspecting and
administering memory: explicit remember and ingest, functional memory and
hypomnema management, beliefs, shared memory, inspect, forget, and explicit
consolidation. It's less tested than simple mode, and says so when it starts.

Full agent workspaces are an advanced integration, not part of the baseline
setup.

To bootstrap a full workspace:

```bash
mnemos bootstrap --agent-name Nova --workspace ~/nova --user-name Alex
```

### OpenClaw (optional)

Background memory maintenance does **not** require OpenClaw — use `mnemos
daemon install` (section 6), which schedules it with launchd, systemd, or
crontab.

OpenClaw adds a different class of job: agent-mediated work that needs a model
and OpenClaw's session APIs, such as the observer context sync, `MEMORY.md`
upkeep, morning briefs, and daily debriefs.

```bash
mnemos connect openclaw
```

Review generated commands before enabling them.

---

## 8. Safety and Release Notes

- Privacy boundaries: [docs/privacy-security.md](docs/privacy-security.md)
- Release checklist: [docs/release-hardening.md](docs/release-hardening.md)

---

## 9. Troubleshooting

### The MCP client does not show Mnemos tools

1. Run `mnemos doctor`.
2. Confirm the client config points to `mnemos serve`.
3. Restart the client session or desktop app.
4. For simple mode, expect exactly twelve tools.
5. For advanced mode, use `mnemos serve --mode advanced`, and expect those
   twelve tools plus its own.

### The agent has no prior memory

That is normal on first run. The first `mnemos_context` creates storage and
returns an empty continuity packet. Use `mnemos_capture` to store preferences,
decisions, project state, and corrections.

### Deep maintenance says it used local maintenance

No dedicated provider is configured. Baseline continuity still works. Add a
provider key only if you want richer model-mediated maintenance or background
work.

### Scheduled jobs fail on a Mac, though the same command works by hand

Mnemos is probably installed under `~/Documents`, `~/Desktop` or
`~/Downloads`, which background jobs can't read; setup and
`mnemos daemon install` print a warning when it is. Install it from PyPI
(`pipx install "mnemos-continuity[mcp,embeddings]"`) or from a built wheel,
then run setup again. Each job's log is in `~/.mnemos/logs`.

### Multiple agents share a machine

Give each agent a scope:

```bash
MNEMOS_AGENT_ID=nova mnemos serve
MNEMOS_AGENT_ID=sage mnemos serve
```

or separate DBs:

```bash
mnemos serve --agent-id nova --db-path ~/.mnemos/nova.db
mnemos serve --agent-id sage --db-path ~/.mnemos/sage.db
```
