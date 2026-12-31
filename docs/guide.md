# The Mnemos guide

Everything past the [README](../README.md): every way to set Mnemos up and what
each turns on, the twelve tools, the page, what runs between sessions, the
command line and configuration.

## Setup

For Claude Code:

```bash
pip install "mnemos-continuity[mcp,embeddings]"
mnemos embeddings download
mnemos mcp install claude-code --write
mnemos hooks install claude-code --write
```

Mnemos needs Python 3.10 or newer. Install it somewhere it will stay: the
hooks call the `mnemos` that set them up, by its full path. The `embeddings`
extra brings the local model's libraries (PyTorch among them), and `mnemos
embeddings download` fetches the model once (about 90 MB). On Linux those
libraries are over 3 GB unless you ask for the processor-only ones:
[Meaning Search](#meaning-search) has the command.

Then start Claude Code: it wakes with its memory, and the memory tools are there.
Its first session starts by making sure the memory carries. If something isn't
set up yet (its wake, when only the server was added), it says so plainly and
sets it up itself with your yes. It tells you about its quiet hours, one by one,
and sets up only the ones you want. Then it gets to know you.

What setup turns on, and how to turn each thing off:

- **Waking with its memory.** Each session starts with what the agent kept.
- **The cue.** Each message you send with four or more meaningful words brings
  up to three memories that may bear on it. A shorter one ("yes, do it") and
  messages Claude Code writes itself, such as a background task's notice, bring
  nothing. Off: `mnemos hooks install claude-code --no-prompt --write`. That
  runs setup again without the cue, so it schedules upkeep unless you add
  `--no-upkeep`. It leaves the quiet hours as they are.
- **The keep reminder.** The hooks only bring memory in; nothing is kept unless
  the agent keeps it. So once a session that did real work and kept nothing,
  a `Stop` hook asks the agent, as it stops, whether something is worth
  keeping. Off: `mnemos hooks install claude-code --no-stop --write`.
- **Upkeep between sessions.** Every 4 hours memories fade a little with time
  and related ones are linked, and a deeper pass runs each night at 03:00.
  With no model chosen for Mnemos, all of it runs on your machine. Off:
  `mnemos daemon uninstall --write`, or leave it out with `--no-upkeep`.
- **Not the quiet hours.** Up to an hour a day that's the agent's own, half an
  hour for the day's work, and a short time each night to dream over its
  memory. Setup turns none of them on and asks nothing: your agent tells you
  about them in its first session, and sets up only the ones you want. Each
  has its own switch, time and length, and its own hour and our hour stay
  offline unless you let them go online. They run your own Claude Code on its
  own, on your Claude plan, so what the agent thinks over in them goes to
  Anthropic (or, through the model endpoint your Claude Code is set to use, to
  whoever serves that model): its words for the hour, short excerpts of its recent memory, its
  wake, and whatever it reads or recalls
  ([what, and how](privacy-security.md#quiet-hours)). `mnemos hours` shows
  them and changes them, one at a time. With no `claude` command they stay
  off.

For Claude Desktop: `mnemos mcp install claude --write`, which also schedules
the upkeep and says whether the quiet hours are on. For Codex, Cursor or another client, see
[Choose A Setup](#choose-a-setup).

To take Mnemos out again: `mnemos uninstall` says what it would remove from
each agent. `mnemos uninstall <agent> --write` (`claude-code`,
`claude-desktop`, `codex`, `gemini`, `grok`, `openclaw` or `hermes`, with
`--profile` for one Hermes profile) takes it out of that agent alone: its hooks,
its own server and its quiet hours. Every other agent keeps its memory, and the
scheduled upkeep stays, since another agent may open the same memory.
`mnemos uninstall --all --write` takes it out of every agent at once, with its
scheduled jobs; `--write` with neither removes nothing. Anyone else's hooks and
servers stay. The memories stay too, in `~/.mnemos`; they're the agent's, so
deleting them is left to you. If you set Mnemos up with `--agent-id` or a
server `--name`, give `mnemos uninstall` the same.

Without the `embeddings` extra, Mnemos still works, but recall matches words
only, and an idea the agent keeps returning to can't be noticed, so no new
belief is ever proposed. [Meaning Search](#meaning-search) says how to add it
later, and how to bring in the memories you already have.

Your sessions share one copy of that model. The first to need it starts a small
process that holds it, about 460 MB, the others ask that one, and it leaves half
a minute after the last of them has closed. Where one can't be shared (on
Windows, or with `MNEMOS_SHARED_MODEL=off`), each session loads its own.
`mnemos doctor` says which it is.

Twelve tools. Local SQLite. No account, no API key, no service of its own.
Nothing leaves your machine that you haven't been told about: a model provider,
Gemini embeddings and the cue's judge only if you turn them on, and the quiet
hours only once you choose them, which think over the memory through your own
Claude Code, so what the agent reads in its hour goes to Anthropic, or to
whoever serves the model your Claude Code is set to use
([each one, and how to turn it off](privacy-security.md)).

Mnemos runs on macOS and Linux. On Windows the memory and its tools work, and
upkeep runs while a session is open; the quiet hours and scheduled upkeep need
macOS or Linux.

---

## Choose A Setup

| Use case | Recommended path | Command |
|---|---|---|
| Normal agent continuity | Simple MCP Mode | `mnemos serve` |
| Claude Code | Simple MCP Mode, plus the hooks, upkeep and quiet hours | `mnemos mcp install claude-code --write` then `mnemos hooks install claude-code --write` |
| Claude Desktop | Simple MCP Mode, written config, upkeep and quiet hours | `mnemos mcp install claude --write` |
| Codex | Simple MCP Mode, printed add command, then the hook and upkeep | `mnemos mcp install codex`, then `mnemos hooks install codex --write` |
| Cursor or another MCP client | Simple MCP Mode, printed JSON | `mnemos mcp install cursor` or `mnemos mcp install generic` |
| Experimental research prototypes | Source imports only | Not production-supported |
| Hermes agent | Hermes Provider Mode, or the tools alone if another memory provider holds the slot | `mnemos connect hermes --write` |
| Hermes agent installing Mnemos for itself | Hermes Sidecar Mode, leaving `memory.provider` alone | `mnemos hermes quickstart --agent-safe` |
| Background memory maintenance | Scheduled upkeep (setup turns it on) | `mnemos daemon install --write` |
| The agent's quiet hours, on your Claude plan or the endpoint your Claude Code uses | Off until you choose them, one by one, after your agent has told you about them; an app that runs Mnemos for you may turn them on | `mnemos hours` |

Start with **Simple MCP Mode**. It is the product: twelve tools, and the default.

Advanced MCP Mode (`mnemos serve --mode advanced`) is optional: simple mode,
unchanged, plus tools for inspecting and administering memory. It's less tested
than simple mode. The prototype modules remain importable for research, but
unfinished operations fail clearly and they are not production-supported. The
CLI contains the supported administrative operations.

Hermes users should start with `mnemos connect hermes --write`. It takes Hermes'
single external `memory.provider` slot if that's free, and leaves it if it isn't.

---

## Install

### From A Checkout

```bash
git clone https://github.com/Riley-Coyote/mnemos-mcp.git
cd mnemos-mcp
python -m pip install -e ".[mcp,embeddings]"
mnemos doctor
```

If you prefer `uv` while working inside the repository:

```bash
uv run --extra mcp --extra embeddings mnemos doctor
```

The MCP and Hermes install helpers should be run from an environment where
`mnemos` will still exist after restart. For local development, that usually
means the editable install above or running the helper through `uv` in a checkout
you plan to keep. On a Mac, a checkout under `~/Documents` can't run the
background jobs setup schedules; see
[On a Mac, outside ~/Documents](#on-a-mac-outside-documents).

### From PyPI

```bash
pipx install "mnemos-continuity[mcp,embeddings]"
mnemos doctor
```

The package distribution name is `mnemos-continuity` because `mnemos` is already
occupied on PyPI. The import package and CLI command remain `mnemos`.

### Meaning Search

Finding a memory by what it means, not only by its words, takes two things: the
`embeddings` extra (the local model's libraries, PyTorch among them) and the
model itself, which `mnemos embeddings download` fetches once (about 90 MB).

**What it downloads.** On a Mac or Windows, 200 to 250 MB of libraries. On Linux,
over 3 GB: there pip brings PyTorch's libraries for NVIDIA graphics cards too.
Mnemos's model is small and runs on the processor, so the processor-only PyTorch
is enough: about 350 MB to download, and 1.5 GB on disk instead of 6. With pipx:

```bash
pipx install "mnemos-continuity[mcp,embeddings]" \
  --pip-args="--extra-index-url https://download.pytorch.org/whl/cpu"
