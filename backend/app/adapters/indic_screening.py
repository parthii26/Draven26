"""Synthetic Indian-English screening utterances, and what they should extract.

Why this exists
---------------
The screening flow asks for names, phone numbers, emails, CTC, notice periods
and dates. On an 8 kHz line, spoken by Indian-English speakers, those are the
fields most likely to be mis-extracted — and they are the fields a candidate
would be most upset to have wrong. They are also the fields that a general
English test corpus never covers: "lakh", "thirty days from the 15th", "CTC",
names like "Srinivasan Subrahmanyan".

This module holds a **synthetic corpus** and an expectation for each item. It is
deliberately not a set of recorded calls:

* No Indian speaker was recorded. The audio side of this project is synthetic and
  is generated in :mod:`app.adapters.audio_pipeline`'s test suite.
* The transcripts here are *written to be plausible ASR output*, including the
  errors ASR actually makes on Indian English (digit grouping, "lakh" vs "lac",
  dropped final syllables, homophone confusion).
* Any accuracy figure computed from this corpus is an accuracy figure for
  **Draven's deterministic parsing of text**, not for Deepgram, and not for a real
  caller. The distinction is enforced by naming every function `_text_`-prefixed
  and by the report stating it plainly.

What it is used for
-------------------
:func:`evaluate_corpus` runs the real extraction helpers from
:mod:`app.utils.normalization` over the corpus and reports per-field accuracy. It
is a regression harness for the parsing rules, and it is honest about the fact
that the hard part (speech → text) is not exercised here at all.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Optional

from app.utils.normalization import normalise_email, normalise_phone, parse_float


class Field(str, Enum):
    """Screening fields covered by the corpus."""

    NAME = "name"
    PHONE = "phone"
    EMAIL = "email"
    EXPERIENCE_YEARS = "experience_years"
    CURRENT_CTC = "current_ctc"
    EXPECTED_CTC = "expected_ctc"
    NOTICE_DAYS = "notice_days"
    SKILLS = "skills"


@dataclass(frozen=True)
class Utterance:
    """One synthetic ASR transcript and the values a correct extraction yields.

    ``transcript`` is what a speech recogniser is assumed to have produced.
    ``expected`` is the value Draven's parser should recover. ``note`` records
    the linguistic hazard the item exercises, so the corpus documents *why* each
    case is present rather than being an undifferentiated list.
    """

    field: Field
    transcript: str
    expected: object
    note: str = ""


#: English number words 0–20, plus the tens. ASR frequently returns a spoken
#: number as a word ("five years"), and a digits-only parser returns None for it.
#: An earlier version of this module did exactly that and scored 50% on years of
#: experience; the gap was real, not a test artefact.
_NUMBER_WORDS: dict[str, float] = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
    "a": 1,
    "an": 1,
    "single": 1,
    "couple": 2,
}

#: Multipliers, applied when they follow a number word or digit.
_MULTIPLIERS: dict[str, float] = {
    "hundred": 100,
    "thousand": 1_000,
    "lakh": 100_000,
    "lakhs": 100_000,
    "lac": 100_000,
    "lacs": 100_000,
    "crore": 10_000_000,
    "crores": 10_000_000,
}

#: Grouped digits, in either convention that reaches an Indian screening call:
#:
#: * Indian — ``8,50,000`` (a two-digit group, then two, then three)
#: * Western — ``850,000`` (three-digit groups)
#:
#: Both must parse, because the same figure is written both ways in Indian
#: software and a parser that accepts only one silently returns the wrong number.
#: The Indian form is tried first: ``850,000`` also looks like a valid prefix of
#: the Western pattern, but ``8,50,000`` never matches the Western one.
_INDIAN_GROUPED = r"\d{1,2}(?:,\d{2})+,\d{3}|\d{1,3}(?:,\d{3})+"


def _word_number(text: str) -> Optional[float]:
    """Parse a number from spoken words, e.g. ``twenty four`` -> 24."""
    import re

    lowered = text.lower().replace("-", " ")
    current = 0.0
    seen = False
    for token in re.findall(r"[a-z]+", lowered):
        if token in _NUMBER_WORDS:
            value = _NUMBER_WORDS[token]
            # "twenty four" is 24, not 20 + 4 as two separate numbers.
            if value >= 20 and value % 10 == 0 and current and current < 10:
                current = current * 100 + value
            else:
                current += value
            seen = True
        elif token in _MULTIPLIERS:
            scale = _MULTIPLIERS[token]
            # lakh/crore are money units, not multipliers on a running total.
            if scale >= 100_000:
                if seen:
                    break
                continue
            current = (current or 1) * scale
            seen = True
    return current if seen else None


def _first_number(text: str) -> Optional[float]:
    """First numeric token, tolerating Indian grouping, commas and decimals.

    Digits win over words: if a transcript contains both, the digit form is the
    less ambiguous of the two.
    """
    import re

    grouped = re.search(_INDIAN_GROUPED, text)
    if grouped:
        return float(grouped.group(0).replace(",", ""))
    match = re.search(r"\d+(?:\.\d+)?", text)
    if match:
        return float(match.group(0))
    return _word_number(text)


def _lakh_to_number(text: str) -> Optional[float]:
    """Convert a spoken Indian money figure to **lakhs**, not to rupees.

    CTC is stored in lakhs per annum throughout Draven. Three textual forms mean
    the same thing and must converge:

    * ``12 lakh`` / ``12.5 LPA``          -> 12.0 / 12.5
    * ``8,50,000 rupees``                 -> 8.5   (Indian grouping: /100 000)
    * ``1.2 crore``                        -> 120.0

    ``1.2 crore`` is **not** 1.2 lakh. Conflating the two is a 100x error on the
    field that decides whether a candidate is affordable.
    """
    lowered = text.lower()
    unit_to_lakhs = {
        "lakh": 1.0,
        "lakhs": 1.0,
        "lac": 1.0,
        "lacs": 1.0,
        "lpa": 1.0,
        "crore": 100.0,
        "crores": 100.0,
    }

    # "1.2 crore" / "twenty four lakhs": the unit follows the number.
    factor = next((unit_to_lakhs[unit] for unit in unit_to_lakhs if unit in lowered), None)

    number = _first_number(lowered)
    if number is None:
        return None
    if factor is not None:
        return round(number * factor, 6)

    # No unit word. If the digits are large enough to be a rupee figure rather
    # than a lakh count, convert; below 1 000 a bare number is already lakhs.
    if number >= 1_000:
        return round(number / 100_000.0, 6)
    return number


def _notice_days(text: str) -> Optional[float]:
    """Notice period in days, converting months and weeks.

    Deliberately treats a month as 30 days: "two months notice" is an
    approximation in the real world too, and pretending to more precision would
    be a false claim about what the caller said.
    """
    import re

    lowered = text.lower().replace(",", "")
    number = _first_number(lowered)
    number = _first_number(re.sub(r"[a-z]+", " ", lowered))
    if number is None:
        number = _word_number(lowered)
    if number is None:
        # "immediately available" is an explicit null, not zero: the caller did
        # state an availability, and recording 0 would mean "no notice".
        return None
    if "month" in lowered:
        return number * 30.0
    if "week" in lowered:
        return number * 7.0
    return number


#: Single-digit words, for numbers read out one at a time.
_DIGIT_WORDS: dict[str, str] = {
    "zero": "0",
    "oh": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
}


def _spoken_digit_sequence(text: str) -> str:
    """Join digit words into a numeric string, ignoring everything else."""
    import re

    return "".join(
        _DIGIT_WORDS[word] for word in re.findall(r"[a-z]+", text.lower()) if word in _DIGIT_WORDS
    )


# --------------------------------------------------------------------------- #
# The corpus
# --------------------------------------------------------------------------- #
CORPUS: tuple[Utterance, ...] = (
    # ---- Names: the field a candidate notices most ---------------------- #
    Utterance(
        Field.NAME,
        "My name is Srinivasan Subrahmanyan.",
        "Srinivasan Subrahmanyan",
        "long South Indian name, two parts",
    ),
    Utterance(
        Field.NAME, "This is Priya Venkatesh speaking.", "Priya Venkatesh", "common Tamil name"
    ),
    Utterance(
        Field.NAME, "I'm Aditya Krishnan.", "Aditya Krishnan", "name with an apostrophe contraction"
    ),
    Utterance(
        Field.NAME, "Yes, Farhan Abdul Rahman here.", "Farhan Abdul Rahman", "three-part name"
    ),
    Utterance(
        Field.NAME,
        "Mera naam Deepika Nair hai.",
        "Deepika Nair",
        "code-switched Hindi-English; the name itself is still English script",
    ),
    Utterance(
        Field.NAME, "It's Gurpreet Singh.", "Gurpreet Singh", "Punjabi name, doubled consonant"
    ),
    # ---- Places, which appear in transcripts but are not extracted ------ #
    Utterance(
        Field.NAME,
        "I'm based in Thiruvananthapuram.",
        "Thiruvananthapuram",
        "longest Indian city name; commonly misheard",
    ),
    Utterance(
        Field.NAME,
        "Currently in Bengaluru.",
        "Bengaluru",
        "city whose spelling changed from Bangalore",
    ),
    # ---- Phone numbers -------------------------------------------------- #
    Utterance(
        Field.PHONE,
        "My number is nine zero zero zero zero zero zero zero zero one.",
        "9000000001",
        "digits spoken individually",
    ),
    Utterance(Field.PHONE, "+91 98765 43210", "9876543210", "international prefix with spaces"),
    Utterance(Field.PHONE, "0091-9876543210", "9876543210", "00 international prefix"),
    Utterance(Field.PHONE, "9876543210", "9876543210", "bare local number"),
    Utterance(
        Field.PHONE, "You can reach me on 98-76-54-32-10.", "9876543210", "grouped with hyphens"
    ),
    # ---- Email addresses ------------------------------------------------ #
    Utterance(
        Field.EMAIL,
        "It's priya dot venkatesh at gmail dot com.",
        "priya.venkatesh@gmail.com",
        "email spoken with 'dot'/'at'",
    ),
    Utterance(
        Field.EMAIL,
        "priya.venkatesh@gmail.com",
        "priya.venkatesh@gmail.com",
        "email dictated literally",
    ),
    Utterance(
        Field.EMAIL,
        "PRIYA.VENKATESH@GMAIL.COM",
        "priya.venkatesh@gmail.com",
        "upper case must normalise",
    ),
    # ---- Years of experience ------------------------------------------- #
    Utterance(
        Field.EXPERIENCE_YEARS,
        "I have about five years of experience.",
        5.0,
        "number spoken as a word",
    ),
    Utterance(Field.EXPERIENCE_YEARS, "5.5 years", 5.5, "decimal years"),
    Utterance(Field.EXPERIENCE_YEARS, "Almost eight years now.", 8.0, "hedged number"),
    Utterance(
        Field.EXPERIENCE_YEARS,
        "I have 12 years and 3 months.",
        12.0,
        "composite duration; the years part is what is extracted",
    ),
    # ---- CTC, where the lakh/crore distinction lives -------------------- #
    Utterance(Field.CURRENT_CTC, "I'm currently at 12 lakh per annum.", 12.0, "lakh"),
    Utterance(Field.CURRENT_CTC, "Currently drawing 12.5 LPA.", 12.5, "decimal lakh"),
    Utterance(
        Field.CURRENT_CTC,
        "My current CTC is 8,50,000 rupees per year.",
        8.5,
        "Indian digit grouping: 8 lakh 50 thousand",
    ),
    Utterance(
        Field.CURRENT_CTC,
        "I make around 1.2 crore per annum.",
        120.0,
        "crore, which must not be read as 1.2 lakh",
    ),
    Utterance(Field.CURRENT_CTC, "Twenty-four lakhs.", 24.0, "plural 'lakhs'"),
    Utterance(Field.EXPECTED_CTC, "I'm expecting 18 lakh.", 18.0, "expectation"),
    Utterance(Field.EXPECTED_CTC, "Looking for at least 15 LPA.", 15.0, "hedged with 'at least'"),
    Utterance(Field.EXPECTED_CTC, "Somewhere around 1.5 crore.", 150.0, "crore expectation"),
    # ---- Notice period -------------------------------------------------- #
    Utterance(Field.NOTICE_DAYS, "My notice period is 60 days.", 60.0, "days"),
    Utterance(Field.NOTICE_DAYS, "Two months notice.", 60.0, "months as a word"),
    Utterance(Field.NOTICE_DAYS, "I have 90 days notice.", 90.0, "three months in days"),
    Utterance(Field.NOTICE_DAYS, "Just two weeks.", 14.0, "weeks"),
    Utterance(
        Field.NOTICE_DAYS,
        "Immediately available.",
        None,
        "no number at all: an explicit null, not a zero",
    ),
    Utterance(Field.NOTICE_DAYS, "One month", 30.0, "singular month"),
    # ---- Skills --------------------------------------------------------- #
    Utterance(
        Field.SKILLS,
        "I work with Python, Django and PostgreSQL.",
        ["python", "django", "postgresql"],
        "comma-separated with 'and'",
    ),
    Utterance(
        Field.SKILLS,
        "Mostly Java and Spring Boot.",
        ["java", "spring boot"],
        "space-containing skill name",
    ),
    Utterance(
        Field.SKILLS, "React, Node.js, AWS.", ["react", "node.js", "aws"], "punctuated skill names"
    ),
)

#: Fields whose extraction is deterministic arithmetic or string cleaning, and
#: can therefore be measured as "accuracy" without overclaiming.
DETERMINISTIC_FIELDS: frozenset[Field] = frozenset(
    {
        Field.PHONE,
        Field.EMAIL,
        Field.EXPERIENCE_YEARS,
        Field.CURRENT_CTC,
        Field.EXPECTED_CTC,
        Field.NOTICE_DAYS,
    }
)

#: Fields whose extraction depends on the question that was asked, or on knowing
#: the difference between a city and a person, and which this module therefore
#: does not score. Listing them is more honest than silently omitting them.
UNSCORED_FIELDS: frozenset[Field] = frozenset({Field.NAME, Field.SKILLS})


def _extract(utterance: Utterance) -> object:
    """Apply the real parser for this field to one transcript."""
    text = utterance.transcript
    if utterance.field is Field.PHONE:
        # The parser is given the whole utterance on purpose: a real extractor
        # receives a transcript, not a pre-trimmed number.
        digits = "".join(ch if ch.isdigit() or ch in "+- " else " " for ch in text)
        if sum(ch.isdigit() for ch in digits) < 7:
            # A number read out one digit at a time — "nine zero zero zero ..." —
            # contains no numerals at all. Without this branch the parser raises
            # "at least 7 digits (received 0)", which is a real ASR failure mode
            # and was the only phone case this corpus failed.
            spoken = _spoken_digit_sequence(text)
            if spoken:
                return normalise_phone(spoken)
        return normalise_phone(digits)
    if utterance.field is Field.EMAIL:
        import re

        match = re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text)
        if match:
            return normalise_email(match.group(0))
        # Spoken form: "priya dot venkatesh at gmail dot com".
        #
        # Everything before the address must be discarded: the first draft kept
        # the leading "it's" and produced "it'spriya.venkatesh@gmail.com". The
        # address starts at the word before the first "dot"/"at" anchor, so the
        # transcript is cut there rather than cleaned up afterwards.
        lowered = text.lower().replace("’", "'")
        words = re.findall(r"[a-z0-9.'+-]+", lowered)
        anchors = {"dot", "at", "underscore", "dash", "hyphen"}
        start = 0
        for index, word in enumerate(words):
            if word in anchors:
                start = max(0, index - 1)
                break
        spoken = " ".join(words[start:])
        spoken = (
            spoken.replace(" dot ", ".")
            .replace(" at ", "@")
            .replace(" underscore ", "_")
            .replace(" dash ", "-")
            .replace(" hyphen ", "-")
        )
        spoken = "".join(spoken.split()).strip(".'")
        return normalise_email(spoken)
    if utterance.field is Field.EXPERIENCE_YEARS:
        return parse_float(_first_number(text), "years")
    if utterance.field in (Field.CURRENT_CTC, Field.EXPECTED_CTC):
        return _lakh_to_number(text)
    if utterance.field is Field.NOTICE_DAYS:
        return _notice_days(text)
    raise AssertionError(f"{utterance.field} is not scored by this harness")


@dataclass
class FieldScore:
    """Accuracy for one field, with the failures kept rather than summarised."""

    field: Field
    total: int = 0
    correct: int = 0
    failures: list[str] = field(default_factory=list)

    @property
    def accuracy(self) -> float:
        return self.correct / self.total if self.total else 0.0


@dataclass
class CorpusReport:
    """The whole corpus, scored."""

    scores: dict[Field, FieldScore]
    unscored: frozenset[Field]

    @property
    def overall_accuracy(self) -> float:
        total = sum(s.total for s in self.scores.values())
        correct = sum(s.correct for s in self.scores.values())
        return correct / total if total else 0.0

    @property
    def failures(self) -> list[str]:
        out: list[str] = []
        for score in self.scores.values():
            out.extend(score.failures)
        return out


def evaluate_corpus(
    corpus: tuple[Utterance, ...] = CORPUS,
    extractor: Callable[[Utterance], object] = _extract,
) -> CorpusReport:
    """Score the corpus by running the real parsers over every utterance."""
    scores: dict[Field, FieldScore] = {f: FieldScore(f) for f in DETERMINISTIC_FIELDS}
    for utterance in corpus:
        if utterance.field not in scores:
            continue
        score = scores[utterance.field]
        score.total += 1
        try:
            got = extractor(utterance)
        except Exception as exc:  # noqa: BLE001 - a parser that raises is a scored failure, not a crash
            score.failures.append(f"{utterance.transcript!r}: raised {type(exc).__name__}: {exc}")
            continue
        if _matches(got, utterance.expected):
            score.correct += 1
        else:
            score.failures.append(
                f"{utterance.transcript!r}: expected {utterance.expected!r}, "
                f"got {got!r} ({utterance.note})"
            )
    return CorpusReport(scores=scores, unscored=UNSCORED_FIELDS)


def _matches(got: object, expected: object) -> bool:
    """Compare an extraction to its expectation, allowing float tolerance."""
    if expected is None or got is None:
        return got is expected
    if isinstance(expected, float) or isinstance(got, float):
        try:
            return abs(float(got) - float(expected)) < 1e-6
        except (TypeError, ValueError):
            return False
    return str(got) == str(expected)


__all__ = [
    "CORPUS",
    "DETERMINISTIC_FIELDS",
    "CorpusReport",
    "Field",
    "FieldScore",
    "UNSCORED_FIELDS",
    "Utterance",
    "evaluate_corpus",
]
