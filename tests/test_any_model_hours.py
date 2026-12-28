"""Any model can have the quiet hours Mnemos runs, with no patching.

Until 2026-11-28 the runner refused a memory whose resident wasn't a Claude
model ("The quiet hours run Claude, and this memory is mostly X's."), so a
named mind on another maker's model (Rowan, on
ollama-cloud/deepseek-v4.1-flash-subscription through Claude Code) had to
patch Mnemos to have one. The hours still run through Claude Code, fenced by
its own flags; Claude Code reaches any model an Anthropic-compatible endpoint
serves. These tests use temporary homes and the fake claude only.
"""
import io
import json
import os
from pathlib import Path
import sys

import pytest

from mnemos.simple_runtime import MnemosRuntime
from mnemos.store.sqlite_store import EngramStore

SCOPE = {'agent_id': 'claude-code', 'person_id': 'user', 'project_scope': 'global'}
ROOT = Path(__file__).resolve().parents[1]
ROWAN_MODEL = 'ollama-cloud/deepseek-v4.1-flash-subscription'
KEY = 'sk-not-a-real-key-7f3a9c'


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    folder = tmp_path / 'home'
    (folder / '.mnemos').mkdir(parents=True)
    monkeypatch.setenv('HOME', str(folder))
    monkeypatch.setenv('MNEMOS_LIFE_MNEMOS_BIN', '/opt/fake/mnemos')
    monkeypatch.setenv('MNEMOS_CLAUDE_BIN', str(ROOT / 'tests/fake_claude.py'))
    monkeypatch.setenv('FAKE_CLAUDE_LOG', str(tmp_path / 'fake.json'))
    monkeypatch.setenv('FAKE_CLAUDE_SCENARIO', 'ok')
    monkeypatch.setenv('PATH', str(Path(sys.executable).parent) + os.pathsep + os.environ['PATH'])
    return folder


@pytest.fixture
def db(home):
    path = home / '.mnemos/claude-code.db'
    EngramStore(path).close()
    return path


def signed_work(db, model):
    runtime = MnemosRuntime(db_path=str(db), use_dedicated_model=False, **SCOPE)
    try:
        runtime.capture('The ferry timetable changed.', signed_as=model, impact='Read the new timetable.')
        runtime.handoff('Check the ferry timetable next session.', signed_as=model)
    finally:
        runtime.close()


def introduce(db, monkeypatch, model, name, session):
    """A session introducing itself, as mnemos_introduce records it."""
    monkeypatch.setenv('CLAUDE_CODE_SESSION_ID', session)
    runtime = MnemosRuntime(db_path=str(db), use_dedicated_model=False, **SCOPE)
    try:
        runtime.introduce(model, name)
    finally:
        runtime.close()
    monkeypatch.delenv('CLAUDE_CODE_SESSION_ID')


def rowan(db, monkeypatch):
    """A named mind on another maker's model, signing with its name."""
    introduce(db, monkeypatch, ROWAN_MODEL, 'Rowan', 'session-rowan-0001')
    signed_work(db, 'Rowan')


def run(db, kind='mine', **kwargs):
    from mnemos.life import run_hour
    return run_hour(kind, db_path=str(db), **SCOPE, **kwargs)


def log(tmp_path):
    return json.loads((tmp_path / 'fake.json').read_text())


def hour_folder(home, record):
    return home / '.mnemos/hours/claude-code' / record['id']


def user_settings(home, env):
    path = home / '.claude/settings.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        'env': env,
        'hooks': {'SessionStart': [{'hooks': [{'type': 'command', 'command': 'echo person-hook'}]}]},
        'permissions': {'allow': ['Bash(rm:*)']},
    }))
    return path


# ── 1. Never a refusal for a model's maker ──


def test_a_memory_of_another_makers_model_has_its_hour(db, tmp_path):
    signed_work(db, 'gpt-6-sol')

    record = run(db)

    assert record['status'] == 'done', record['reason']
    argv = log(tmp_path)['argv']
    assert argv[argv.index('--model') + 1] == 'gpt-6-sol'
    assert 'as' not in record