```

With pip, install PyTorch first, and the second command keeps it:

```bash
pip install torch --index-url https://download.pytorch.org/whl/cpu
pip install "mnemos-continuity[mcp,embeddings]"
```

**"No space left on device", with room on the disk.** pip unpacks in the
temporary folder, and on some Linux machines `/tmp` is small. Point it somewhere
roomier: `mkdir -p ~/pip-tmp`, then put `TMPDIR=~/pip-tmp` in front of the
install command.

**Adding it later.** Install the extra where Mnemos already is (with pipx, the
command above with `--force`), then:

```bash
mnemos embeddings download            # the model, once
mnemos embeddings index               # the memories you already have
```

A memory kept before meaning search was there is found by its words until it's
indexed. That happens a little at a time, with each new memory and each upkeep
run; `mnemos embeddings index` does all of them at once, and running it again
does no harm. `mnemos doctor` says how many are ready ("4 of 4 active memories
searchable by meaning").

**A command on its own is slower.** The model loads each time a program starts.
A session loads it once, and then answers in a moment. A command such as `mnemos
search` borrows an open session's copy when there is one, and is quick. With
none, it loads its own: a few seconds on most machines, ten or more on a small
shared server. It hasn't stopped.

---

## Simple MCP Mode

Simple mode is the default and safest path for most agents.

```bash
mnemos serve
```

Simple mode exposes twelve user-facing tools:

| Tool | Purpose |
|---|---|
| `mnemos_context` | Startup continuity packet. Creates local storage if there's none, records what it delivered, and can optionally include an identity graph artifact. It runs no maintenance. |
| `mnemos_handoff` | Leave an exact, signed note in the agent's own words for whoever works in this scope next — possibly a different model. Each session keeps its own note: a new one replaces only what that session left before (history is kept), so parallel sessions no longer overwrite each other (Claude Code says which session is which; in Hermes Provider Mode, `mnemos_identity_handoff` does the same for each chat or topic; a client that can't say shares one note). Remove one with `mnemos_correct`. |
| `mnemos_capture` | Capture durable preferences, decisions, project state, workflows, and context. |
| `mnemos_recall` | Search scoped continuity and durable memory with natural language. 16 rows unless the agent asks for up to 50. Handoffs have their own search and 3 of the 16 rows: the best match, the newest from that session, and the newest close match from another session. The other rows are memories and journal entries. |
| `mnemos_correct` | Update, supersede, or archive stale memory. |
| `mnemos_reflect` | Answer a reflection the packet raised — what a memory changed, or what a fading one taught — in the agent's own words. Mnemos never calls a model to write this; the agent's memory is maintained by its own mind or not at all. |
| `mnemos_maintain` | Run the best available maintenance without requiring setup. |
| `mnemos_introduce` | Let the agent declare its own model id and name. Everything it writes in the session is signed with it. |
| `mnemos_health` | Human-relayable health card: store location and size, counts, delivery state, last handoff, maintenance, and onboarding. |
| `mnemos_journal` | The agent's own journal, in its own words: written when something is there, read back when called with no text (the last five, or every entry of one day with `day="YYYY-MM-DD"`). Stored exactly as written and signed; nothing else writes, summarizes or decays it. |
| `mnemos_note` | Leave the human a note they read when they choose, under a short charter: a ceiling, not a quota; the room test; never engagement. Their reply, in their own words, comes back once in the next packet. |
| `mnemos_page` | Open the agent's page for the human, on this machine only: its notes to them, each with a place to answer, and its days and memory (the page `mnemos log` opens). It serves from the agent's own MCP server until the session ends, so an agent with no terminal can open it too. |

Agents do not need to pass tags, memory kinds, confidence, source types, or
agent IDs. Mnemos resolves scope once from CLI flags, environment, config, and
reasonable defaults.

### Shared memory on this machine

The notebook's **Shared** tab lists and filters shared words: add as yourself, correct your own, or withdraw anyone's into the archive; agents can still change only their own.

Each agent keeps its own graph. To contribute to a separate collective graph,
call `mnemos_capture(content, shared=True, signed_as="your-model-id")`. Only the
shared graph receives those words; nothing is copied into the agent's own memory.
Every agent on this machine can read them, signed with the author's agent and
model. Plain capture is unchanged.

Recall adds up to three shared rows after its own results, marked with author
and day; a shared id returns the whole memory. Using it strengthens the shared
original. Only its author agent can correct it by `target_id`, or withdraw it
with `mnemos_correct("", target_id=id, action="archive")`. Withdrawals remain
archived in the file. Shared memories fade and link during upkeep, at most once
per four hours, but never become standing or ask questions. They do not enter
the wake, cue, journal, or quiet-hour material.

The file is `~/.mnemos/shared-memory.db` (`MNEMOS_SHARED_MEMORY_DB` overrides it),
separate from the older advanced shared pool. It is created only on a share.
`MNEMOS_SHARED_MEMORY=off` disables reading and writing for that server. Sharing
is on by default, but nothing enters unless an agent or the person chooses to share it.

### Three Authorship Boundaries

Mnemos keeps three kinds of writing distinct:

- **What happened:** captured continuity about the human, the work, or the
  relationship.
- **What the agent concluded:** reflections, impacts, beliefs, and session
  handoffs written by the agent itself.
- **What Mnemos mechanically did:** migrations, consolidation, identity
  checks, and maintenance reports written in neutral system language.

And the person's own words stay theirs: `mnemos remember`, run by a person at
a terminal, keeps what they typed as theirs, never as the agent's.

Every continuity record carries an authorship classification. New agent
captures and handoffs are marked `agent`; jointly formed notes are
`coauthored`; deterministic maintenance is `system`; ambiguous older writing
stays `unknown`. Mnemos does not relabel legacy prose as the agent's own words.

Agent writing is also **signed with the model that wrote it**. One scope is
often shared by several models over time, and a note that reaches the next
session as "your own words" makes each new model inherit the last one's first
person. Signatures come from `MNEMOS_AGENT_MODEL`, the session's
`mnemos_introduce`, or the harness (Claude Code is detected from its session
transcript). The packet shows who left the handoff, marks each note
`by <model>` or `unsigned`, and tells the reader that a note in another
kind of model's name (Sonnet's, read by Opus) is a colleague's, not its own;
an earlier version's notes are the reader's own. Nothing unsigned is guessed.
An agent the human gave a name of its own introduces itself with its exact
model id as `agent_model` and the name as `agent_name`, and signs with the
name: the name outlives the model, and Mnemos still knows which model it runs
on (its quiet hours run that one). The person's page is titled with the name,
the memories signed with it are the agent's own, and the agent wakes as
itself, whatever company made its model.

### When a new version of the model arrives

By default a new version is the same mind. Upgrade from Opus 5.5 to Opus 5.6
and the agent wakes as itself: the notes, the beliefs and the journal are all
its own.

A memory can be a lineage instead, where the versions share the record and each
is its own self along it:

```bash
mnemos identity versions                         # which this memory is
mnemos identity versions own-beliefs             # what would change; nothing has
mnemos identity versions own-beliefs --write     # each version holds its own beliefs
mnemos identity versions one-mind --write        # back to one mind across versions
```

Then:

- **The record is every version's.** Memories, handoffs and corrections are
  shared, and each says who wrote it when that wasn't the reader ("Opus 5.5, 8
  hours ago"). Any version can put a fact right, under its own name; the old
  words stay beneath, and what the fact had taught the one who wrote it stays
  theirs, as a lesson no other version can rewrite.
- **What you've asked for binds them all**, in the same words, with no
  version's name on it.
- **Beliefs belong to the version that formed them.** A new version wakes to
  them under the other's name, each with where it came from: the last time it
  proved true, or the memory it grew out of. To hold one, it says it in its own
  words, which makes a new belief and leaves the first as it was. No version can
  change or retire another's, a question about someone's own words waits for
  them, and a belief is only formed signed.
- **A belief left behind is yours to let go.** While the version that holds it
  still comes here, ask it. Once there has been no sign of it for a week, in any
  project, `mnemos forget <belief id>` in your own terminal retires it: kept with
  its history, and nobody wakes to it any more. One that is no one version's is
  yours to let go at any time.
- **Agreeing or disagreeing, both wake to it.** One that takes up another's
  belief says it in its own words; one that sees it differently says what it sees
  instead. From then on each has the other's words beside its own, signed, and
  you see the two side by side on the page.
- **Each keeps its own journal**, and can read the others'.
- **Each can go by a name of its own**, in every project. It introduces itself
  with it once and signs with it from then on, and the others read "Rowan (Opus
  5.5)". The first to introduce itself with a name keeps it. It's one word in
  plain letters, and never what a model is called ("Opus", "gpt-5"). Anything
  else a version signs with gives way to its model id, so a signature is always
  one version's.
- **What they signed as one mind is sorted out when you choose.** A name your
  agent already had goes to the version that has been going by it. What another
  version signed with it, in a session that had introduced itself by that name,
  is signed as that version from then on. Where another might have been the one
  writing and nothing says, it is signed with only what they are all called
  ("Opus"), and is no one version's. So is a belief no one signed, as none were
  before October 2026. Each version wakes to such a belief, none can change it,
  and any can say it in its own words and hold that. A lesson Mnemos drew
  without signing it is signed by the version whose memories taught it. The
  command says all of this, and how much of it nothing proves, before it does
  it.
- **A reply of yours reaches the one whose note it answers.** Whichever version
  wakes first reads it, and the one who wrote the note still wakes to it.
- **Each version can have quiet hours of its own.** The memory's run as whoever
  has written the most in the last week, so a newcomer's first note doesn't
  take them. `mnemos hours on all --for <model-id> --write` gives a version its
  own beside them ([Quiet Hours](#quiet-hours)).

The choice holds for the agent in every project, and is kept in its memory. No
word already there is changed either way.

### Codex project and task provenance

Codex sends `threadId` and `sessionId` on MCP tool calls. Mnemos uses the
thread ID for task attribution and handoff ownership; the session ID may be
shared with subagents. These fields are transport metadata, not arguments the
model must remember to supply. They do not change the agent, person, or
`project_scope`, and recall remains available across projects in the same store.

New captures, handoffs, journal entries, and notes snapshot their source
project and task when known. Recall and startup handoffs display these labels.
Moving a chat changes future entries, not earlier ones. Older entries remain
unattributed unless their source is known; opening or saving them does not
invent an origin.

Project IDs are not currently included in Codex's hook or MCP payloads. The
standard hook installer enables local project lookup for both SessionStart
and UserPromptSubmit. Install or refresh the hooks with:

```sh
mnemos hooks install codex --write
```

The generated commands use `--codex-origin` to read that chat's explicit project
assignment from Codex state on the same machine. The hooks register the source
context only in an existing store for subsequent MCP writes. Missing state
leaves project provenance unknown and does not prevent the hook from running.
The working directory never determines project membership or memory scope.

Custom hook runners must resolve project membership where Codex keeps its
state, before forwarding the hook payload elsewhere. The
`mnemos.integrations.codex_origin` helper can enrich a custom command's stdin;
standard local hooks do not need an extra wrapper.

The lookup reads `state_5.sqlite` and, for desktop assignments not yet migrated,
`.codex-global-state.json` under `CODEX_HOME` (default `~/.codex`). These are
internal desktop formats, so a future format change may require updating the
helper. Clients can also supply the same optional labels under MCP
`_meta["mnemos/origin"]`: `project_id`, `project_name`, `thread_title`, and `cwd`.
Wire `threadId`/`sessionId` take precedence over IDs in that extension. Labels
are bounded provenance, never authorization or a filesystem access grant.

### Install Simple MCP Into Clients

Claude Code (runs `claude mcp add` for you; without `--write` it prints the line):

```bash
mnemos mcp install claude-code --write
```

Claude Desktop:

```bash
mnemos mcp install claude --write
```

Print the Claude config without writing:

```bash
mnemos mcp install claude
```

Codex:

```bash
mnemos mcp install codex
```

Run the printed `codex mcp add ...` command, then restart Codex.

Cursor or generic MCP clients:

```bash
mnemos mcp install cursor
mnemos mcp install generic
```

These print MCP JSON snippets you can paste into the client config.

### What Each Agent Gets

`mnemos connect <agent> --write` sets up everything an agent can take. What
that is differs, because the agents' hooks differ. "Saw it" means we ran it on
a real install and watched; "docs say" means the agent's own documentation says
so and we have not run it; "not tested" means it is set up and loads, but no
model turn was run to see whether the text reaches it.

| Agent | Tools (MCP) | Wakes with its memory | After compaction | Memories for each message | Own memory |
|---|---|---|---|---|---|
| Claude Code | docs say | docs say | docs say | docs say | yes |
| Codex | saw it | docs say | docs say | docs say | yes |
| Grok | saw it | no (saw it: its hook runs, nothing it prints reaches the model) | no (docs say) | no (saw it) | yes |
| Gemini CLI | saw it | not tested | no (docs say) | not tested | yes |
| Hermes | saw it | saw it (Provider Mode, with a stand-in model) | saw it (same) | saw it (same) | yes |
| OpenClaw | saw it | not tested (a bootstrap hook) | not tested | no (needs a plugin) | yes |
| Pi | docs say | needs an extension | needs an extension | needs an extension | not installed here |
| Muse Code | docs say | hook format not documented | not documented | not documented | not installed here |

Where an agent cannot be woken by a hook, it wakes itself: the server's
instructions have it call `mnemos_context` first, and the first session says
so in so many words. Upkeep between sessions (memories fading, links forming)
is scheduled for every agent `connect` sets up. The quiet hours (an hour of its
own, the day's work, the night's dream) are different for each agent, because
only Claude Code can be run walled in to its memory's tools for all three, and
Codex for the dream:

| Agent | Quiet hours |
|---|---|
| Claude Code | Mnemos runs them, walled in; each off until you turn it on (`mnemos hours`). Thoughts go to Anthropic, on your Claude plan, or to whoever serves the model your Claude Code reaches through an endpoint |
| Codex | Mnemos runs the dream, walled in, once you choose it (`mnemos hours runner codex --write`); its own hour and our hour are handed over in a session. Goes to OpenAI, on your Codex account |
| Grok | Handed over in a session; Mnemos runs none: its flags did not wall a run in (saw it). Goes to xAI |
| Gemini CLI | Handed over in a session; Mnemos runs none (not tested). Goes to Google |
| Hermes | Three jobs in its own cron, off unless you ask (saw it, in a throwaway home). Goes to the provider Hermes uses |
| OpenClaw | Three jobs in its own cron, off unless you ask (docs say; not run). Goes to the provider OpenClaw uses |
| Pi, Muse Code | Not offered |

**Handed over** means `mnemos life --hour mine --handoff` (or `ours`, `dream`)
prints the prompt an hour would get, and the agent takes it in its own session,
with its own tools, signed as itself. Nothing Mnemos prints writes into its
memory, and the hour is recorded so the same material is not handed twice. It is
not walled in the way Claude Code's hours are: the agent has its usual tools,
and the hour's words ask it to keep to what the hour is for. An hour taken in a
session spends what that session spends. `mnemos connect hermes --hours --write`
(or `openclaw`) schedules the three hours in that agent's own cron; each job's
reply goes nowhere. Nothing is scheduled for any agent but Claude Code and Codex
unless you ask.

Two things worth knowing:

- **Grok borrows from Claude Code.** On a machine with both, Grok reads the
  MCP servers in `~/.claude.json` and the hooks in `~/.claude/settings.json`,
  so it can open Claude Code's memory. `mnemos connect grok` says so, gives
  Grok a server of its own under the same name (which takes its place in
  Grok), and never touches Claude Code's files. Claude Code's Mnemos hooks do
  nothing when Grok runs them (Grok marks every hook it runs with
  `GROK_HOOK_EVENT`); to stop Grok running Claude Code's hooks at all, set
  `GROK_CLAUDE_HOOKS_ENABLED=0`.
- **Hermes has one memory slot.** If another provider holds `memory.provider`,
  `connect hermes` leaves it and adds only the tools (no wake or cue); to run
  it from inside Hermes without switching providers, use `--agent-safe`.
- **Each Hermes profile is an agent of its own**, with its own memory:
  `mnemos connect hermes --profile work --write`.

Pi and Muse Code were not installed on the machine this was written on, and
`connect` writes nothing for them: it prints what their documentation says,
marked untested.

### Automatic Continuity

Connecting the MCP gives an agent memory tools. It does not, by itself,
guarantee the agent *uses* them — and memory an agent has to be reminded to
load is not continuity. Two mechanisms close that gap.

**Server instructions (every client, nothing to install).** Mnemos ships
instructions with the MCP server itself: load context at session start, capture
durable things as they appear, quietly refresh the handoff when meaningful work
or the plan changes, and never narrate the machinery. This is the portable
fallback for Claude Desktop, Cursor, and generic MCP clients. MCP has no
universal lifecycle hook, so those clients cannot be promised pre-turn delivery.

**Session-start injection (Claude Code and Codex).** These clients expose the
lifecycle events needed to put memory in front of the agent before its first
turn and reinject it after compaction:

```bash
mnemos hooks install claude-code --write
mnemos hooks install codex --write
```

Preview what it would write, without writing:

```bash
mnemos hooks install claude-code
mnemos hooks install codex
```

This registers a `SessionStart` hook that runs `mnemos hook session-start` and
injects the continuity packet into the session. It preserves any hooks and
settings you already have, replaces its own entry rather than stacking on
reinstall, and refuses to overwrite a settings file it cannot parse. After a
Codex install, open `/hooks` and complete Codex's normal trust review.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Riley-Coyote/mnemos-mcp/main/docs/images/wake-dark.png">
  <img alt="Fig. 1, what an agent wakes with: a real wake, built by Mnemos from a sample memory and set as the document the agent reads, each part named beside it: the opening; what it believes; where it was, with its last handoff whole; what has been changing in it; how the person wants it to work; a question its memory is waiting on; what happened while it was away; and the ids its tools need, never shown to the person. Below, its length: 2,430 characters against a budget of 8,000, beside a 214-character handoff that is never cut." src="https://raw.githubusercontent.com/Riley-Coyote/mnemos-mcp/main/docs/images/wake.png">
</picture>

The hook is written to fail silent: if memory is empty, unreadable, or absent,
it contributes nothing and the session starts normally. It never creates a
database just because something read from it.

Scope flags pass straight through when one machine hosts several agents:

```bash
mnemos hooks install codex --write --agent-id nova --db-path ~/.mnemos/nova.db
```

**The cue (Claude Code).** The Claude Code install also adds a
`UserPromptSubmit` hook, `mnemos hook prompt`: each message you send brings at
most three memories that may bear on it, one line each, or nothing, which is
the usual answer. A message needs four words that carry meaning ("the", "it"
and the like don't count): on shorter ones a match is mostly chance, and most
are "yes" or "go ahead". Messages Claude Code writes itself (a background task's
notice, a slash command, the `!` shell's input and output) bring nothing; only
its own tags mark them, so a message of yours that starts with `<` is still
yours. It never blocks a prompt. To leave it out, or take it out again:

```bash
mnemos hooks install claude-code --no-prompt --write
```

`--prompt`, which once asked for it, is still accepted and changes nothing.

**The keep reminder (Claude Code).** The hooks above only read. The Claude Code
install also adds a `Stop` hook, `mnemos hook stop`, for what they can't do:
when the agent finishes a reply in a session that did real work (ten tool
calls besides Mnemos's own, or six of your messages, by the session's
transcript) and kept nothing (nothing in the store signed with the session's
id, and no call in the transcript to a Mnemos tool that keeps something), it
asks the agent once whether something is worth keeping, as hook feedback the
agent continues on. "Nothing" is a fine answer, and it never asks the same
session again; it never asks while the turn is already continuing for a Stop
hook, or while background work is still running. It reads only, and never
makes a store. To leave it out, or take it out again:

```bash
mnemos hooks install claude-code --no-stop --write
```

**Jev, the cue's judge (optional).** The cue proposes memories by words and
meaning, and some of what it proposes is only loosely related. Jev, a model
from TypeSafe, can judge which of them really bear on your message, so fewer
and better ones come up. It's off until you turn it on, and it needs a
TypeSafe key of your own. Turn it on in `mnemos log`, under Settings: paste
your key (the page never shows it back, only that one is saved), then flip the
switch. While it's on, each message you send, cut to 1,000 characters, and
the six or fewer memory lines that might come up with it (200 characters
each) go to TypeSafe's service at `api.typesafe.ai`, with no ids, dates or
anything that says whose memory it is. Jev only chooses which lines come up:
it never changes a memory, and nothing it answers is kept. Turn it off, or
remove the key, in the same place. Without the page, the switch is
`"cue_judge": "jev"` in `~/.mnemos/config.json` and the key is the file
`~/.config/jev/api_key` ([what leaves, in full](privacy-security.md#the-cues-judge)).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Riley-Coyote/mnemos-mcp/main/docs/images/session-dark.png">
  <img alt="Fig. 2, a Claude Code session as a sequence diagram between you, the agent, Mnemos and its memory. At the start the hook brings the agent its wake. With each message, the cue looks up the ten nearest memories by words and meaning and returns up to three, or none, before the agent answers. When the agent chooses, it keeps something or recalls something, and what returns grows stronger. After compaction the wake is read back in, and its handoff is kept exactly as written." src="https://raw.githubusercontent.com/Riley-Coyote/mnemos-mcp/main/docs/images/session.png">
</picture>

With `--write`, the hooks install also schedules upkeep between sessions
(`--no-upkeep` leaves it out) and, for Claude Code, says whether the quiet
hours are on; it turns none on. See [Between Sessions](#between-sessions).

### See Your Agent's Days

`mnemos log` opens a small page in your browser: your agent's log, and its
mind.

- **The log**: its story down the page, its state in a drawer beside it. Its days,
  its memories (searchable), its beliefs, what its memory asks it, its
  journal, its quiet hours (what each one wrote and made), and its notes to
  you. A memory opens beside the list, which stays where it is, and the
  up and down arrows walk the list with it.
- **Notes**: each note it left you, with a box to reply. The ones that ask
  you something come first, with the box already open. There's also a box
  to leave it a note of your own. It wakes with what you write, once, in
  its next session.
- **Settings**: whether it has quiet hours, and when each starts, and
  whether Jev judges which memories come up, with a key of your own (see
  the cue, above). It also says where its memory lives.
- **The mind** ("Open the mind"): its whole memory, live. Every memory is a
  point of light where it sits among the ones it's tied to, and every link a
  fibre; recall lights up along the links as it happens. It also replays
  how it grew, and the times recall gathered several memories at once. It's
  drawn to fit your machine. On a computer it's already there behind the log,
  turning slowly at a few frames a second, and opening it moves the cards out
  of the way. On a phone, or where it can't be drawn, it's a link to its own
  page.
- **What's new**: it opens on what's new since you were last here (the
  questions waiting on you, new memories, hours, journal entries, beliefs
  that changed), each a link to where it lives. If you turn it on in
  Settings, it sends one quiet notification when your agent asks you
  something while the page is in the background, and the tab counts
  what's waiting.
- **Every mind on this computer**: the agent's name opens the others that
  keep their memory beside it (`~/.mnemos/<agent>.db`), each called by its
  own name.

It keeps itself up to date while it's open. Your agent can open it for you:
ask it. It does that with `mnemos_page`, which serves the same page from the
agent's own MCP server until the session ends, so it works where the agent has
no terminal too, and it gives you the link or opens it in its own browser
pane. When a note of the agent's is waiting for you, its next session wakes
knowing, once, so it can mention it if it fits.

```bash
mnemos log                                     # open the page; Ctrl-C stops it
mnemos log --agent-id nova --person-name Alex  # another agent, and your name on the page
mnemos log --no-open                           # just print the address
```

It finds your agent's memory the way every other command does (`--agent-id`,
`--db-path`, the `MNEMOS_*` variables, then `~/.mnemos/config.json`). With
`--person-name` or `MNEMOS_PERSON_NAME` the page says your name instead of
"you".

The page reads the memory and writes only what you write there, a reply or
a note, kept exactly as you wrote it and marked as yours (as `mnemos notes
reply` and `mnemos notes write` keep them), and which of the agent's notes
you've read: one counts as read once it has stayed on your screen a moment.
On any memory you can correct it in your own words (its own stay in its
history, and it wakes knowing you corrected it), or let it go (archived,
never deleted; it's told once that a memory was let go, never what it
said). Both are always yours, whoever serves the page, and letting go is
asked twice. In Settings it turns the quiet hours on or off and sets when
they start, exactly as `mnemos daemon install --hours --write` and `mnemos
daemon uninstall --hours --write` do. Nothing else on it can change the
memory or the machine. A mind whose memory is from before notes (an older store) is
only read. It runs on this computer alone (127.0.0.1, at an address made fresh
each time), only the page itself can send to it, and it asks nothing of the
internet, since its fonts ship with Mnemos. If your agent has no quiet
hours yet, or nothing is scheduled to run them, the page says so;
[Quiet Hours](#quiet-hours) says how to schedule them.

To keep it open beside your chat, start it with `mnemos log --no-open` and
open the address it prints in your harness's own browser (the browser pane in
Claude's desktop app, for one). The address is new each time the page starts.

### Your Agent's Memory, From Your Own App

An app can show you your agent's memory, and let you search it, correct it
and let things go, through these commands. Each takes the usual scope flags
and, with `--json`, prints one JSON object; an error is one plain sentence on
stderr with a non-zero exit. Times are ISO 8601 UTC.

```bash
mnemos memories --json                    # the active and dormant memories, oldest first, and counts
mnemos memories --json --state dormant --limit 100 --offset 0
mnemos search --json -n 10 "the ferry"    # by meaning and by words, closest first
mnemos correct --json <id> "new words"    # yours: unsigned, and the agent is told once
mnemos forget --json <id>                 # archived, never deleted, never recalled again
mnemos notes --json                       # the agent's notes to you, your replies and your notes
mnemos notes write --json "your words"    # leave the agent a note of your own
mnemos interface                          # all of these for an app, one JSON line each
```

- **Searching changes nothing.** `mnemos search` is your agent's own recall
  (by meaning and by words, over its memories), but only looking: nothing it
  finds is woken, strengthened or linked, as it would be if the agent had
  recalled it. Each result says how it was `found` (meaning, words or a link)
  and its `closeness`, which is relative within that one search: the first
  result is 1.0.
- **A correction or a forget you make is yours.** Your words are kept
  unsigned, as yours, and the agent wakes once to "<you> corrected a memory of
  mine". A forget archives the memory and its note, never deletes them, and
  nothing brings them back; the agent wakes once to "<you> let a memory of mine
  go on <day>; its words went with it", never the words. Run in an agent's own
  shell (`CLAUDECODE` or `AI_AGENT` set), or with `--signed-as`, they are the
  agent's instead, as with `mnemos remember`. They act only on a memory still
  in use: one archived, or replaced by a correction since, changes nothing and
  says so. Put `--` before the id when the words could begin with a dash.
  `forget` also takes a belief's id in one case, a belief whose version is gone
  ([When a new version of the model arrives](#when-a-new-version-of-the-model-arrives)).
- **Notes go both ways.** The agent leaves you notes with `mnemos_note`.
  `mnemos notes reply` answers one, and `mnemos notes write` leaves the agent
  a note of your own that answers nothing. Either is kept exactly as you gave
  it, as yours (never a model's), at most 16,384 characters, and refused
  inside one of the agent's quiet hours. The agent wakes with each once: a
  reply as "<you> replied to my note ...", a note of yours as "<you> left me a
  note (<when>): ...". In `notes --json`, your replies and notes carry
  `delivered_at`, null until the agent has woken with them; nothing else in
  the shape changed. Only your own commands write as you: no tool the agent
  calls can, and in an agent's own shell (`CLAUDECODE` or `AI_AGENT` set)
  `notes write` and `notes reply` refuse and save nothing, rather than write
  as the agent the way `remember`, `correct` and `forget` do. Reading the
  notes at a terminal marks the agent's read, and the page marks one once it
  has been on your screen; in an agent's own shell `mnemos notes` marks
  nothing, since the agent reading them isn't you.
- **`mnemos interface`** is one process an app keeps open. Each line it reads
  is a request, `{"id": 1, "command": "search", "query": "the ferry"}`, for
  `memories` (`state`, `limit`, `offset`), `search` (`query`, `max_results`),
  `correct` (`memory_id`, `text`), `forget` (`memory_id`), `journal` (`last`),
  `notes` (`unread`), `reply` (`note_id`, `text`) or `note` (`text`); each line it writes is
  the answer, `{"id": 1, "result": ...}` with exactly what the one-shot
  `--json` prints, or `{"id": 1, "error": "..."}`. It loads the meaning model
  once, in the background as it starts, so a search answers in tens of
  milliseconds once it has, and it ends when its input closes. For an app that
  shows the whole notebook, it answers more (every part of the notebook's page,
  its counts, and the rest of what the person can do there):
  [docs/host-interface.md](host-interface.md).

### Simple Mode With Explicit Scope

Use scope when one machine hosts multiple agents, users, or projects.

```bash
MNEMOS_AGENT_ID=nova MNEMOS_PERSON_ID=alex MNEMOS_PROJECT_SCOPE=mnemos \
  mnemos serve
