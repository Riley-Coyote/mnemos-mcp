"""Words in Hindi and its neighbours are searched whole.

Their vowel signs stand inside a word and are neither letters nor digits, so
"किताब" (book) was cut into "क", "त", "ब". Pieces that short never count: a
question in Hindi had almost nothing left to search for, and nearly every
message was too short for the cue.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from mnemos.cue import CUE_MIN_WORDS
from mnemos.simple_runtime import MnemosRuntime, cue_memories
from mnemos.store.fts import fts_words, meaningful_words, rank_by_words
from mnemos.store.sqlite_store import ReadOnlyEngramStore

# "On Monday the river water rose, and the old bridge was closed.", "The
# library keeps old books on the second floor.", "For dinner we cooked lentils
# and rice at home."
BRIDGE = "सोमवार को नदी का पानी बढ़ गया, और पुराना पुल बंद कर दिया गया।"
BOOKS = "पुस्तकालय में पुरानी किताबें दूसरी मंज़िल पर रखी जाती हैं।"
DINNER = "रात के खाने में हमने घर पर दाल और चावल पकाए।"
# "Which floor are the library's old books on?"
WHERE_ARE_THE_BOOKS = "पुस्तकालय की पुरानी किताबें किस मंज़िल पर हैं?"


@pytest.mark.parametrize("text, words", [
    ("हिन्दी की किताबें", ["हिन्दी", "किताबें"]),
    ("বাংলা ভাষা", ["বাংলা", "ভাষা"]),
    ("தமிழ் மொழி", ["தமிழ்", "மொழி"]),
    ("తెలుగు భాష", ["తెలుగు", "భాష"]),
    # Sinhala spells "śrī" with a joiner (U+200D) after a sign.
    ("\u0dc1\u0dca\u200d\u0dbb\u0dd3 ලංකා", ["\u0dc1\u0dca\u200d\u0dbb\u0dd3", "ලංකා"]),
])
def test_a_vowel_sign_stays_in_its_word(text, words):
    assert fts_words(text) == words


def test_the_full_stop_of_hindi_still_ends_a_word():
    assert fts_words("पुरानी किताब।") == ["पुरानी", "किताब"]


def test_other_scripts_are_split_as_before():
    # Thai puts no spaces between words: kept whole, a sentence would be one word.
    assert fts_words("ที่นี่ภาษาไทย") == ["ภาษาไทย"]
    assert fts_words("العربيّة") == ["العربي"]
    assert fts_words("don't e-mail 2026-09-24") == ["don", "mail", "2026"]


def _in_another_process(home, code: str, *args: str) -> str:
    result = subprocess.run(
        [sys.executable, "-c", code, *args], capture_output=True, text=True, encoding="utf-8",
        timeout=120, env={
            **os.environ, "HOME": str(home), "USERPROFILE": str(home), "PYTHONUTF8": "1",
            "MNEMOS_DISABLE_DOTENV": "1", "PYTHONPATH": os.pathsep.join(sys.path),
        },
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_question_in_hindi_finds_the_memory_kept_by_another_process(tmp_path):
    _in_another_process(tmp_path, (
        "import json, sys; from mnemos.simple_runtime import MnemosRuntime; rt = MnemosRuntime(); "
        "print(json.dumps([rt.capture(words) for words in sys.argv[1:]])); rt.close()"
    ), BRIDGE, BOOKS, DINNER)
    said = _in_another_process(tmp_path, (
        "import json, sys; from mnemos.simple_runtime import MnemosRuntime; rt = MnemosRuntime(); "
        "print(json.dumps(rt.recall(sys.argv[1]))); rt.close()"
    ), WHERE_ARE_THE_BOOKS)
    assert BOOKS in said
    assert "[words: पुस्तकालय, पुरानी, किताबें]" in said
    assert DINNER not in said


def test_the_cue_answers_a_message_in_hindi(tmp_path):
    db = tmp_path / "memory.db"
    scope = {"agent_id": "nova", "person_id": "riley", "project_scope": "demo"}
    runtime = MnemosRuntime(db_path=db, **scope)
    for words in (BRIDGE, BOOKS, DINNER):
        runtime.capture(words)
    runtime.close()

    assert len(meaningful_words(WHERE_ARE_THE_BOOKS)) >= CUE_MIN_WORDS
    store = ReadOnlyEngramStore(db)
    try:
        lines = cue_memories(store, None, WHERE_ARE_THE_BOOKS, **scope)
    finally:
        store.close()
    assert [BOOKS in line["text"] for line in lines] == [True]


def test_a_lesson_and_a_note_in_hindi_are_ranked_by_their_words(tmp_path):
    texts = {"bridge": BRIDGE, "books": BOOKS, "dinner": DINNER}
    assert rank_by_words(WHERE_ARE_THE_BOOKS, texts)[0][0] == "books"

    runtime = MnemosRuntime(db_path=tmp_path / "memory.db")
    for words in (BOOKS, BRIDGE, DINNER):
        runtime.capture(words)
    notes = runtime._store.search_hypomnema(
        WHERE_ARE_THE_BOOKS, agent_id=runtime.scope.agent_id,
        person_id=runtime.scope.person_id, project_scope=runtime.scope.project_scope,
    )
    runtime.close()
    assert notes[0]["content"] == BOOKS