def test_a_named_mind_runs_on_the_model_it_introduced_itself_with_and_wakes_as_its_name(
        db, home, tmp_path, monkeypatch):
    from mnemos.authorship import model_line
    from mnemos.interface.context_packet import resident_model
    from mnemos.store.sqlite_store import ReadOnlyEngramStore
    rowan(db, monkeypatch)
    reader = ReadOnlyEngramStore(db)
    try:
        assert resident_model(reader, SCOPE) == 'Rowan'
    finally:
        reader.close()
    store = EngramStore(db)
    try:
        capture = store.agent_captures_since('2000', **SCOPE)[0]
        store.enqueue_reflection('belief', capture['id'], "Is the ferry Rowan's to plan?", **SCOPE,
                                 for_model=model_line('Rowan'))
        store.enqueue_reflection('belief', capture['id'], 'Is the ferry a deepseek question?', **SCOPE,
                                 for_model=model_line(ROWAN_MODEL))
    finally:
        store.close()

    record = run(db)

    assert record['status'] == 'done', record['reason']
    seen = log(tmp_path)
    argv = seen['argv']
    assert argv[argv.index('--model') + 1] == ROWAN_MODEL
    assert record['as'] == 'Rowan'
    # It wakes as itself (the SessionStart hook reads MNEMOS_AGENT_MODEL
    # first), and its memory server signs with its name.
    assert seen['env_agent_model'] == 'Rowan'
    mcp = json.loads((hour_folder(home, record) / 'mcp.json').read_text())
    assert mcp['mcpServers']['mnemos']['env']['MNEMOS_AGENT_MODEL'] == 'Rowan'
    # Its own questions are the ones a mind called Rowan is asked.
    prompt = (hour_folder(home, record) / 'prompt.md').read_text()
    assert "Is the ferry Rowan's to plan?" in prompt
    assert 'a deepseek question' not in prompt


def test_the_newest_introduction_under_the_name_decides_the_model(db, monkeypatch):
    from mnemos import life
    introduce(db, monkeypatch, 'ollama-cloud/deepseek-v3', 'rowan', 'session-rowan-0000')
    rowan(db, monkeypatch)  # a later session, on the newer model
    introduce(db, monkeypatch, 'Rowan', 'Rowan', 'session-rowan-0003')  # names no model

    assert life.hour_mind(db, SCOPE) == (ROWAN_MODEL, 'Rowan')

    # A colleague who introduced itself last, by another name, doesn't make
    # the resident's name a model id.
    introduce(db, monkeypatch, 'claude-opus-5-5', 'Cael', 'session-cael-00001')
    assert life.hour_mind(db, SCOPE) == (ROWAN_MODEL, 'Rowan')


def test_an_operators_signature_is_kept(db, tmp_path, monkeypatch):
    rowan(db, monkeypatch)
    monkeypatch.setenv('MNEMOS_AGENT_MODEL', 'rowan-by-the-operator')

    run(db)

    assert log(tmp_path)['env_agent_model'] == 'rowan-by-the-operator'


# ── 2. The person chooses the model ──


