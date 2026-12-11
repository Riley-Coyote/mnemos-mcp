"""Your earlier versions are you, whoever made your model.

A model line is one mind across its versions. It used to be so only for
Claude ids: every other id was its own line, version and all, so a GPT or
DeepSeek mind that upgraded (``gpt-5`` to ``gpt-5.1``) read its own earlier
memories as a colleague's, its page labelled them so, and its resident could
split in two. The server (``authorship.model_line``) and the page
(``modelLine`` in ``companion/page/shared/words.js``) read lines by one rule,
and both are held to the same table here.
"""

from __future__ import annotations

import base64
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from mnemos.authorship import model_line, same_mind
from mnemos.companion.export import Exporter
from mnemos.interface.context_packet import build_context_packet, resident_model
from mnemos.simple_runtime import MnemosRuntime

WORDS_JS = Path(__file__).resolve().parents[1] / "mnemos" / "companion" / "page" / "shared" / "words.js"

# Every id and the line it is, the server's and the page's.
LINES = {
    # Claude ids, exactly as before
    "claude-opus-5-5": "opus",
    "claude-opus-5-5[1m]": "opus",
    "claude-opus-6": "opus",
    "anthropic/claude-opus-4.5": "opus",
    "us.anthropic.claude-opus-5-5-v1:0": "opus",
    "claude-opus-4-1@20250805": "opus",
    "claude-3-5-sonnet-20241022": "sonnet",
    "claude-3-7-sonnet-latest": "sonnet",
    "claude-haiku-4-5-20251001": "haiku",
    "claude-2.1": "claude-2-1",
    # every other maker: versions merge, products and tiers stay apart
    "gpt-5": "gpt",
    "gpt-5.1": "gpt",
    "GPT-5": "gpt",
    "openrouter/openai/gpt-5:free": "gpt",
    "gpt-5-mini": "gpt-mini",
    "gpt-4o": "gpt-4o",
    "gpt-oss:120b": "gpt-oss",
    "o1": "o",
    "o3": "o",
    "o4-mini": "o-mini",
    "deepseek-v4.1-flash": "deepseek-flash",
    "ollama-cloud/deepseek-v4.1-flash-subscription": "deepseek-flash",
    "deepseek-v3": "deepseek",
    "deepseek-v3.1": "deepseek",
    "deepseek-chat": "deepseek",
    "deepseek-r1": "deepseek-r",
    "deepseek-r1:latest": "deepseek-r",
    "kimi-k2": "kimi-k",
    "kimi-k1.5": "kimi-k",
    "moonshotai/kimi-k2-instruct": "kimi-k",
    "gemini-2.5-pro": "gemini-pro",
    "gemini-2.5-pro-preview-05-06": "gemini-pro",
    "gemini-2.5-flash": "gemini-flash",
    "glm-4.5": "glm",
    "glm-4.6": "glm",
    "glm-4.5-air": "glm-air",
    "qwen3": "qwen",
    "qwen3-coder": "qwen-coder",
    "qwen3-coder:30b": "qwen-coder",
    "qwen3-coder:480b": "qwen-coder",
    "qwen2.5-coder-32b-instruct": "qwen-coder",
    "qwen3-30b-a3b": "qwen",
    "llama3.3": "llama",
    "meta-llama/Llama-3.3-70B-Instruct": "llama",
    "mixtral-8x7b": "mixtral",
    "grok-4": "grok",
    "grok-3-mini": "grok-mini",
    "mistral-large-2411": "mistral-large",
    # a name a person gave a mind is its own line
    "Rowan": "rowan",
    "Cael": "cael",
    # not an id at all
    "": "",
    "<synthetic>": "",
    "grok 4": "",
}

SAME = [
    ("deepseek-v4.1-flash", "ollama-cloud/deepseek-v4.1-flash-subscription"),
    ("gpt-5", "gpt-5.1"),
    ("glm-4.5", "glm-4.6"),
    ("qwen3-coder:30b", "qwen3-coder:480b"),
    ("kimi-k2", "kimi-k1.5"),
    ("o1", "o3"),
    ("llama3.3", "meta-llama/Llama-3.3-70B-Instruct"),
    ("claude-opus-5-5", "claude-opus-6"),
]
APART = [
    ("gpt-5-mini", "gpt-5"),
    ("gpt-4o", "gpt-5"),
    ("gemini-2.5-pro", "gemini-2.5-flash"),
    ("qwen3-coder", "qwen3"),
    ("deepseek-r1", "deepseek-v3"),
    ("o3", "o4-mini"),
    ("Rowan", "Cael"),
    ("Rowan", "gpt-5"),
    ("claude-opus-5-5", "claude-sonnet-5-5"),
]


@pytest.mark.parametrize("model, line", sorted(LINES.items()))
def test_the_servers_line(model, line):
    assert model_line(model) == line


@pytest.mark.parametrize("a, b", SAME)
def test_versions_are_one_mind(a, b):
    assert same_mind(a, b)


@pytest.mark.parametrize("a, b", APART)
def test_products_and_names_are_minds_of_their_own(a, b):
    assert not same_mind(a, b)


