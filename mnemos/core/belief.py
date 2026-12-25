"""
Beliefs: stable convictions that form from repeated memory patterns.

Ported from Anima's beliefs.py and enhanced with:
- Supporting engram IDs (evidence trail)
- Trigger engram on revisions (what caused the change)
- Confidence never reaches 1.0 (epistemic humility)
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone

import ulid as _ulid_mod

def _gen_ulid() -> str:
    if hasattr(_ulid_mod, 'new'):
        return str(_ulid_mod.new())
    from ulid import ULID
    return str(ULID())


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# What a revision's reason begins with when the agent found the belief still true.
HELD_AGAIN = "reaffirmed by the agent: "

# In the first revision of a belief one version of a model formed on reading
# another's (``Belief.answered``): the belief it answers, and whether it holds
# the same thing (``from``) or sees it differently (``unlike``).
_ANSWERS = re.compile(r"\[(from|unlike):(belief_[A-Za-z0-9]+)\]")
_TAKEN_UP, _DIFFERS, _REWRITTEN = "taken up", "seen differently", "rewritten"


@dataclass
class BeliefRevision:
    """A record of how a belief changed."""

    timestamp: str = field(default_factory=_now_iso)
    old_confidence: float = 0.0
    new_confidence: float = 0.0
    reason: str = ""
    trigger_engram_id: str | None = None

    def to_dict(self) -> dict:
        return {
            "timestamp": self.timestamp,
            "old_confidence": self.old_confidence,
            "new_confidence": self.new_confidence,
            "reason": self.reason,
            "trigger_engram_id": self.trigger_engram_id,
        }

    @classmethod
    def from_dict(cls, d: dict) -> BeliefRevision:
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


@dataclass
class Belief:
    """A stable conviction formed from repeated memory patterns.

    Confidence never reaches 1.0 — epistemic humility is built in. It
    changes only by the agent's own verdict, never by a model's reading.
    """

    id: str = field(default_factory=lambda: f"belief_{_gen_ulid()}")
    agent_id: str = "default"

    content: str = ""
    """The belief statement."""

    confidence: float = 0.3
    """0.0-0.99. New beliefs start tentative. Never reaches 1.0."""

    domain: str = "general"
    """Category: technical, social, self, project, etc."""

    created_at: str = field(default_factory=_now_iso)
    last_revised: str = field(default_factory=_now_iso)
    last_challenged: str = field(default_factory=_now_iso)

    revision_history: list[BeliefRevision] = field(default_factory=list)
    superseded_by: str | None = None

    supporting_engram_ids: list[str] = field(default_factory=list)
    """Engrams that provide evidence for this belief."""

    source: str = ""
    """Who authored this belief: 'agent' (stated by the agent via
    mnemos_reflect), 'seed' (onboarding), 'model' (a configured provider), or
    '' (unknown — the honest state of a belief written before provenance
    existed). Only the correction path uses it: an agent may downweight or
    supersede a belief it authored, but must not be able to erase a seed or
    model belief by mistake."""

    author_model: str = ""
    """The model that formed or adopted this belief (a clean model id), or "" when unknown."""

    author_session: str = ""
    """The harness session it was formed or adopted in, or ""."""

    def revise(
        self,
        new_confidence: float,
        reason: str,
        trigger_engram_id: str | None = None,
    ) -> None:
        """Update confidence with full audit trail."""
        revision = BeliefRevision(
            old_confidence=self.confidence,
            new_confidence=min(0.99, max(0.0, new_confidence)),
            reason=reason,
            trigger_engram_id=trigger_engram_id,
        )
        self.revision_history.append(revision)
        self.confidence = revision.new_confidence
        self.last_revised = _now_iso()

    def answered(
        self, words: str, *, author_model: str, author_session: str = "", whose: str = "",
        differs: bool = False,
    ) -> Belief:
        """What another version of the model makes of this belief: a new one, in
        that version's own ``words``, holding the same thing or, when it
        ``differs``, what it sees instead. It starts at 0.4 as any belief formed
        does, and this one is left exactly as it is. The new one rests on the
        same memories, from the next one round: the first is the memory a "still
        true?" question is asked about, and only one waits on a memory at a time."""
        rests_on = list(self.supporting_engram_ids)
        mine = Belief(
            agent_id=self.agent_id, content=words, confidence=0.4, domain=self.domain,
            supporting_engram_ids=rests_on[1:] + rests_on[:1],
            source="agent", author_model=author_model, author_session=author_session,
        )
        whose = whose or "another version"
        mine._answers(self.id, differs,
                      f"{_DIFFERS if differs else _TAKEN_UP} from {whose}'s belief, in its own words")
        return mine

    def replaces(self, earlier: Belief) -> None:
        """Go on answering what ``earlier``, which this one is written in place
        of, answered (``answered``); nothing when it answered none."""
        target, differs = earlier.answers
        if target:
            self._answers(target, differs, f"{_REWRITTEN} by the agent")

    def _answers(self, target: str, differs: bool, reason: str) -> None:
        self.revision_history.append(BeliefRevision(
            old_confidence=0.0, new_confidence=self.confidence,
            reason=f"{reason} [{'unlike' if differs else 'from'}:{target}]",
        ))

    @property
    def answers(self) -> tuple[str, bool]:
        """The id of another version's belief this one was formed on reading,
        and whether it sees that differently; ``("", False)`` for any other."""
        return answered_in(revision.reason for revision in self.revision_history)

    @property
    def last_held(self) -> tuple[str, str]:
        """When the agent last found this belief still true, and its words for
        it; ``("", "")`` when it hasn't been asked again yet."""
        for revision in reversed(self.revision_history):
            reason = str(revision.reason or "")
            if reason.startswith(HELD_AGAIN):
                return revision.timestamp, reason[len(HELD_AGAIN):].strip()
        return "", ""

    def challenge(self) -> None:
        """Mark as challenged (resets stagnation timer)."""
        self.last_challenged = _now_iso()

    def supersede(self, new_belief_id: str) -> None:
        """Mark this belief as superseded by a new one."""
        self.superseded_by = new_belief_id

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "agent_id": self.agent_id,
            "content": self.content,
            "confidence": self.confidence,
            "domain": self.domain,
            "created_at": self.created_at,
            "last_revised": self.last_revised,
            "last_challenged": self.last_challenged,
            "revision_history": json.dumps(
                [r.to_dict() for r in self.revision_history]
            ),
            "superseded_by": self.superseded_by,
            "supporting_engram_ids": json.dumps(self.supporting_engram_ids),
            "source": self.source,
            "author_model": self.author_model,
            "author_session": self.author_session,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Belief:
        revisions = d.get("revision_history", "[]")
        if isinstance(revisions, str):
            revisions = json.loads(revisions)

        supporting = d.get("supporting_engram_ids", "[]")
        if isinstance(supporting, str):
            supporting = json.loads(supporting)

        return cls(
            id=d["id"],
            agent_id=d.get("agent_id", "default"),
            content=d.get("content", ""),
            confidence=d.get("confidence", 0.3),
            domain=d.get("domain", "general"),
            created_at=d.get("created_at", _now_iso()),
            last_revised=d.get("last_revised", _now_iso()),
            last_challenged=d.get("last_challenged", _now_iso()),
            revision_history=[BeliefRevision.from_dict(r) for r in revisions],
            superseded_by=d.get("superseded_by"),
            supporting_engram_ids=supporting,
            source=d.get("source", "") or "",
            author_model=d.get("author_model", "") or "",
            author_session=d.get("author_session", "") or "",
        )