def test_the_person_chooses_the_hours_model_and_the_environment_wins(db, home, monkeypatch, capsys):
    from mnemos import life
    from mnemos.cli import main
    rowan(db, monkeypatch)
    config = home / '.mnemos/config.json'
    config.write_text(json.dumps({'life': {'minutes': {'mine': 40}}}))

    assert main(['hours', 'model', 'deepseek-v4.1-pro']) == 0
    assert 'deepseek-v4.1-pro' in capsys.readouterr().out
    assert 'model' not in json.loads(config.read_text())['life']

    assert main(['hours', 'model', 'deepseek-v4.1-pro', '--write']) == 0
    capsys.readouterr()
    assert json.loads(config.read_text())['life'] == {'minutes': {'mine': 40}, 'model': 'deepseek-v4.1-pro'}
    assert life.hour_mind(db, SCOPE) == ('deepseek-v4.1-pro', 'Rowan')

    monkeypatch.setenv('MNEMOS_HOUR_MODEL', 'claude-sonnet-5-5')
    assert life.hour_mind(db, SCOPE) == ('claude-sonnet-5-5', 'Rowan')
    monkeypatch.delenv('MNEMOS_HOUR_MODEL')

    assert main(['hours']) == 0
    assert 'deepseek-v4.1-pro' in capsys.readouterr().out

    assert main(['hours', 'model', 'auto', '--write']) == 0
    capsys.readouterr()
    assert json.loads(config.read_text())['life'] == {'minutes': {'mine': 40}}
    assert life.hour_mind(db, SCOPE) == (ROWAN_MODEL, 'Rowan')


def test_a_model_that_isnt_a_model_id_is_refused(home, capsys):
    from mnemos.cli import main

    assert main(['hours', 'model', 'not a model', '--write']) == 1
    assert "isn't a model id" in capsys.readouterr().err
    assert not (home / '.mnemos/config.json').exists()


def test_with_nothing_signed_the_hour_runs_the_model_claude_code_is_set_to(db, home):
    from mnemos import life
    user_settings(home, {'ANTHROPIC_MODEL': 'kimi-k3'})

    assert life.hour_mind(db, SCOPE) == ('kimi-k3', 'kimi-k3')


# ── 3. The hour reaches the person's model on its own ──


def test_the_endpoint_in_claude_codes_settings_reaches_the_hour_and_its_key_is_written_nowhere(
        db, home, tmp_path, monkeypatch):
    rowan(db, monkeypatch)
    user_settings(home, {
        'ANTHROPIC_BASE_URL': 'https://ollama.com', 'ANTHROPIC_AUTH_TOKEN': KEY,
        'API_TIMEOUT_MS': 600000, 'SOMETHING_ELSE': 'not carried',
    })

    record = run(db)

    assert record['status'] == 'done', record['reason']
    seen = log(tmp_path)
    assert seen['env_endpoint'] == {'ANTHROPIC_BASE_URL': 'https://ollama.com',
                                    'ANTHROPIC_AUTH_TOKEN': KEY, 'API_TIMEOUT_MS': '600000'}
    folder = hour_folder(home, record)
    for name in ('prompt.md', 'mcp.json', 'settings.json'):
        assert KEY not in (folder / name).read_text(), name
    assert 'person-hook' not in (folder / 'settings.json').read_text()
    assert KEY not in (home / '.mnemos/hours/claude-code/hours.jsonl').read_text()
    # The key is unset before every command the hour's shell runs.
    settings = json.loads((folder / 'settings.json').read_text())
    assert settings['sandbox']['credentials']['envVars'][:3] == [
        {'name': 'ANTHROPIC_AUTH_TOKEN', 'mode': 'deny'}, {'name': 'ANTHROPIC_API_KEY', 'mode': 'deny'},
        {'name': 'ANTHROPIC_CUSTOM_HEADERS', 'mode': 'deny'}]
    assert settings['sandbox']['allowUnsandboxedCommands'] is False


def test_the_hours_own_environment_comes_first_and_its_claude_login_is_read(db, home, tmp_path, monkeypatch):
    rowan(db, monkeypatch)
    user_settings(home, {'ANTHROPIC_BASE_URL': 'https://wrong.example', 'ANTHROPIC_MODEL': 'wrong'})
    login = tmp_path / 'claude-2'
    login.mkdir()
    (login / 'settings.json').write_text(json.dumps({'env': {
        'ANTHROPIC_BASE_URL': 'https://openrouter.ai/api', 'ANTHROPIC_API_KEY': KEY}}))
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'sk-from-the-environment')

    run(db, config_dir=str(login))

    assert log(tmp_path)['env_endpoint'] == {'ANTHROPIC_BASE_URL': 'https://openrouter.ai/api',
                                             'ANTHROPIC_API_KEY': 'sk-from-the-environment'}


