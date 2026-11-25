"""What the models must return: vision (pass 0), scan (pass 1) and labels (pass 2).

Enum-like fields accept harmless variations ("Personal Experience", "personal-experience")
and are normalised before they are checked; anything else is a validation error, which gets
one repair call. SCHEMA_VERSION is part of every cache key: change it whenever a schema or a
prompt changes what a label means.
"""

from __future__ import annotations

import re
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

SCHEMA_VERSION = 1


def _norm(value):
    if isinstance(value, str):
        return re.sub(r"[\s\-]+", "_", value.strip().lower())
    return value


def _none_if_empty(value):
    if isinstance(value, str) and value.strip().lower() in ("", "null", "none", "n/a", "unknown"):
        return None
    return value


# ---- pass 0: vision ----------------------------------------------------------------------------

class ImageItem(BaseModel):
    name: str
    type: Literal["product", "ingredient", "brand", "other"] = "other"
    dose: Optional[str] = None
    price: Optional[str] = None
    tier: Optional[str] = None
    note: Optional[str] = None

    _n = field_validator("type", mode="before")(lambda cls, v: _norm(v) if _norm(v) in (
        "product", "ingredient", "brand", "other") else "other")
    _e = field_validator("dose", "price", "tier", "note", mode="before")(
        lambda cls, v: _none_if_empty(v))


class ImageDescription(BaseModel):
    position: int
    shows: str
    text_transcribed: str = ""
    items: list[ImageItem] = Field(default_factory=list)
    uncertain: Optional[str] = None

    _e = field_validator("uncertain", mode="before")(lambda cls, v: _none_if_empty(v))
    _t = field_validator("text_transcribed", mode="before")(lambda cls, v: v or "")


class VisionResult(BaseModel):
    images: list[ImageDescription]


# ---- pass 1: scan ------------------------------------------------------------------------------

ENTITY_TYPES = ("product", "stack", "ingredient", "brand", "approach", "condition", "other")


class Entity(BaseModel):
    eid: str
    name: str
    type: str = "other"
    aliases: list[str] = Field(default_factory=list)

    _t = field_validator("type", mode="before")(
        lambda cls, v: _norm(v) if _norm(v) in ENTITY_TYPES else "other")


class Found(BaseModel):
    present: bool = False
    approx_comments: int = 0
    approx_count: Optional[int] = None
    example_cids: list[str] = Field(default_factory=list)


class FoundSet(BaseModel):
    stance_debate: Found = Field(default_factory=Found)
    outcome_reports: Found = Field(default_factory=Found)
    condition_linked: Found = Field(default_factory=Found)
    argument_threads: Found = Field(default_factory=Found)
    open_questions: Found = Field(default_factory=Found)


class Option(BaseModel):
    id: str
    title: str
    why: str
    evidence_cids: list[str] = Field(min_length=1)


class ScanResult(BaseModel):
    post_summary: str
    post_main_claim: str
    entities: list[Entity] = Field(default_factory=list)
    found: FoundSet = Field(default_factory=FoundSet)
    options: list[Option] = Field(min_length=2)
    clarifying_question: str
    default_option: str

    @field_validator("options", mode="after")
    @classmethod
    def _at_most_five(cls, options):
        return options[:5]


# ---- pass 2: labels ----------------------------------------------------------------------------

RELEVANCE = ("on_topic", "tangent", "noise")
EVIDENCE = ("personal_experience", "secondhand", "cites_study", "opinion", "question", "joke")
POSITIONS = ("for", "against", "mixed", "neutral")
OUTCOMES = ("benefited", "no_benefit", "mixed", "adverse", "not_tried", "none")
ROLES = ("reason_it_worked", "reason_it_failed", "background")
RELATIONS = ("agrees", "disputes", "corrects", "adds_info", "asks", "none")


class Stance(BaseModel):
    eid: str
    position: Literal["for", "against", "mixed", "neutral"]
    _p = field_validator("position", mode="before")(lambda cls, v: _norm(v))


