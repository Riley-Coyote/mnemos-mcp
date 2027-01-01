"""Words as the full-text index sees them, and the one list of common words.

``engrams_fts`` uses FTS5's default ``unicode61`` tokenizer: a token is a run of
letters and digits, and anything else separates tokens. Queries were built from
whitespace-split words that also had to pass ``str.isalnum()``, which silently
dropped any word with punctuation attached: "alive?", "residents'", "house:",
"decline." — usually the last word of a sentence, and often the one that
mattered. Splitting the way the index splits keeps them.

Every place that turns text into the words that matter reads this module's one
list of common words: the search a cue seeds recall from, the links and lessons
made from shared words, how a note is scored against a query, the filters
recall and corrections apply, and identity's comparisons. There used to be
three lists (this one, the simple runtime's and identity's), and they
disagreed: "notes" and "mnemos" were noise to recall's filters but still seeded
its search, and "whatever" was noise to recall but a word to identity.

A word no list names can still be common in one store: a name, a project, a
year. ``word_shares`` measures it there, in the memories' words and lessons
(WP-R08c). On a copy of the live store "riley" is in 270 of the 464 live
memories of its scope (58%), "2026" in 239 (52%) and "real" in 158 (34%): the
words outside the lists over ``COMMON_SHARE``.
"""

from __future__ import annotations

import math
import re
import sqlite3
import unicodedata
from array import array
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from typing import Any

# The vowel signs and other marks of the scripts from Devanagari (Hindi) to
# Sinhala. They are neither letters nor digits, yet they stand inside words,
# which cutting at them left in pieces too short to count: "किताब" became "क",
# "त", "ब". A joiner (U+200C, U+200D) after one is inside the word too. The
# index cuts there as well, but it does the same to a quoted word, and looks
# for its pieces side by side. Thai, the next block, is left out: it puts no
# spaces between words, so there a whole sentence would become one word.
_SIGNS = "".join(
    chr(code) for code in range(0x0900, 0x0E00) if unicodedata.category(chr(code)).startswith("M")
)

# letters and digits; underscore separates, as it does for unicode61
_TOKEN = re.compile(rf"[^\W_]+(?:[{_SIGNS}][\u200c\u200d]?[^\W_]*)*")


def fts_words(text: str, min_len: int = 3) -> list[str]:
    """The words of ``text`` as FTS5 indexes them: in order, each once (ignoring
    case), at least ``min_len`` characters long. Safe to quote as FTS5 phrases."""
    seen: set[str] = set()
    words: list[str] = []
    for word in _TOKEN.findall(text or ""):
        key = word.lower()
        if len(word) >= min_len and key not in seen:
            seen.add(key)
            words.append(word)
    return words


def or_query(words: list[str]) -> str:
    """An FTS5 query matching any of ``words``, each quoted as a phrase."""
    return " OR ".join(f'"{w}"' for w in words)


# Words of four letters or more that say nothing about what a text is about.
# Shorter words are already too short to count. The second group was found
# winning belief themes on real stores: reporting verbs, connectives, numbers,
# the halves of contractions ("didn't" splits into "didn" and "t") and URL
# schemes. A word that can name a subject stays out, however often it comes up.
# The third group is the words about memory itself, which every note here
# shares: a note is not about "notes" or "memory" because it is one (the simple
# runtime's list). The fourth is what identity's list added: words that name
# nothing in a statement of who one is ("I exist", "my work").
_COMMON = frozenset("""
    about above after again against also although always another anything around away back been before
    being below between both came come could does doing done down during each even ever every from have
    having here into just keep kept know like made make many more most much must never next once only onto
    other ought over same should since some still such take than that their them then there these they
    thing things this those though through till together under until upon very want were what whatever
    when where whether which while will with within without would your yours
""".split() + """
    asked asks said says told wants
    actually already because currently either else exactly instead rather unless
    anyone everything none nothing someone theirs
    first second third three four five seven zero
    didn doesn http https
""".split() + """
    agent agents context continuity durable memories memory mnemos note notes
""".split() + """
    exist exists hers itself makes myself ours really section two way whom work
""".split())


# Words of three letters or fewer that say nothing about what a cue is after.
# Words this short never count as distinctive, so only a search made from a cue,
# and identity's comparison (which keeps two-letter words), need them.
_COMMON_SHORT = frozenset("""
    all and any are but can did don for get got had has her him his how its let nor not now off one our
    out own per say she the too via was who why yet you
""".split() + """
    a am an as at be by do he i if in is it me my no of on or so to up we
""".split())