def test_a_dry_run_says_what_runs_the_hour_and_never_the_key(db, home, monkeypatch):
    rowan(db, monkeypatch)
    user_settings(home, {'ANTHROPIC_BASE_URL': 'https://ollama.com/v1', 'ANTHROPIC_AUTH_TOKEN': KEY})
    out = io.StringIO()

    result = run(db, dry_run=True, out=out)

    printed = out.getvalue()
    assert f'Model: {ROWAN_MODEL}' in printed
    assert 'As: Rowan' in printed
    assert 'Through: the endpoint at ollama.com' in printed
    assert KEY not in printed
    assert (result['model'], result['as']) == (ROWAN_MODEL, 'Rowan')


# ── 4. Say what's missing when it fails ──


@pytest.mark.parametrize('model, endpoint, said', [
    ('gpt-6-sol', None, True),
    ('gpt-6-sol', 'https://openrouter.ai/api', False),
    ('claude-sonnet-5-5', None, False),
])
def test_a_failed_hour_says_the_model_needs_its_endpoint(db, home, monkeypatch, model, endpoint, said):
    from mnemos import life
    signed_work(db, model)
    monkeypatch.setenv('FAKE_CLAUDE_SCENARIO', 'crash')
    if endpoint:
        user_settings(home, {'ANTHROPIC_BASE_URL': endpoint})

    record = run(db)

    assert record['status'] == 'failed'
    assert record['reason'].startswith('claude exited with code 3')
    assert (life.UNREACHED in record['reason']) is said


# ── 5. Words that are true either way ──


def test_mnemos_hours_says_who_serves_the_hours(home, capsys):
    from mnemos.cli import main

    assert main(['hours']) == 0
    plan = capsys.readouterr().out
    assert 'on your Claude plan' in plan and 'goes to Anthropic' in plan

    user_settings(home, {'ANTHROPIC_BASE_URL': 'https://ollama.com:443/v1', 'ANTHROPIC_AUTH_TOKEN': KEY})
    assert main(['hours']) == 0
    via = capsys.readouterr().out
    assert 'through the endpoint your Claude Code uses (ollama.com)' in via
    assert 'whoever serves that model' in via
    assert 'Anthropic' not in via and KEY not in via

    assert main(['hours', '--json']) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['hours_via'] == 'ollama.com'


def test_the_first_sessions_words_follow_the_endpoint(db, home):
    from mnemos.simple_runtime import _claude_code_hours_walk

    plan = "\n".join(_claude_code_hours_walk('claude-code', db, before=False))
    assert 'on their Claude plan' in plan and 'goes to Anthropic' in plan
    user_settings(home, {'ANTHROPIC_BASE_URL': 'http://localhost:11434', 'ANTHROPIC_AUTH_TOKEN': KEY})
    told = "\n".join(_claude_code_hours_walk('claude-code', db, before=False))
    assert 'through the endpoint their Claude Code uses (localhost)' in told
    assert 'whoever serves that model' in told
    assert 'Anthropic' not in told and KEY not in told


ANTHROPIC_OWN = 'https://api.anthropic.com'


def test_anthropics_own_address_is_not_an_endpoint_of_the_persons_own(monkeypatch):
    """The Claude desktop app sets ANTHROPIC_BASE_URL to Anthropic's own API
    in its sessions. That is where Claude Code goes anyway: the hours still
    run on the person's Claude plan, so the words say so, and a model that
    isn't Claude's still gets the line saying it needs its endpoint."""
    from mnemos.life import UNREACHED, _unreached
    from mnemos.setup import state

    monkeypatch.setenv('ANTHROPIC_BASE_URL', ANTHROPIC_OWN)

    assert state.hours_via() == ''
    assert 'ANTHROPIC_BASE_URL' not in state.endpoint_env()
    assert 'Claude plan' in state.hours_cost(state.hours_via())
    assert _unreached('deepseek-v4.1-flash', {'ANTHROPIC_BASE_URL': ANTHROPIC_OWN}) == UNREACHED
    assert _unreached('claude-opus-5-5', {'ANTHROPIC_BASE_URL': ANTHROPIC_OWN}) == ''
    assert _unreached('deepseek-v4.1-flash', {'ANTHROPIC_BASE_URL': 'https://ollama.com'}) == ''


