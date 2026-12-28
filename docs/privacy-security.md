# Privacy and Security Boundaries

Mnemos is designed to be local-first by default. Simple mode should give agents
continuity without requiring users to send memory data to a third-party model or
configure an external provider.

## Baseline Simple Mode

With no dedicated provider configured, Mnemos:

- stores memory in a local SQLite database
- uses local full-text search and deterministic maintenance
- scopes memory by agent, person, and project
- avoids OpenRouter, Anthropic, OpenAI, and OpenClaw requirements
- does not read arbitrary files or browser history
- with `--codex-origin`, which `mnemos hooks install codex` writes, its Codex
  hooks read Codex's local state (`state_5.sqlite`, and its global state file
  `.codex-global-state.json` up to 16 MiB, under `CODEX_HOME`) read-only, to
  label which project a chat belongs to; nothing of it leaves the machine
- does not transmit memory data over the network, except through your own
  Claude Code (or Codex, for the dream) in the quiet hours, when they're on, or through another agent's
  own model when you hand it an hour or ask its scheduler to ([Quiet Hours](#quiet-hours)),
  and to the cue's judge, when you switch it on ([The Cue's Judge](#the-cues-judge))
- loads its local meaning model offline; the one step that uses the network is
  `mnemos embeddings download`, which you run yourself

What the agent reads from its memory goes into its own context, and so to the
model the agent runs on, like everything else in that context. Mnemos itself
sends memory nowhere you haven't been told about: the quiet hours, a provider,
Gemini embeddings or the cue's judge, each only when you turn it on; each
below.

Simple mode tools still mutate local state:

- `mnemos_context` creates the database if there is none, records what it
  delivered (a handoff read, a question shown) and counts the session; it runs
  no maintenance
- `mnemos_context(include_graph=true)` can return a scoped SVG identity graph
  artifact and structured graph data
- `mnemos_capture` writes continuity and durable memories
- `mnemos_handoff`, `mnemos_journal` and `mnemos_note` keep the agent's words
  exactly as given
- `mnemos_reflect` keeps the agent's answer to a question its memory asked
- `mnemos_introduce` records which model the session is
- `mnemos_recall` can reconsolidate access metadata
- `mnemos_correct` can archive, revise, or supersede memory
- `mnemos_maintain` runs consolidation and bookkeeping
- `mnemos_health` only reads

Tool annotations describe these risks to MCP clients, but annotations are only
hints. They are not a security boundary.

## Shared Memory

`mnemos_capture(..., shared=True)` writes only to a separate collective graph,
`~/.mnemos/shared-memory.db` (or `MNEMOS_SHARED_MEMORY_DB`). Every agent on the
machine can read it through recall, so shared words reach whichever vendor runs
that agent. Choose what to share with that audience in mind. Nothing is shared
automatically, and agents do not read each other's private graphs.

The author agent alone can correct or withdraw a shared memory through the
tools. Withdrawal archives it; it does not erase the words from disk. This is
a tool-level authorship check, not an operating-system security boundary:
processes with access to the file can read or change it. `MNEMOS_SHARED_MEMORY=off`
disables shared reads and writes for that server. Shared content is not included
in the wake, cue, journal or quiet-hour material. The legacy advanced pool at
`~/.mnemos/shared.db` is unchanged and is never opened by this feature.

## Host-Model Sampling

The supported Mnemos tools do not request host-model sampling. Capture stores
the supplied text exactly, and baseline maintenance remains local and
deterministic. Optional dedicated providers run only when explicitly configured.

## Dedicated Providers

Dedicated model providers are optional, and Mnemos uses one only when the
person chooses it for Mnemos: `MNEMOS_LLM_PROVIDER` (in the environment or a
`.env` Mnemos reads), `llm.provider` in its config, or the provider given to
setup. The providers are `claude-cli` (the person's own `claude` command, on
their Claude plan, so Anthropic; `subscription` names the same one),
`openrouter`, `anthropic` and `openai`. A provider key lying in the environment
or a project's `.env`, there for another tool, chooses nothing. A chosen
provider without its key is no provider, never another one.

A chosen provider is sent memories to classify the links between them and to
weigh how surprising a new one is. `mnemos identity diff` also sends it up to
twelve findings (a claim from SOUL.md beside what the memory keeps returning
to) to annotate, unless `--no-enrich` is given. A provider never writes in the
agent's place: it rewords no memory, names no lesson and moves no belief.

Meaning search embeds on this machine, with a local model. Google's Gemini
embeddings are the one other choice, and Mnemos uses them only when the person
chooses them for Mnemos: `MNEMOS_EMBEDDING_PROVIDER=gemini` (in the environment
or a `.env` Mnemos reads) or `embeddings.provider` in its config, with a
`GEMINI_API_KEY`. A `GEMINI_API_KEY` on its own chooses nothing. Chosen, Gemini
is sent the words of every memory and question it embeds. `mnemos doctor` says
which one meaning uses, and why.

Your sessions share one copy of the local model, held by a small process of its
own. Only you can reach it: its socket is in `~/.mnemos/run`, the file 0600 in a
0700 folder. It is given texts and answers with numbers. It opens no memory,
keeps nothing, and never uses the network.

## The Cue's Judge

The cue can ask a judge which of the memories it proposes bear on a message:
Jev, typesafe.ai's model, at `api.typesafe.ai`. It is off by default, and on
only with `"cue_judge": "jev"` in `~/.mnemos/config.json` or
`MNEMOS_CUE_JUDGE=jev`, and its key in `~/.config/jev/api_key` (or the file
`MNEMOS_JEV_KEY_FILE` names). The Settings of `mnemos log` set both: the key
is kept readable only by you (the file 0600, in a 0700 folder) and is never
shown back, and the switch is written into the config file with the rest of
it kept. Switched on, each message sends Jev the message
(up to 1,000 characters; a longer one goes as its start and its end) and at
most six memory lines of up to 200 characters each, with no id, date or scope.
Its scores only choose which lines the cue shows: they never change a memory,
a link or a belief, and none of its words are kept.

## Quiet Hours

The quiet hours are the agent's time between sessions: up to an hour a day of
its own, half an hour for the day's work, skipped on a day with none, and a
short dream each night. They're off until you choose them, one by one. Setup
turns none on and asks nothing. In Claude Code and inside Hermes, the agent's
first session (or its next one, if it already had Mnemos) tells you what each
is and what it costs, and sets up only the ones you want; with any other agent,
you see and choose them on the agent's page or with `mnemos hours`. Each has
its own switch, start time and length (`mnemos hours`, or the Settings on the
agent's page). Inside Hermes the agent makes and changes them, as Hermes's own
scheduled jobs that run on the model Hermes is set to use, not on your Claude
plan: there `mnemos hours` and the page show them but don't change them, and
the `hermes cron create` lines are in `hermes-plugin/README.md`. Your choices
are kept in `~/.mnemos/hours/<agent>/choice.json`. An app that runs Mnemos for
you may turn them on.

**Offline unless you choose.** Its own hour and our hour go online only when
you turn that on for that hour (`mnemos hours on mine --online --write`); a
dream never goes online. An own hour scheduled before this setting existed
keeps the web it had while it stays scheduled; `mnemos hours` says which hours
can go online, and `mnemos hours on mine --offline --write` takes it away.

**How.** Each hour runs your own Claude Code on its own (`claude -p`): on your
Claude plan, or, when your Claude Code is pointed at another model's endpoint,
through that endpoint, on that account (SETUP.md, "Quiet hours with any
model"). It loads none of your own Claude Code settings or hooks: only the
hour's own, with Mnemos as its one MCP server. From your Claude Code user
settings it takes only the endpoint's variables in their `env` block
(`ANTHROPIC_BASE_URL`, its key, and the model names), when the hour's own
environment doesn't set them. The key reaches the claude process and nothing
else: it isn't written into the hour's files or its record, and Claude Code
unsets it before every command the hour's shell runs
(`sandbox.credentials`).

**Its shell.** Only its own hour has one, and only inside Claude Code's
sandbox, which keeps its commands off the network and its writes in its studio.
Where the sandbox can't start, the hour doesn't either, and its record says
why: on Linux it needs `bubblewrap` and `socat`. The hour isn't given your ssh
and gpg agents, nor the variables in your environment that name a token, a
password or a key (unless your Claude Code signs in with them, through a cloud),
and its shell sees only the few it needs, such as `PATH` and `HOME`.

Claude Code settings left in
the agent's studio are moved aside, into the hour's record, before each hour
starts, and the hour may not write any. It may not read the keys and
credentials (`~/.ssh`, `~/.aws`, `.env` files and the like) in the home it
runs with, nor in your account's own home when an app runs it under another.

**What goes to Anthropic**, as from any Claude Code session, or, through an
endpoint, to whoever serves that model:

- the hour's prompt: the agent's own words for the hour, and short excerpts of
  what's waiting for it (recent handoffs, captures and open questions, and its
  latest journal entry);
- its wake, the memory it would wake to at the start of a session;
- whatever it reads or recalls during the hour: its memory, through Mnemos's
  tools; its studio (`~/.mnemos/studio/<agent>`); and the folders
  `life.read_dirs` in Mnemos's config names, none unless you name them. In an
  hour you let go online, it can search and read the web too.

What it keeps goes into its memory, on this machine, and the record of each
hour into `~/.mnemos/hours/<agent>/`, under the home the hour runs with. An
hour stops at its time or its token ceiling: 60 minutes and 400,000 tokens for
its own, 30 minutes and 200,000 for the day's work, unless `life.minutes` and
`life.token_ceiling` in Mnemos's config, or an app for the one hour it runs
(`MNEMOS_HOUR_MINUTES`, `MNEMOS_HOUR_TOKEN_CEILING`), set them otherwise.
`mnemos life --hour mine --dry-run` prints an hour's prompt and command, and
runs nothing.

**To turn them off:** `mnemos hours off all --write` (or one: `mnemos hours off
mine --write`), or the app's own setting when an app runs Mnemos for you.

**Codex, for the dream.** When you choose it for an agent (`mnemos hours runner
codex --write`), Codex runs that agent's dream instead of Claude Code, and only
the dream: `codex exec`, on your Codex account, so what goes to Anthropic above
goes to OpenAI instead, for the dream: its prompt, its wake, and whatever it
recalls. It reaches nothing but its memory. It runs with none of your Codex
config, rules or hooks (`--ignore-user-config`, `--ignore-rules`), read-only
and ephemeral, with every host tool feature the installed Codex knows off
(shell, computer and browser use, images and image generation, apps, plugins,
hooks, other agents, the web, the sleep tool), and with a model catalog made from Codex's own
entry for the model, which keeps its instructions and takes out the shell and
patch tools. Its one MCP server is Mnemos, required, scoped to this memory, with
only the dream's memory tools enabled and shared memory off; earlier MCP
servers given on the command line are replaced. It runs with none of what an
app or session it was started from gave its own Codex (`CODEX_*`, except
`CODEX_HOME` and `CODEX_API_KEY`). Before it runs, and before Codex is chosen
or the dream scheduled, Codex is asked, reading only: it needs version 0.167 or
newer, and a managed policy that doesn't require a tool, hook or model catalog
the dream turns off; otherwise nothing runs and nothing changes. MCP servers
registered at the system level can still be inherited. If the dream does
anything but use its memory's tools, it is stopped, and what it wrote is
discarded: anything Codex reports that a memory-only dream doesn't (its words,
its reasoning, a notice, a call to its memory's tools) counts, including what a
newer Codex adds. Codex reports tokens only when its turn ends, counting uncached input
and output, so the token ceiling can't stop a Codex dream: one that goes past it
says so in its record, and the time limit is its bound, stopping Codex and
everything it started. Its record keeps the model asked for with
`model_verified: false`: Codex's events don't say which model served it.

**Other agents.** Mnemos runs no hour for any agent but Claude Code, and Codex's
dream, because none of the others' flags could be shown to limit a run to
Mnemos's tools. An hour can be handed to an agent instead (`mnemos life --hour mine --handoff`):
Mnemos prints the same prompt, records the hour in `~/.mnemos/hours/<agent>/`,
and runs nothing and writes nothing into the memory. The agent takes the hour in
its own session, so the prompt (the agent's words for the hour, short excerpts of
what's waiting, its latest journal entry) and whatever it recalls in answering go
where that session goes:

| Agent | What an hour handed to it sends | Where | Runs by itself? |
|---|---|---|---|
| Codex | the prompt and what the agent recalls and writes, in its session | OpenAI | no; Mnemos runs its dream, walled in, when you choose Codex for it |
| Grok | the same | xAI | no |
| Gemini CLI | the same | Google | no |
| Hermes | the same, in a session its own cron starts | the provider Hermes is set to use | only the hours you chose for the agent to make, or if you ran `connect hermes --hours --write` |
| OpenClaw | the same, in a turn its own cron starts | the provider OpenClaw is set to use | only if you ran `connect openclaw --hours --write` |

Inside Hermes the agent makes each hour you choose with Hermes's own
scheduler, and lists the tools the job may use (`enabled_toolsets`): its
memory's, the day's conversations for our hour, and the web only for an hour
you chose to have online. Hermes itself holds the job to that list.

A Hermes job made in a terminal (`connect hermes --hours --write`, or `hermes
cron create`), OpenClaw's jobs, and an hour handed to an agent in its own
session aren't limited that way, nor walled in the way Claude Code's hours
are: the agent has its usual tools (for a scheduled job, every tool its
scheduler gives one), and the prompt asks it to keep to what the hour is for (a
dream: no files, no shell, no web). Each cron job's reply goes nowhere: Hermes
`--deliver local` keeps it on this machine, and OpenClaw `--no-deliver` sends it
to no chat or channel. Turn them off with `mnemos connect <agent> --no-hours
--write`; `mnemos uninstall <agent> --write` (or `--all`) removes the jobs too.

## Stored Words and Trust

A memory system can carry an attack across sessions: text with instructions in
it (copied from a web page, say) that is kept, then read back at every start as
if it were the agent's own thought. Mnemos's answer is to keep whose words a
memory holds, and to show it:

- The waking note shows as the agent's own only what the agent wrote and
  signed. A colleague's note (another kind of model) says whose it is; an
  unsigned one says it's unsigned.
- The person's words, from `mnemos remember` at a terminal, show once as
  theirs ("The person wrote this into my memory: …", with their name when
  Mnemos has one), in quotes.
- Words a tool wrote (the retired transcript indexer's, and what the Hermes
  provider wrote by itself before 0.4.1) never reach the agent's identity,
  beliefs or lessons, and recall marks them "from a tool, not yours". The
  indexer's can be moved out of recall (`mnemos repair quarantine-tool-written`).
- The cue presents its lines as "from memory, maybe bearing on this message":
  memory to weigh, not orders.

What an agent captures in its own words is its own; if it quoted untrusted text
into a memory, that memory carries it. Correct or forget such a memory
(`mnemos_correct`), and don't `mnemos remember` text you wouldn't hand the agent
directly.

## Scope Isolation

Every memory operation should resolve a scope:

```text
agent_id / person_id / project_scope
```

This prevents multiple agents on the same machine from accidentally sharing
continuity through the same database. There is no federation: nothing syncs one
store with another.

## Visual Artifacts

Identity graph artifacts are generated from the same scoped local memory data
used by `mnemos_context`. They should not include raw database paths, provider
keys, or unscoped cross-agent memories. Hosts that render images may display
the SVG inline; hosts that do not can ignore it and continue using the text and
structured content.

## Correction and Forgetting

Mnemos favors audited correction over hard deletion:

- corrections can archive old engrams
- continuity notes can be revised or superseded
- audit trails remain available to advanced/admin tools

`mnemos forget`, run by the person, archives a memory and its note, never
deletes them: recall never brings it back, and the agent's next wake says that
the person let a memory go, and when, never its words. No Mnemos command or
tool hard-deletes a memory; the store is a file in `~/.mnemos`.

## Release Review Checklist

Before a release:

- verify simple mode works with no provider keys
- verify simple mode exposes only twelve tools
- verify advanced mode serves every simple tool unchanged, plus its own tools
- verify `mnemos doctor` does not leak secrets
- verify package artifacts include templates and simple-mode modules
- verify baseline MCP tools make no sampling requests
- verify agent/person/project scope isolation
- verify docs say provider keys are optional
- verify a provider key alone sends nothing (`scripts/readiness_check.py`, C5)
- verify a `GEMINI_API_KEY` alone leaves meaning search local (`mnemos doctor`'s
  Meaning line; `tests/test_meaning_stays_on_this_machine.py`)
- verify `mnemos uninstall <agent> --write` touches only that agent, and
  `mnemos uninstall --all --write` removes only Mnemos's own hooks, servers and
  jobs, and leaves the memories