def _page(script: str) -> object:
    """What ``script`` prints, run under node with the page's words.js as
    ``w``."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    source = WORDS_JS.read_text(encoding="utf-8")
    program = (
        "globalThis.location = { search: '' };\n"  # the page reads its address as it loads
        "const w = await import('data:text/javascript;base64,"
        + base64.b64encode(source.encode()).decode()
        + "');\n" + script
    )
    done = subprocess.run(
        [node, "--input-type=module", "-e", program],
        capture_output=True, text=True, timeout=30,
    )
    assert done.returncode == 0, done.stderr[-1000:]
    return json.loads(done.stdout)


def test_the_page_reads_every_line_as_the_server_does():
    ids = json.dumps(sorted(LINES))
    page = _page(f"console.log(JSON.stringify(Object.fromEntries({ids}.map((m) => [m, w.modelLine(m)]))));")
    assert page == {model: model_line(model) for model in LINES}
    pairs = json.dumps(SAME + APART)
    same = _page(f"console.log(JSON.stringify({pairs}.map(([a, b]) => w.sameModel(a, b))));")
    assert same == [True] * len(SAME) + [False] * len(APART)


def test_the_page_signs_an_earlier_version_as_the_minds_own():
    """A GPT mind now on gpt-5.1 wrote some memories as gpt-5: they are its
    own, not a colleague's; a gpt-5-mini memory is a colleague's."""
    who = json.dumps({"model": "gpt-5.1", "agentName": "", "name": "gpt-5.1"})
    signed = _page(
        f"const who = {who};"
        "console.log(JSON.stringify(['gpt-5', 'gpt-5-mini'].map((m) => w.signedBy({model: m}, who))));"
    )
    assert signed == ["signed gpt-5.1", "written by gpt-5-mini, a colleague"]


# ── What reads lines ──

SCOPE = {"agent_id": "nova", "person_id": "riley", "project_scope": "demo"}


@pytest.fixture
def runtime(tmp_path):
    rt = MnemosRuntime(db_path=str(tmp_path / "memory.db"), use_dedicated_model=False, **SCOPE)
    rt._ensure_init()
    yield rt
    rt.close()


def _note(rt, model, text):
    rt._store.write_hypomnema_entry(
        text, **SCOPE, source="observed", entry_kind="continuity",
        authored_by="agent", author_id="nova", author_model=model,
    )


def test_an_upgraded_gpt_mind_is_still_the_resident_and_wakes_as_itself(runtime):
    """Two notes as gpt-5, one as gpt-5.1, two as Sonnet: the GPT line wrote
    most of it, and gpt-5.1 wakes in it as itself, not as a guest of a memory
    split between its versions."""
    for model, text in (("gpt-5", "one"), ("gpt-5", "two"), ("gpt-5.1", "three"),
                        ("claude-sonnet-5-5", "four"), ("claude-sonnet-5-5", "five")):
        _note(runtime, model, f"A note, {text}.")
    assert resident_model(runtime._store, SCOPE) == "gpt-5.1"
    packet = build_context_packet(runtime._store, **SCOPE, mark_surfaced=False, reader_model="gpt-5.1")
    assert packet["voice"] == "self"


def test_a_question_kept_for_an_old_version_line_reaches_the_upgraded_mind(runtime):
    """A question an older Mnemos kept for ``gpt-5`` (then a line of its own)
    is for gpt-5.1 too, which can answer it; gpt-5-mini can't."""
    target = runtime.capture("The ferry runs late on Sundays.", impact="Check the day first.",
                             signed_as="gpt-5")
    target = target.split("Memory ID: ")[1].split()[0]
    runtime._store.enqueue_reflection(
        "belief", target, f"Is there a belief here? [evidence:{target}]", **SCOPE, for_model="gpt-5")
    def asked(reader):
        return [q["for_model"] for q in runtime._store.pending_reflections(**SCOPE, reader_model=reader)
                if q["kind"] == "belief"]

    assert asked("gpt-5.1") == ["gpt-5"]
    assert asked("gpt-5-mini") == []
    assert runtime.reflect(target, "x", verdict="hold", signed_as="gpt-5-mini") == (
        "This question is for gpt-5, not you. Nothing was changed.")
    assert runtime.reflect(target, "Sundays run late.", verdict="hold", signed_as="gpt-5.1").startswith(
        "Belief recorded")


def test_a_name_given_by_an_older_version_still_names_the_mind_on_its_page(runtime):
    """An older Mnemos kept the line that gave a name whole (``gpt-5``); the
    mind, upgraded to gpt-5.1, is still called by it on its page."""
    runtime.introduce("gpt-5.1")
    runtime._set_meta("agent_name", "Rowan")
    runtime._set_meta("agent_name_model", "gpt-5")
    who = Exporter.for_scope(db_path=str(runtime.db_path), **SCOPE).export()[0]["identity"]
    assert (who["name"], who["agentName"], who["model"]) == ("Rowan", "Rowan", "gpt-5.1")
