"""Indian-English screening extraction — synthetic corpus, real parsers.

**What these tests do and do not prove.**

They run the *actual* parsing helpers (``normalise_phone``, ``normalise_email``,
``parse_float`` and the rules in ``indic_screening``) over a synthetic corpus of
plausible ASR transcripts, and score the results.

They do **not** measure speech recognition. No audio from an Indian speaker was
recorded or transcribed; the corpus is text written to look like ASR output. So
the accuracy figure below is a figure for *text parsing*, and describing it as
transcription accuracy — or as real-world validation — would be false. The
report says this too; this docstring exists so the claim does not depend on
someone reading the report.

The corpus is deliberately small and adversarial rather than large and
representative. 26 scored cases is enough to pin the behaviours that matter
(lakh vs crore, months vs days, spoken digits) and far too few to support any
population-level claim.
"""

from __future__ import annotations

import pytest

from app.adapters.indic_screening import (
    CORPUS,
    DETERMINISTIC_FIELDS,
    UNSCORED_FIELDS,
    Field,
    Utterance,
    _lakh_to_number,
    _notice_days,
    _spoken_digit_sequence,
    _word_number,
    evaluate_corpus,
)


# --------------------------------------------------------------------------- #
# The corpus scores cleanly
# --------------------------------------------------------------------------- #
class TestCorpusAccuracy:
    def test_every_scored_case_extracts_correctly(self):
        report = evaluate_corpus()
        assert report.failures == [], "\n".join(report.failures)
        assert report.overall_accuracy == 1.0

    @pytest.mark.parametrize("field_name", sorted(f.value for f in DETERMINISTIC_FIELDS))
    def test_each_scored_field_is_perfect_on_this_corpus(self, field_name):
        report = evaluate_corpus()
        score = report.scores[Field(field_name)]
        assert score.total > 0, f"{field_name} has no cases"
        assert score.correct == score.total, score.failures

    def test_the_corpus_covers_every_promised_field(self):
        covered = {item.field for item in CORPUS}
        assert covered >= DETERMINISTIC_FIELDS, "a scored field has no cases"
        assert covered >= UNSCORED_FIELDS, "an unscored field has no cases"

    def test_corpus_items_are_unique_and_documented(self):
        transcripts = [item.transcript for item in CORPUS]
        assert len(transcripts) == len(set(transcripts))
        for item in CORPUS:
            assert item.note, f"{item.transcript!r} has no note explaining it"


class TestTheCorpusIsNotOverfitted:
    """A 100% score is a reason to look for leakage, not to celebrate.

    These cases were written *after* the extractor was tuned and are not in
    ``CORPUS``. If tuning had only memorised the corpus, they would fail.
    """

    @pytest.mark.parametrize(
        "text,expected",
        [
            ("I earn 9 lakhs per annum", 9.0),
            ("Current package is 22 LPA", 22.0),
            ("about 1.5 crore", 150.0),
            ("12,00,000 per year", 12.0),
            ("five lakh", 5.0),
            ("Thirty lakhs", 30.0),
            ("7.25 lakh", 7.25),
        ],
    )
    def test_unseen_ctc_phrasings(self, text, expected):
        assert _lakh_to_number(text) == expected

    @pytest.mark.parametrize(
        "text,expected",
        [
            ("45 days", 45.0),
            ("three months", 90.0),
            ("a month", 30.0),
            ("10 days", 10.0),
            ("6 weeks", 42.0),
            ("as soon as possible", None),
        ],
    )
    def test_unseen_notice_phrasings(self, text, expected):
        assert _notice_days(text) == expected

    @pytest.mark.parametrize(
        "text,expected",
        [("twenty five", 25.0), ("fifteen", 15.0), ("one hundred", 100.0)],
    )
    def test_unseen_word_numbers(self, text, expected):
        assert _word_number(text) == expected


# --------------------------------------------------------------------------- #
# The specific hazards
# --------------------------------------------------------------------------- #
class TestLakhAndCrore:
    def test_a_crore_is_a_hundred_lakhs(self):
        # The single most expensive possible error in this corpus: reading
        # "1.2 crore" as 1.2 lakh understates a package by 100x.
        assert _lakh_to_number("1.2 crore") == 120.0
        assert _lakh_to_number("1.2 lakh") == 1.2

    def test_indian_digit_grouping_is_understood(self):
        # 8,50,000 is 8.5 lakh. Western grouping (850,000) means the same thing
        # but Indian software sees both, and the group widths differ.
        assert _lakh_to_number("8,50,000 rupees") == 8.5
        assert _lakh_to_number("12,00,000 per year") == 12.0
        assert _lakh_to_number("850,000") == 8.5

    def test_a_bare_number_under_a_thousand_is_already_lakhs(self):
        assert _lakh_to_number("12 lakh") == 12.0
        assert _lakh_to_number("12") == 12.0

    def test_lpa_and_lakh_are_equivalent_units(self):
        assert _lakh_to_number("15 LPA") == _lakh_to_number("15 lakh") == 15.0

    def test_a_missing_figure_is_none_not_zero(self):
        # Zero is a real salary figure. Conflating "did not say" with "said zero"
        # silently corrupts the record.
        assert _lakh_to_number("I'd rather not say") is None