def distinctive_terms(text: str) -> set[str]:
    """What a text is about, as a set: its words of four letters or more, lower-cased,
    without the common ones."""
    return {w.lower() for w in fts_words(text, min_len=4) if w.lower() not in _COMMON}


def is_common(word: str) -> bool:
    """Whether a word says nothing about what a text or a cue is about."""
    word = word.lower()
    return word in _COMMON or word in _COMMON_SHORT


def meaningful_words(text: str) -> set[str]:
    """The words that say what a text or a cue is about, as a set: its words of three
    letters or more, lower-cased, without the common ones."""
    return {w.lower() for w in fts_words(text) if not is_common(w)}


def search_words(cue: str) -> list[str]:
    """The words of a cue worth searching for, in order: its words as the index sees
    them, less the common ones. A cue made only of common words keeps them all, so
    there is always something to search for."""
    words = fts_words(cue)
    meaningful = [w for w in words if not is_common(w)]
    return meaningful or words


# A word held by more than this share of the live memories in a scope says
# little about which of them a cue is after: recall leaves it out of its words
# query, and the cue does not count it as a distinctive word shared with a
# message. Reciprocal rank fusion keeps only each list's order, not bm25's
# weight, so a words match on such a word counted as much as one on a rare
# word. On a copy of the live store, each of the five memories recall returned
# for "how does Riley like to be told about mistakes" matched by words on
# "Riley" alone (none holds "mistakes"; one was 18th by meaning), and the best
# words match was a note about a page footer's link. Left out, all five come
# by meaning. The cut is 25%, not lower: the 72 words between 8% and 25% of
# that scope ("polyphonic", "room", "sanctuary", "page") name the work itself.
# Cut at 8% (counting words alone), such words cost the cue 5 of the 20 lines
# that bore on the lab's development prompts and changed none of the lab's 29
# facts.
COMMON_SHARE = 0.25
# Below this many live memories in a scope no word is cut: a share of a handful
# of memories is noise (of 10 memories, a word 3 of them hold is over a
# quarter), and a small store has little for meaning to rank.
COMMON_MIN_MEMORIES = 100


def word_shares(
    store: Any,
    words: Iterable[str],
    *,
    agent_id: str,
    person_id: str,
    project_scope: str,
) -> dict[str, float]:
    """Each of ``words``' share of the live memories (active and dormant) in
    one scope, lower-cased: how many of them hold it, in their words as the
    full-text index matches it or in their lesson (what recall ranks beside
    their words, and the cue reads), each memory once, over how many there
    are. The index holds no lesson, so a word most lessons hold would
    otherwise count as rare.

    Counted once and kept until a memory's words change, whoever changes them
    (``EngramStore.live_memories``). Empty when the scope holds fewer than
    ``COMMON_MIN_MEMORIES`` live memories, or the index can't be read: then no
    word is common by its share. Reads only."""
    wanted = list(dict.fromkeys(word.lower() for word in words if word))
    if not wanted:
        return {}
    try:
        live = store.live_memories(
            agent_id=agent_id, person_id=person_id, project_scope=project_scope,
        )
        if len(live) < COMMON_MIN_MEMORIES:
            return {}
        return {word: live.count_holding(word) / len(live) for word in wanted}
    except (sqlite3.Error, AttributeError, TypeError):
        return {}


def common_words(
    store: Any,
    words: Iterable[str],
    *,
    agent_id: str,
    person_id: str,
    project_scope: str,
    share: float = COMMON_SHARE,
) -> set[str]:
    """Which of ``words`` (lower-cased) are in more than ``share`` of the live
    memories in the scope (``word_shares``). Below ``COMMON_MIN_MEMORIES``
    live memories, none is."""
    shares = word_shares(
        store, words, agent_id=agent_id, person_id=person_id, project_scope=project_scope,
    )
    return {word for word, part in shares.items() if part > share}


def overlap(a: set[str], b: set[str]) -> float:
    """How much of the smaller set the larger one shares (the overlap coefficient):
    saying the same thing at greater length still reads as the same thing."""
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


# A posting is one number: which text (its slot), and how often it holds the
# word, in the low bits. A text has far fewer than a million words.
_TIMES_BITS = 20
_TIMES = (1 << _TIMES_BITS) - 1
# Slots left by texts that changed or went are dropped once they are this
# share of the slots.
_STALE_SHARE = 0.25