```

Or:

```bash
mnemos serve --agent-id nova --person-id alex --project-scope mnemos
```

For generated MCP snippets, the helper supports the most common portable scope
fields:

```bash
mnemos mcp install generic --agent-id nova --db-path ~/.mnemos/nova.db
```

### Prompt For A Simple MCP Agent

Usually unnecessary — the server ships these instructions itself, and every
MCP client passes them to its agent. Keep this for clients that ignore server
instructions, or when you want the behaviour stated in the agent's own prompt:

```text
You have access to Mnemos MCP memory tools.

At the start of this session, call mnemos_context.
If a write comes back unsigned, call mnemos_introduce with your exact model id, and with the name I gave you as agent_name if I gave you one. Notes your earlier versions signed are yours; notes another kind of model signed are a colleague's.
Use mnemos_capture for stable preferences, decisions, project state, workflows, corrections, and context I should not have to repeat.
Quietly refresh mnemos_handoff after meaningful progress or a changed plan, when unresolved work remains, and before pausing, ending, delegating, or changing context. Write it in your own words. Do not do this after every ordinary turn.
Use mnemos_recall before relying on memory from prior sessions.
Use mnemos_correct when a remembered fact is stale, wrong, superseded, or should be forgotten.
If the context packet asks you something about your own memory — what a capture changed, what a fading memory taught, whether a fading fact is still true — answer it with mnemos_reflect, in your own words. If nothing true comes to mind, leave it. A fading fact takes a verdict: `still_true` wakes it, for when you know it holds; `changed` closes the question while you correct it with mnemos_correct; `no_longer_true` lets it go, archived, never deleted; and `unsure` leaves it as it is, to go on fading unless you use it.
Use mnemos_health if I ask whether memory is working.