class TestNoticePeriod:
    def test_months_convert_at_thirty_days(self):
        # A convention, not a measurement. Stated so nobody reads it as precision.
        assert _notice_days("two months") == 60.0
        assert _notice_days("three months") == 90.0

    def test_weeks_convert_at_seven_days(self):
        assert _notice_days("two weeks") == 14.0
        assert _notice_days("6 weeks") == 42.0

    def test_bare_days_are_taken_as_days(self):
        assert _notice_days("60 days") == 60.0

    def test_immediately_available_is_none_not_zero(self):
        # The caller did say something; recording 0 would assert "no notice
        # period", which is a different claim and may be false.
        assert _notice_days("immediately available") is None
        assert _notice_days("as soon as possible") is None


class TestSpokenDigits:
    def test_a_phone_number_read_digit_by_digit(self):
        spoken = "nine zero zero zero zero zero zero zero zero one"
        assert _spoken_digit_sequence(spoken) == "9000000001"

    def test_zero_and_oh_both_mean_zero(self):
        assert _spoken_digit_sequence("nine eight seven six oh one") == "987601"

    def test_non_digit_words_are_ignored(self):
        assert _spoken_digit_sequence("my number is nine eight") == "98"


class TestPhoneNormalisation:
    @pytest.mark.parametrize(
        "raw",
        [
            "+91 90000 00001",
            "0091-9000000001",
            "9000000001",
            "91 9000000001",
            "90000-00001",
        ],
    )
    def test_all_indian_shapes_collapse_to_one_key(self, raw):
        from app.utils.normalization import normalise_phone

        assert normalise_phone(raw) == "9000000001"

    def test_a_number_too_short_is_rejected_rather_than_truncated(self):
        from app.utils.normalization import normalise_phone

        with pytest.raises(ValueError):
            normalise_phone("12345")


class TestNamePreservation:
    def test_long_indian_names_are_not_mangled(self):
        from app.utils.normalization import clean_name

        for name in (
            "Srinivasan Subrahmanyan",
            "Thiruvananthapuram",
            "Gurpreet Singh",
            "Farhan Abdul Rahman",
        ):
            assert clean_name(name) == name

    def test_whitespace_is_collapsed_but_spelling_is_kept(self):
        from app.utils.normalization import clean_name

        assert clean_name("  Priya   Venkatesh  ") == "Priya Venkatesh"


class TestMissingValues:
    def test_none_input_yields_none_not_an_exception(self):
        from app.utils.normalization import clean_text, normalise_email

        assert clean_text(None) is None
        assert normalise_email(None) is None

    def test_a_blank_email_is_none(self):
        from app.utils.normalization import normalise_email

        assert normalise_email("   ") is None

    def test_an_invalid_email_raises_rather_than_being_stored(self):
        from app.utils.normalization import normalise_email

        with pytest.raises(ValueError):
            normalise_email("not-an-email")

    def test_implausible_experience_is_rejected(self):
        # parse_float caps at 80 to catch a misheard number rather than silently
        # recording "one hundred and twenty years".
        from app.utils.normalization import parse_float

        with pytest.raises(ValueError):
            parse_float("120", "years")

    def test_negative_values_are_rejected(self):
        from app.utils.normalization import parse_float

        with pytest.raises(ValueError):
            parse_float("-5", "years")


# --------------------------------------------------------------------------- #
# Honesty guards
# --------------------------------------------------------------------------- #
class TestNoOverclaiming:
    def test_accuracy_reports_are_for_text_parsing_only(self):
        # The module must say so in its own docstring, not only in the report.
        from app.adapters import indic_screening

        doc = indic_screening.__doc__ or ""
        assert "not for a real" in doc or "not for Deepgram" in doc

    def test_name_and_skill_fields_are_declared_unscored(self):
        # Scoring name extraction from a corpus that contains the name verbatim
        # would be circular. Declaring them unscored is the honest option.
        assert {Field.NAME, Field.SKILLS} == UNSCORED_FIELDS
        assert not (UNSCORED_FIELDS & DETERMINISTIC_FIELDS)

    def test_an_injected_failure_is_reported_not_swallowed(self):
        # If the harness silently passed everything, the 100% above would be
        # meaningless. Feed it a wrong expectation and require a failure.
        broken = (Utterance(Field.NOTICE_DAYS, "60 days", 999.0, "deliberately wrong"),)
        report = evaluate_corpus(corpus=broken)
        assert report.overall_accuracy == 0.0
        assert len(report.failures) == 1

    def test_a_parser_that_raises_is_counted_as_a_failure(self):
        def exploding(_utterance):
            raise RuntimeError("boom")

        broken = (Utterance(Field.NOTICE_DAYS, "60 days", 60.0),)
        report = evaluate_corpus(corpus=broken, extractor=exploding)
        assert report.overall_accuracy == 0.0
        assert "RuntimeError" in report.failures[0]
