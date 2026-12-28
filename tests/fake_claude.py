#!/usr/bin/env python3
"""The quiet-hour runner's fake process; never invokes Claude or MCP."""
import json
import os
from pathlib import Path
import sys
import time

# The runner launches from the studio, so find the repository explicitly.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mnemos.store.sqlite_store import EngramStore

argv = sys.argv[1:]
scenario = os.environ.get('FAKE_CLAUDE_SCENARIO', 'ok')
if scenario == 'early_exit':
    os.close(0)
    Path(os.environ['FAKE_CLAUDE_LOG']).write_text(json.dumps({'argv': argv}))
    print("error: unknown option '--restricted'", file=sys.stderr, flush=True)
    sys.exit(2)
prompt = sys.stdin.read()
Path(os.environ['FAKE_CLAUDE_LOG']).write_text(json.dumps({
    'argv': argv, 'stdin': prompt,
    'env_hour': os.environ.get('MNEMOS_HOUR_ID'),
    'env_config': os.environ.get('CLAUDE_CONFIG_DIR'),
    'env_agent_model': os.environ.get('MNEMOS_AGENT_MODEL'),
    # The endpoint the hour reaches its model through (mnemos/life.py,
    # ENDPOINT_ENV), as this process was given it.
    'env_endpoint': {name: value for name, value in os.environ.items()
                     if name.startswith('ANTHROPIC_') or name == 'API_TIMEOUT_MS'},
    'env_names': sorted(os.environ),
    # Where it started, and the Claude Code settings it would have found
    # there as the project's (--setting-sources project).
    'cwd': os.getcwd(),
    'project_settings': sorted(
        name for name in ('settings.json', 'settings.local.json')
        if os.path.lexists(os.path.join('.claude', name))
    ),
}))
mcp = json.loads(Path(argv[argv.index('--mcp-config') + 1]).read_text())
args = mcp['mcpServers']['mnemos']['args']
path = args[args.index('--db-path') + 1]
model = argv[argv.index('--model') + 1] if '--model' in argv else 'claude-opus-5-5'
# The name the harness reports the model by: a gateway's can be its own.
reported = os.environ.get('FAKE_CLAUDE_REPORTS') or model
usage = {'input_tokens': 10, 'cache_creation_input_tokens': 100,
         'output_tokens': 5, 'cache_read_input_tokens': 50}


def emit(event):
    print(json.dumps(event), flush=True)


def entry():
    store = EngramStore(path)
    try:
        store.write_journal_entry(
            "an hour's entry", agent_id='claude-code', person_id='user',
            project_scope='global', written='between_sessions', model_id=model,
            hour_id=os.environ['MNEMOS_HOUR_ID'],
        )
    finally:
        store.close()


def assistant(seen=reported, used=usage):
    emit({'type': 'assistant', 'message': {'id': 'm1', 'model': seen, 'usage': used}})


if scenario == 'no_sandbox':
    # Claude Code 2.1.352 on Linux without socat, asked to stop rather than run
    # its commands unsandboxed (sandbox.failIfUnavailable), as GitHub's Linux
    # machine recorded it: the reason on stderr, and a result with no words.
    missing = ('sandbox required but unavailable: sandbox is enabled but dependencies are missing: '
               'socat not installed · install missing tools (e.g. apt install bubblewrap socat) or see '
               'https://code.claude.com/docs/en/sandboxing')
    print('Error: ' + missing, file=sys.stderr, flush=True)
    emit({'type': 'result', 'subtype': 'error_during_execution', 'is_error': True, 'num_turns': 0,
          'usage': {'input_tokens': 0, 'output_tokens': 0},
          'errors': [missing.capitalize() + '. Set sandbox.failIfUnavailable=false to allow unsandboxed execution.'],
          'startup_failure_reason': 'sandbox_required_unavailable'})
    sys.exit(1)
if scenario == 'crash':
    print('boom', file=sys.stderr, flush=True)
    sys.exit(3)
if scenario == 'wrong_model_init':
    entry()
    emit({'type': 'system', 'subtype': 'init', 'model': 'claude-sonnet-5-5'})
    time.sleep(30)
else:
    emit({'type': 'system', 'subtype': 'init', 'model': reported})
    if scenario == 'ok':
        entry()
        assistant()
        assistant()
        emit({'type': 'result', 'is_error': False, 'session_id': 'fake-session', 'usage': usage})
    elif scenario == 'writes_live':
        path = os.environ['FAKE_LIVE_DB']
        entry()
        emit({'type': 'result', 'is_error': False, 'session_id': 'fake-session', 'usage': usage})
        sys.exit(0)
    elif scenario == 'wrong_model_mid':
        entry()
        assistant('claude-sonnet-5-5')
        time.sleep(30)
    elif scenario == 'tokens':
        assistant(used={'input_tokens': 0, 'cache_creation_input_tokens': 0, 'output_tokens': 1000})
        time.sleep(30)
    elif scenario == 'dupes':
        for _ in range(5):
            assistant(used={'output_tokens': 100})
        emit({'type': 'result', 'is_error': False})
    elif scenario == 'sleep':
        time.sleep(30)
    elif scenario == 'synthetic':
        entry()
        emit({'type': 'assistant', 'message': {
            'id': 's1', 'model': '<synthetic>',
            'usage': {key: 0 for key in usage},
            'content': [{'type': 'text', 'text': "You've hit your session limit · resets 12:20am"}],
        }})
        emit({'type': 'result', 'is_error': False})
    elif scenario == 'dream_answers':
        # A dream answers the first question it was given, by the id the
        # prompt shows it in brackets, as mnemos_reflect would record it.
        import re
        target = re.search(r'\[(engram_[0-9A-Z]+)\]', prompt).group(1)
        store = EngramStore(path)
        try:
            with store.transaction() as conn:
                conn.execute("UPDATE reflection_queue SET answered_at = '2026-10-28T08:00:00+00:00', "
                             "answer = 'It taught me to look.' WHERE target_id = ? AND answered_at IS NULL",
                             (target,))
        finally:
            store.close()
        assistant()
        emit({'type': 'result', 'is_error': False, 'session_id': 'fake-session', 'usage': usage})
    elif scenario == 'web':
        # An hour that searched twice and read three pages; one message comes
        # twice in the stream, as a message's blocks can.
        def calls(message_id, *blocks):
            emit({'type': 'assistant', 'message': {
                'id': message_id, 'model': model, 'usage': usage, 'content': list(blocks)}})

        def use(call, name, **given):
            return {'type': 'tool_use', 'id': call, 'name': name, 'input': given}

        calls('w1', {'type': 'text', 'text': 'Looking.'}, use('t1', 'WebSearch', query='tide tables Lisbon'))
        calls('w2', use('t2', 'WebFetch', url='https://example.org/tides', prompt='When is high tide?'))
        calls('w2', use('t2', 'WebFetch', url='https://example.org/tides', prompt='When is high tide?'))
        calls('w3', use('t3', 'Read', file_path='notes.md'),
              use('t4', 'WebSearch', query='moon phase November 2026'))
        calls('w4', use('t5', 'WebFetch', url='https://example.org/moon'),
              use('t6', 'WebFetch', url='https://example.net/' + 'x' * 400))
        entry()
        emit({'type': 'result', 'is_error': False, 'session_id': 'fake-session', 'usage': usage})
    elif scenario == 'garbage':
        emit({'type': 'assistant', 'message': {}})
        emit({'type': 'assistant'})
        emit({'type': 'result', 'is_error': False})