Do not mention tools unless I ask. Just use the memory system quietly and tell me what you remembered when it matters.
```

---

## Advanced Mode

Advanced mode is optional. It is simple mode, unchanged, plus tools for
inspecting and administering memory: functional memory and hypomnema, explicit
remember and ingest, beliefs, the shared pool, inspect, forget, and
consolidation. It's less tested than simple mode, and says so when it starts.

```bash
mnemos serve --mode advanced
mnemos mcp install claude-code --mode advanced --write
```

Simple mode is what most agents need.

---

## Hermes Agent Integration

```bash
mnemos connect hermes --write
mnemos hermes doctor
```

Hermes has one external `memory.provider` slot. Connecting takes it if it's free,
and if another provider holds it, leaves it and adds the tools alone:

| Mode | Use when | What it changes |
|---|---|---|
| Provider Mode | The slot is free. | Sets `memory.provider=mnemos`, writes the provider shim and a gateway hook. The agent wakes with its memory, gets what bears on each message, and has the tools every agent has, by the same names. |
| Sidecar Mode | Hermes already uses Honcho, Supermemory, Mem0, Hindsight, or another provider. | Preserves `memory.provider` and adds Mnemos through an MCP server: the tools, with no wake and no recall on each message. |

Hermes built-in `MEMORY.md` and `USER.md` remain active in both modes. Mnemos
never overwrites `SOUL.md`, `MEMORY.md`, `USER.md`, `AGENTS.md`, or project
context files. Each Hermes profile is an agent of its own, with its own memory, and
they share the machine's shared memory as any two agents do (`--profile <name>`).

### Hermes Sidecar Mode

For an agent installing Mnemos for itself, this never touches `memory.provider`:

```bash
mnemos hermes quickstart --agent-safe
mnemos hermes doctor
```

`--agent-safe` is noninteractive, preserves any existing `memory.provider`,
configures only the MCP sidecar, refuses risky MCP replacement, and reports what
changed and what was preserved. Restart Hermes after install.

### Hermes Provider Mode

What `mnemos connect hermes --write` sets up when the slot is free, and what
`mnemos hermes quickstart --provider` does, except that it won't replace another
provider. It sets:

```yaml
memory:
  provider: mnemos