class WordIndex:
    """Which of some texts hold a word, and how often: what bm25 needs
    (``rank_by_words``). A word is a run of letters and digits, ignoring
    case. A text can be replaced or dropped without reading the others again:
    its old slot is left behind, and never counted."""

    def __init__(self, texts: Mapping[str, str] | None = None) -> None:
        self._postings: dict[str, array[int]] = {}
        self._ids: list[str | None] = []
        self._lengths: list[int] = []
        self._slot_of: dict[str, int] = {}
        self.words = 0  # in all the texts together
        for item_id, text in (texts or {}).items():
            self.put(item_id, text)

    def __len__(self) -> int:
        return len(self._slot_of)

    def put(self, item_id: str, text: str) -> None:
        self.drop(item_id)
        slot = len(self._ids)
        counts = Counter([word.lower() for word in _TOKEN.findall(text or "")])
        for word, times in counts.items():
            postings = self._postings.get(word)
            if postings is None:
                postings = self._postings[word] = array("Q")
            postings.append(slot << _TIMES_BITS | min(times, _TIMES))
        length = sum(counts.values())
        self._ids.append(item_id)
        self._lengths.append(length)
        self._slot_of[item_id] = slot
        self.words += length

    def drop(self, item_id: str) -> None:
        slot = self._slot_of.pop(item_id, None)
        if slot is not None:
            self._ids[slot] = None
            self.words -= self._lengths[slot]

    @property
    def worn(self) -> bool:
        """Whether enough slots are stale that it should be built again."""
        return len(self._ids) - len(self._slot_of) > max(64, _STALE_SHARE * len(self._ids))

    def holding(self, word: str) -> list[tuple[str, int, int]]:
        """Each text that holds ``word`` (lower-cased): its id, how often it
        does, and how many words it has."""
        found = []
        for posting in self._postings.get(word, ()):
            slot = posting >> _TIMES_BITS
            item_id = self._ids[slot]
            if item_id is not None:
                found.append((item_id, posting & _TIMES, self._lengths[slot]))
        return found


# bm25's constants as FTS5 uses them.
_BM25_K1 = 1.2
_BM25_B = 0.75


def rank_by_words(
    cue: str, texts: Mapping[str, str], limit: int | None = None,
    *, terms: Iterable[str] | None = None, every_word_for: Collection[str] = (),
    index: WordIndex | None = None,
) -> list[tuple[str, float]]:
    """Rank ``texts`` (id to words) by the words of ``cue`` worth searching for,
    with bm25 as FTS5 computes it, over these texts alone.

    For what recall ranks beside the memories that has no full-text index of
    its own: handoffs, and the memories' lessons. The cue's words are
    ``search_words``, as the memories' search uses, or ``terms`` when given
    (what recall searched the memories for, common words left out; none, and
    nothing is ranked); a word counts ignoring case. The texts
    ``every_word_for`` names (the ones meaning can't find) are ranked by every
    one of ``search_words`` all the same, on the same scale. ``index`` is
    ``texts`` already split into words, when the caller keeps them so. Best
    first, each with its score (higher is better), a tie in the order of
    ``texts``. A text holding none of its words is left out.
    """
    searched = list(dict.fromkeys(
        word.lower() for word in (search_words(cue) if terms is None else terms)
    ))
    every = (
        list(dict.fromkeys(word.lower() for word in search_words(cue)))
        if every_word_for else searched
    )
    if not (searched or (every and every_word_for)) or not texts:
        return []
    if index is None:
        index = WordIndex(texts)
    average = index.words / len(index) or 1.0
    scores: dict[str, float] = {}
    for_all, for_some = set(every), set(searched)
    # Term by term, each text's own terms in their order: only the texts that
    # hold one are ever looked at.
    for term in dict.fromkeys([*every, *searched]):
        by_all, by_some = term in for_all, term in for_some
        holding = index.holding(term)
        rarity = math.log(1 + (len(index) - len(holding) + 0.5) / (len(holding) + 0.5))
        for item_id, times, words in holding:
            if not (by_all if item_id in every_word_for else by_some):
                continue
            length = 1 - _BM25_B + _BM25_B * words / average
            scores[item_id] = scores.get(item_id, 0.0) + (
                rarity * times * (_BM25_K1 + 1) / (times + _BM25_K1 * length)
            )
    place = {item_id: at for at, item_id in enumerate(texts)}
    scored = sorted(scores.items(), key=lambda item: (-item[1], place[item[0]]))
    return scored if limit is None else scored[:limit]