def test_anthropics_own_address_doesnt_hide_the_gateway_in_claude_codes_settings(
        db, home, tmp_path, monkeypatch):
    """Run from a desktop session, the environment names Anthropic's own API
    while the person's Claude Code settings name their gateway: the gateway
    is the one the hour reaches its model through, and the one it's named by."""
    from mnemos.setup import state

    rowan(db, monkeypatch)
    user_settings(home, {'ANTHROPIC_BASE_URL': 'https://ollama.com', 'ANTHROPIC_AUTH_TOKEN': KEY})
    monkeypatch.setenv('ANTHROPIC_BASE_URL', ANTHROPIC_OWN)

    assert state.hours_via() == 'ollama.com'
    record = run(db)

    assert record['status'] == 'done', record['reason']
    assert log(tmp_path)['env_endpoint']['ANTHROPIC_BASE_URL'] == 'https://ollama.com'


def test_a_named_minds_hours_are_given_the_questions_kept_for_its_model(tmp_path, monkeypatch):
    """Rowan signs with its name and runs on DeepSeek, so its hours read as
    Rowan. A question kept for the line Rowan runs on is Rowan's to answer in
    its own hour and its dream, as it is in its sessions: the hour hands the
    question list the store's given name (``authorship.declared_names``)."""
    import re
    from datetime import datetime, timedelta, timezone

    from mnemos.authorship import model_line
    from mnemos.life import _dream_material, _gather

    monkeypatch.delenv('MNEMOS_AGENT_MODEL', raising=False)
    path = tmp_path / 'rowan.db'
    rt = MnemosRuntime(db_path=str(path), use_dedicated_model=False, **SCOPE)
    try:
        rt._ensure_init()
        rt.introduce('deepseek-v4.1-flash', agent_name='Rowan')
        kept = rt.capture('The frost came early.', impact='Cover the beds by October.', signed_as='Rowan')
        target = re.search(r'Memory ID: (engram_\w+)', kept).group(1)
        rt._store.enqueue_reflection('belief', target, f'Is there a belief here? [evidence:{target}]',
                                     **SCOPE, for_model=model_line('deepseek-v4.1-flash'))
    finally:
        rt.close()
    since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()

    _handoffs, _captures, questions, _latest, _notes = _gather('mine', path, since, SCOPE, model='Rowan')
    assert [q['target_id'] for q in questions if q['kind'] == 'belief'] == [target]
    material = _dream_material(path, since, SCOPE, 'Rowan', [])
    assert [q['target_id'] for q in material['returning']] == [target]


def test_the_pages_settings_say_which_endpoint_the_hours_go_through(db, home, monkeypatch):
    """The page's Settings said the hours "use your Claude plan" whatever
    the hours reach their model through. Its quiet hours now carry the host of
    an endpoint of the person's own (``via``), "" on their Claude plan, and
    Anthropic's own API, which the desktop app names, is no endpoint."""
    from mnemos.companion.export import Exporter

    exporter = Exporter.for_scope(db_path=str(db), **{k: SCOPE[k] for k in ('agent_id', 'person_id', 'project_scope')})
    monkeypatch.setenv('ANTHROPIC_BASE_URL', ANTHROPIC_OWN)
    assert exporter.quiet_hours()['via'] == ''
    user_settings(home, {'ANTHROPIC_BASE_URL': 'https://ollama.com', 'ANTHROPIC_AUTH_TOKEN': KEY})
    quiet = exporter.quiet_hours()
    assert quiet['via'] == 'ollama.com'
    assert KEY not in json.dumps(quiet)