def answered_in(reasons: Iterable[str]) -> tuple[str, bool]:
    """What a belief answers (``Belief.answers``), from its revisions' reasons.
    Only the revision that began it says so (``began``): the agent's own words
    in a later one never do, whatever they quote."""
    for reason in reasons:
        reason = str(reason or "")
        if began(reason):
            how, target = _ANSWERS.search(reason).groups()
            return target, how == "unlike"
    return "", False


def began(reason: str) -> str:
    """How a belief that answers another version's began, when this is the
    revision that says so: ``taken up``, ``seen differently`` or ``rewritten``.
    ``""`` for every other revision, which is a change of mind."""
    reason = str(reason or "")
    if not _ANSWERS.search(reason):
        return ""
    return next((how for how in (_TAKEN_UP, _DIFFERS, _REWRITTEN) if reason.startswith(how)), "")


def side_by_side(
    answers: Mapping[str, tuple[str, bool]], replaced_by: Callable[[str], str],
) -> dict[str, list[tuple[str, bool]]]:
    """Which beliefs stand beside each other, where versions of a model answer
    each other's: for a belief's id, those that answer it and the one it
    answers, each with whether the two see it differently.

    ``answers`` has every belief held now, with what it answers
    (``Belief.answers``). One answered and since rewritten is found as it is now
    (``replaced_by`` gives what took a belief's place, or ``""``); one retired
    has nothing beside it any more."""
    pairs: dict[str, list[tuple[str, bool]]] = {}
    for belief_id, (target, differs) in answers.items():
        passed: set[str] = set()
        while target and target not in answers and target not in passed:
            passed.add(target)
            target = replaced_by(target)
        if target in answers:
            pairs.setdefault(target, []).append((belief_id, differs))
            pairs.setdefault(belief_id, []).append((target, differs))
    return pairs