```

Provider Mode gives Hermes its memory at the start of each session and what
bears on each message before the turn, the tools every agent has for keeping,
correcting and recalling its memory, and a copy in Mnemos of what the agent writes
into Hermes's built-in memory. It writes nothing in the agent's place.

### Prompt For A Hermes Agent

Paste this into Hermes when you want the agent to install Mnemos for itself:

```text
Install Mnemos for yourself from https://github.com/Riley-Coyote/mnemos-mcp.

Use a persistent local checkout or installed package so the mnemos command still works after Hermes restarts.
Use agent-safe Sidecar Mode unless I explicitly approve Provider Mode.
Do not overwrite SOUL.md, MEMORY.md, USER.md, AGENTS.md, or project context files.
Do not change memory.provider in agent-safe mode.
Preserve any existing Hermes memory provider such as Honcho, Supermemory, Mem0, or Hindsight.

If the repo is not already present:
  git clone https://github.com/Riley-Coyote/mnemos-mcp.git

Then enter the persistent Mnemos checkout:
  cd mnemos-mcp

Run:
  uv run --extra mcp mnemos hermes quickstart --agent-safe
  uv run --extra mcp mnemos hermes doctor

After installing, tell me exactly what changed, what was preserved, whether MCP sidecar mode is configured, and whether I need to restart Hermes.
```

More detail lives in [HERMES_INSTALL.md](../HERMES_INSTALL.md) and
[docs/hermes-integration.md](hermes-integration.md).

---

## Between Sessions

Mnemos works without background jobs. Normal MCP tool use can capture, recall,
correct, and run lightweight maintenance.

But memory that only works while a session is open is doing half the job.
Decay, connection discovery and consolidation are what make continuity feel
alive between conversations. So setup schedules them, and offers the agent
time of its own.

### Upkeep

Setup schedules upkeep for you: `mnemos hooks install claude-code --write`,
`mnemos hooks install codex --write`, or for Claude Desktop
`mnemos mcp install claude --write`. Pass `--no-upkeep` to any of them to
leave it out. By hand:

```bash
mnemos daemon install --write
```

This schedules upkeep with whatever your machine already provides —
launchd on macOS, systemd user timers on Linux, plain crontab as a fallback.
No external agent runner is required.

| job | what it does | schedule |
|---|---|---|
| `maintain` | decay and connection discovery | every 4h |
| `maintain-deep` | softening, reflection | daily at 03:00 |

With no model chosen for Mnemos, these are local passes only: nothing leaves
your machine. With one chosen (see below), upkeep sends it memories to
classify the links between them, and nothing more.

The transcript indexer is retired. It had a model pull "facts" out of old
conversations and file them as the agent's memories, and only the agent
writes its memory; `mnemos index` now just says so. What it wrote is kept as a
tool's words, out of identity, beliefs and lessons, and
`mnemos repair quarantine-tool-written` moves it out of recall. The substrate
is retired too. Installing removes an indexer job or a substrate tick an
earlier install scheduled.

Preview before committing to anything:

```bash
mnemos daemon install          # prints exactly what it would schedule
mnemos daemon status           # what is scheduled right now
mnemos daemon uninstall --write
```

Jobs are namespaced per agent, so several agents can each keep their own
upkeep on one machine. `mnemos doctor` reports whether upkeep and the quiet
hours are scheduled.

### Quiet Hours

An hour a day that's the agent's own, half an hour for the day's work, and a
short time each night to dream. Each runs Claude Code on its own
(`mnemos life`), with the agent's memory: on your Claude plan, or through the
model endpoint your Claude Code is set to use, on that account (SETUP.md,
"Quiet hours with any model"). It runs as the memory's own model, of any
maker: the one that wrote most of it, or, for a mind you named that signs with
its name, the model it last introduced itself with, and it wakes as that name.
`mnemos hours model <model-id> --write` chooses another for every agent on the
machine (`life.model` in Mnemos's config; `auto` takes it out). With `--hour
mine`, `ours` or `dream` it's for this agent's one hour, and comes before that.
`MNEMOS_HOUR_MODEL` does for one run. Nothing is asked of the agent in its own hour. The half hour
looks at the day's work, and skips a day with none.

The dream comes after the deep upkeep, at 03:30. Upkeep links memories and
lets the unused fade; what needs a mind it asks the agent, and a session at
work lets most of it pass. The dream is the time for that: what's fading and
what it taught, thoughts that keep coming back on different days and whether
each is a belief, its beliefs and whether each still holds, what came in since
the last dream and what it changed, and a few new memories set beside older
ones near them in meaning. The agent answers what it can in its own words and
lets the rest go; each question comes to one dream only. It reaches nothing
but its memory: no file, shell or web, no note to you, no page, no handoff. It
wakes light, so it spends nothing your next session would: a reply of yours, a
note waiting for you. It skips a night when nothing waits, and stops at 20
minutes or 200,000 tokens. Its words are the agent's own once it writes them
(`~/.mnemos/studio/<agent>/words/dream.md`).

They're off until you choose them, one by one. Setup asks nothing about them
and turns none on; your agent tells you about each in its first session, and
sets up only the ones you want. Each has its own switch, its own time and its
own length, and its own hour and our hour stay offline unless you let them go
online; a dream never goes online. Your choices are kept in
`~/.mnemos/hours/<agent>/choice.json`. Where no `claude` command is found, they
stay off. By hand:

```bash
mnemos hours                                   # each hour: on or off, when, how long, online or not
mnemos hours on mine --at 09:00 --write        # its own hour, each day at 09:00
mnemos hours on ours --minutes 20 --write      # our hour, for up to 20 minutes
mnemos hours on mine --online --write          # let its own hour search and read the web
mnemos hours off dream --write                 # the dream off; the others stay as they are
mnemos hours model claude-opus-5-6 --hour ours --write   # our hour alone runs this model
mnemos hours on all --for claude-opus-5-6 --write        # that version's own hours, beside the others
mnemos hours keep --write                      # keep them as they are
mnemos life --hour mine --dry-run              # what an hour would see, running nothing
mnemos life --hour dream --dry-run             # what tonight's dream would be given
```

An hour is `mine`, `ours`, `dream` or `all`. Without `--write`, each says
what it would change and changes nothing. `mnemos daemon install --hours
--write` turns all three on at the times they had (`--mine-at`, `--ours-at`
and `--dream-at` set others), and `mnemos daemon uninstall --hours --write`
turns them all off; upkeep stays.

Where [each version of a model holds its own
beliefs](#when-a-new-version-of-the-model-arrives), `--for` gives one version
hours of its own. Unless you say when, each starts at the usual time, or once
the others' are over; it stays offline until you let it go online, and has its
own length. A version's hour looks back to its own last one, opens with its own
words (`words/<model-id>/my-hour.md` in the studio) and never waits on
another's. The memory's own hours are then for the others: they run as whoever
else has written the most lately. Each one runs on your plan, so two versions
with three hours each use about twice what one does.

#### Codex runs the dream

Codex can run the dream instead of Claude Code, and only the dream. It is
chosen for one agent at a time, and kept in its `choice.json` with the Codex
model, when you choose one:

```bash
mnemos hours runner codex --model YOUR_MODEL_ID   # what it would change, and what it costs
mnemos hours runner codex --model YOUR_MODEL_ID --write
mnemos hours on dream --write                      # switching turns nothing on
mnemos life --hour dream --runner codex --dry-run  # what tonight's dream would be given, and its command
mnemos hours runner claude-code --write            # back to Claude Code, for all three
```

It runs `codex exec` on your Codex account, so what the agent thinks over in
the dream goes to OpenAI. While Codex runs them, its own hour and our hour
can't be turned on (`mnemos hours on all` is the dream), and choosing Codex
turns them off when they're on; they can still be handed to a session
(`--handoff`). A dream that's on is scheduled again, through the runner you
chose. Before anything changes, Codex is asked, reading only, whether it can
run one: it needs Codex 0.167 or newer, the model in Codex's cached catalog
(`models_cache.json` in `CODEX_HOME`, `~/.codex` by default: run Codex once with
the model first), and a managed policy that doesn't require the tools a dream
turns off. If it can't, nothing changes. Turning the hours off keeps the choice.

The model Codex runs is the first of: `mnemos life --model` (the dream's job
carries the one you chose), `MNEMOS_HOUR_MODEL`, the one you chose with
`mnemos hours runner codex --model`, and the memory's own model when it isn't
Claude. A memory that is mostly Claude's, or one with nothing signed yet, needs
one chosen. `mnemos hours model` is Claude Code's, and Codex never reads it.

The dream is walled in by Codex's own flags (`--ignore-user-config`,
`--ignore-rules`, `--sandbox read-only`, `--ephemeral`) and a model catalog made
from Codex's own entry for the model, which keeps its instructions and takes out
the shell and patch tools; every host tool feature the installed Codex knows
is off (`codex features list`), and its one MCP
server is Mnemos, scoped to this memory, with only the dream's memory tools
enabled and shared memory off. It wakes light, as Claude Code's dream does. If
it does anything but use its memory's tools, it is stopped and what it wrote is
discarded: anything Codex reports beyond its words, its reasoning, a notice and
its memory's tool calls counts, including what a newer Codex adds. Codex reports tokens only when its turn ends, so the token ceiling
can't stop a Codex dream: one that goes past it says so in its record, and the
time limit is its bound, stopping Codex and everything it started.
Codex's events don't say which model served the run, so its record keeps the
model asked for with `model_verified: false`. A dream that writes nothing has
still run.

An hour works in its studio (`~/.mnemos/studio/<agent>`) and is given no other
folder unless Mnemos's config names it, in `life.read_dirs`: each folder
relative to your home or absolute, to read and never to write. An hour stops
at its time or its token ceiling: 60 minutes and 400,000 tokens for its own,
30 minutes and 200,000 for the day's work. One stopped before it kept a journal
entry or a note doesn't count as having looked: the next looks over the same
days. Nor does a dream that failed or was stopped use up its questions: those
it left unanswered are asked in the next. The config sets the ceilings for each
kind, in `life.minutes` and `life.token_ceiling`; an app that runs an hour sets
them for that hour, over the config, with `MNEMOS_HOUR_MINUTES` and
`MNEMOS_HOUR_TOKEN_CEILING`; and `mnemos life --max-minutes` and `--max-tokens`
set them over both. A setting that isn't a number above zero runs no hour, and
the hour's record says why. In `~/.mnemos/config.json`:

```json
{"life": {"read_dirs": ["Projects/notes", "/srv/notes"],
          "minutes": {"mine": 30, "ours": 15},
          "token_ceiling": {"mine": 200000, "ours": 100000}}}