class Outcome(BaseModel):
    type: Literal["benefited", "no_benefit", "mixed", "adverse", "not_tried", "none"] = "none"
    eid: Optional[str] = None
    reason: Optional[str] = None
    duration: Optional[str] = None
    _t = field_validator("type", mode="before")(lambda cls, v: _norm(v) or "none")
    _e = field_validator("eid", "reason", "duration", mode="before")(
        lambda cls, v: _none_if_empty(v))


class Condition(BaseModel):
    name: str
    role: Literal["reason_it_worked", "reason_it_failed", "background"] = "background"
    _r = field_validator("role", mode="before")(lambda cls, v: _norm(v) or "background")


class ReplyRelation(BaseModel):
    to: Optional[str] = None
    type: Literal["agrees", "disputes", "corrects", "adds_info", "asks", "none"] = "none"
    _t = field_validator("type", mode="before")(lambda cls, v: _norm(v) or "none")
    _e = field_validator("to", mode="before")(lambda cls, v: _none_if_empty(v))


class NewEntity(BaseModel):
    name: str
    type: str = "other"
    _t = field_validator("type", mode="before")(
        lambda cls, v: _norm(v) if _norm(v) in ENTITY_TYPES else "other")


class Label(BaseModel):
    cid: str
    relevance: Literal["on_topic", "tangent", "noise"]
    evidence_type: Literal["personal_experience", "secondhand", "cites_study", "opinion",
                           "question", "joke"]
    claim: str
    stances: list[Stance] = Field(default_factory=list)
    outcome: Outcome = Field(default_factory=Outcome)
    conditions: list[Condition] = Field(default_factory=list)
    reply_relation: ReplyRelation = Field(default_factory=ReplyRelation)
    sentiment: int = Field(0, ge=-2, le=2)
    quote: Optional[str] = None
    new_entities: list[NewEntity] = Field(default_factory=list)

    _r = field_validator("relevance", "evidence_type", mode="before")(lambda cls, v: _norm(v))
    _q = field_validator("quote", mode="before")(lambda cls, v: _none_if_empty(v))

    @field_validator("cid", mode="before")
    @classmethod
    def _cid(cls, value):
        return str(value).strip().lower() if value is not None else value

    @field_validator("sentiment", mode="before")
    @classmethod
    def _sentiment(cls, value):
        if isinstance(value, str):
            value = value.strip().replace("+", "")
        try:
            return max(-2, min(2, round(float(value))))
        except (TypeError, ValueError):
            return value

    @field_validator("outcome", "reply_relation", mode="before")
    @classmethod
    def _null_object(cls, value):
        return {} if value is None else value


class LabelBatch(BaseModel):
    labels: list[Label]


# ---- pass 3: synthesize --------------------------------------------------------------------------

class BestFit(BaseModel):
    eid: str
    why: str
    support_cids: list[str] = Field(default_factory=list)
    against_cids: list[str] = Field(default_factory=list)
    confidence: Literal["low", "medium", "high"] = "low"
    confidence_reason: str = ""
    _c = field_validator("confidence", mode="before")(lambda cls, v: _norm(v) or "low")


class AnswerPart(BaseModel):
    summary: str
    best_fit_for_situation: list[BestFit] = Field(default_factory=list)
    what_would_change_this: str = ""
    caveats: list[str] = Field(default_factory=list)


class ReasonCluster(BaseModel):
    eid: str
    outcome: Literal["benefited", "no_benefit", "mixed", "adverse"]
    label: str
    cids: list[str]
    _o = field_validator("outcome", mode="before")(lambda cls, v: _norm(v))


class Side(BaseModel):
    position: str
    cids: list[str]


class ArgumentNote(BaseModel):
    root_cid: str
    topic: str
    sides: list[Side] = Field(default_factory=list)
    resolved: Literal["no", "one_side_conceded", "unclear"] = "unclear"
    _r = field_validator("resolved", mode="before")(lambda cls, v: _norm(v) or "unclear")


class SynthesisResult(BaseModel):
    topic_kind: Literal["health", "money", "legal", "other"] = "other"
    answer: AnswerPart
    reason_clusters: list[ReasonCluster] = Field(default_factory=list)
    arguments: list[ArgumentNote] = Field(default_factory=list)
    _t = field_validator("topic_kind", mode="before")(
        lambda cls, v: _norm(v) if _norm(v) in ("health", "money", "legal") else "other")