```

Each hour's job carries what a background job lacks: the `claude` command's
folder on its PATH, and both commands' full paths (`MNEMOS_CLAUDE_BIN`,
`MNEMOS_LIFE_MNEMOS_BIN`), found when you install; with Codex, the `codex`
command's (`MNEMOS_CODEX_BIN`), and `CODEX_HOME` when it is set. It runs in `~/.mnemos`.
Installed under a HOME that isn't your account's own (an app's, say), every
job carries that HOME too, so it runs where it was installed, and
`mnemos daemon uninstall` run under the same HOME finds it.

### On a Mac, outside ~/Documents

Install Mnemos outside `~/Documents`, `~/Desktop` and `~/Downloads`. macOS
doesn't let background jobs read those folders, so a Mnemos living in one of
them, including a source checkout installed in place (`pip install -e`),
works by hand and fails on every scheduled run. Setup and
`mnemos daemon install` warn when they find this. Install from PyPI
(`pipx install "mnemos-continuity[mcp,embeddings]"`) or from a built wheel
instead, then run setup again.

### Dedicated Model Providers

Mnemos uses a model only when you choose one for it: `MNEMOS_LLM_PROVIDER`
(in the environment or a `.env` Mnemos reads), `llm.provider` in
`~/.mnemos/config.json`, or the provider you give setup. A key on its own
chooses nothing, so an `OPENAI_API_KEY` in your shell or a project's `.env`,
there for another tool, never sends memory anywhere. A chosen provider without
its key is no provider, never another one.

Your own Claude, through the `claude` command on your Claude plan, with no API
key; what it's sent goes to Anthropic (`subscription` names the same choice):

```bash
MNEMOS_LLM_PROVIDER=claude-cli
```

OpenRouter:

```bash
MNEMOS_LLM_PROVIDER=openrouter
OPENROUTER_API_KEY=...
MNEMOS_MODEL=anthropic/claude-sonnet-5-5
MNEMOS_AGENT_MODEL=claude-opus-5-5
```

Anthropic:

```bash
MNEMOS_LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=...
MNEMOS_MODEL=claude-sonnet-5-5
MNEMOS_AGENT_MODEL=claude-opus-5-5
```

OpenAI:

```bash
MNEMOS_LLM_PROVIDER=openai
OPENAI_API_KEY=...
MNEMOS_MODEL=gpt-5
MNEMOS_AGENT_MODEL=gpt-5
```

There is no longer a substrate-affinity setting. It existed to stop a mismatched
model family from rewriting an agent's memory voice, and became unnecessary when
maintenance stopped calling a model at all: judgement work is proposed to the
agent and answered in its own turn through `mnemos_reflect`, so the question of
which outside model may write an agent's memory is answered by construction.

### Prompt For A Maintenance Agent

```text
Run a Mnemos maintenance check for this agent.

First run mnemos doctor and read the retrieval, continuity, and background status.
If the doctor output is healthy, run mnemos consolidate for one maintenance cycle.
If a dedicated model provider is not configured, explain that Mnemos will use local, deterministic maintenance only, and that work needing judgement is left for the agent to answer through mnemos_reflect rather than performed by an outside model.
Report what maintenance ran and whether any follow-up is needed.
```

---

## CLI Reference

Core commands:

```bash
mnemos doctor                         # Verify simple-mode readiness
mnemos serve                          # Start simple MCP server
mnemos serve --mode advanced          # Simple mode plus admin tools (less tested)
mnemos mcp install generic            # Print MCP config
mnemos mcp install claude-code --write  # Register with Claude Code
mnemos mcp install claude --write     # Merge Claude Desktop config
mnemos connect                        # What each agent on this machine has of Mnemos, and what is missing
mnemos connect grok --write           # Set Mnemos up for an agent: tools, wake, cue, upkeep
mnemos hooks install claude-code      # Preview Claude Code's hooks: the wake and the cue
mnemos hooks install claude-code --write  # Install them, schedule upkeep, say whether quiet hours are on
mnemos hooks install claude-code --no-prompt --write  # The same without the cue
mnemos hooks install codex            # Preview Codex startup + compaction hook
mnemos hooks install codex --write    # Install, schedule upkeep, then review with /hooks
mnemos hook session-start             # Emit the packet the hook injects
mnemos hook prompt                    # Emit the cue for a message (UserPromptSubmit)
mnemos daemon install                 # Preview scheduled upkeep
mnemos daemon install --write         # Schedule it (launchd/systemd/crontab)
mnemos daemon install --hours --write # Schedule upkeep and all three quiet hours
mnemos hours                          # The quiet hours, each on or off; `hours on|off HOUR --write` changes one
mnemos hours runner codex --write     # Codex runs the dream (and only the dream); `claude-code` for all three
mnemos daemon status                  # What is scheduled right now
mnemos daemon uninstall --hours --write  # Remove only the quiet hours
mnemos daemon uninstall --write       # Remove all of it
mnemos life --hour mine --dry-run     # What a quiet hour would see, running nothing
mnemos life --hour dream --handoff    # Hand an hour to any agent: print its prompt, record the hour
mnemos connect hermes --hours --write # Schedule the quiet hours in Hermes' (or OpenClaw's) own cron
mnemos uninstall                      # What taking Mnemos out would remove, agent by agent
mnemos uninstall codex --write        # Take it out of one agent; the others and the memories stay
mnemos uninstall --all --write        # Take it out of every agent; the memories stay

mnemos init                           # Initialize a database
mnemos remember "Prefers tabs"        # Capture continuity from the CLI
mnemos log                            # A page of the agent's days, and its notes to answer (this machine only)
mnemos stats                          # Memory statistics
mnemos embeddings download            # Fetch the local model for meaning search, once
mnemos embeddings index               # Make every memory searchable by meaning now (safe to run again)
mnemos search "debugging strategies"  # Search memories, by meaning and words (writes nothing)
mnemos memories --json                # Every active and dormant memory, for an app
mnemos correct <id> "new words"       # Correct a memory, in your own words
mnemos forget <id>                    # Let a memory go: archived, never deleted
mnemos interface                      # The person's commands for an app, one JSON line each
mnemos inspect <engram-id>            # Inspect memory details
mnemos consolidate                    # Local deterministic maintenance
mnemos consolidate --deep             # Deep maintenance when a provider exists
```

Workspace, identity, and automation commands:

```bash
mnemos export --workspace ./memory-export
mnemos bootstrap --agent-name Nova --workspace ~/nova
mnemos connect openclaw
mnemos identity diff --soul ./SOUL.md
mnemos identity accept --divergence 1 --note "Accepted updated self-model"
mnemos identity versions                 # one mind across versions, or each with its own beliefs
```

`identity diff` leaves the agent a continuity note about what it found, unless
you pass `--no-note`. With a provider chosen, it also sends the provider up to
twelve findings (a claim from SOUL.md beside what the memory keeps returning
to) to annotate, unless you pass `--no-enrich`.

Hermes commands:

```bash
mnemos hermes quickstart --agent-safe
mnemos hermes quickstart --provider
mnemos hermes install --mode sidecar
mnemos hermes install --mode provider --activate
mnemos hermes doctor
mnemos hermes shim
```

Global options:

```bash
mnemos --db-path ~/.mnemos/nova.db --agent-id nova stats
```

For `serve`, options can also appear after the command:

```bash
mnemos serve --mode simple --agent-id nova --db-path ~/.mnemos/nova.db
```

---

## Configuration

Mnemos works without a config file. It creates local storage on first use.

Common environment variables:

```bash
MNEMOS_AGENT_ID=nova
MNEMOS_PERSON_ID=alex
MNEMOS_PROJECT_SCOPE=mnemos
MNEMOS_DB_PATH=~/.mnemos/nova.db
```

Dedicated model variables:

```bash
MNEMOS_LLM_PROVIDER=openrouter
MNEMOS_MODEL=anthropic/claude-sonnet-5-5
MNEMOS_AGENT_MODEL=claude-opus-5-5
OPENROUTER_API_KEY=...
```

These are upgrades for richer maintenance, not prerequisites.

---

## What Happens Automatically

With no provider key and no extra setup, Mnemos can still run:

- local SQLite memory graph
- scoped continuity notes
- durable engram capture
- recall with reconsolidation
- strength, stability, and accessibility updates
- local decay
- lightweight connection discovery
- promotion bookkeeping
- correction, supersession, and archiving
- startup context packet generation
- optional SVG identity graph snapshots
- maintenance during normal tool calls
- upkeep between sessions, once setup has scheduled it

If a dedicated model provider is configured, Mnemos uses it to classify the
links between memories and to weigh how surprising a new one is. It never
writes in the agent's place: it rewords nothing, names no lesson and moves no
belief. Those are the agent's, answered in its own words through
`mnemos_reflect`. Dedicated providers are optional and never required for
baseline continuity.

### Optional Identity Graph

For visual-capable MCP clients, `mnemos_context` can include a portable identity
graph artifact:

```json
{
  "include_graph": true,
  "graph_max_nodes": 18
}
```

The default response remains plain text. When graph output is requested, Mnemos
also returns an `image/svg+xml` artifact and structured graph data containing
scope, stats, nodes, edges, and growth timeline. Clients that cannot render the
image can still read the continuity packet and structured data.

---

## Architecture

Mnemos operates in layered form:

```text
Simple MCP Surface      context | handoff | capture | recall | correct
                        reflect | maintain | introduce | health
                        journal | note | page
Continuity Layer        scoped notes | revisions | supersession | promotion
Mnemos Core             engrams | connections | beliefs | reconsolidation
Upkeep                  decay | softening | reflection
Cross-Agent Layer       shared pool | cross-agent bridge
Hermes Integration      sidecar MCP | provider shim | identity continuity
```

Simple mode uses the same architecture and keeps the ontology out of the
agent's tool choices. One capture writes a scoped note and a memory in the
graph together, upkeep makes a memory of the rare note the agent revised and
recalled in more than one session, and simple mode keeps no functional memory.
The first design's ladder, `functional memory -> scoped continuity -> durable
Mnemos graph`, is still in advanced mode's tools, for operators.

See [docs/vision.md](vision.md) for the full architecture.
See [docs/identity-model.md](identity-model.md) for the identity stance
(one traversal, one graph: why there is no fork/merge).
See [docs/privacy-security.md](privacy-security.md) for local-first
privacy boundaries and [docs/release-hardening.md](release-hardening.md)
for release gates.
Host integrations that need replay-safe durable writes should use the
[host mutation protocol](host-mutation-protocol.md).

---

## Development

```bash
uv run --extra dev pytest -q
uv run --extra dev --extra mcp pytest -q tests/test_mcp_surface.py
python -m py_compile mnemos/simple_runtime.py mnemos/simple_mcp.py mnemos/mcp_server.py mnemos/cli.py
```
