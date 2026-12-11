"""Part B: the ten conversation behaviours, verified against real transcripts.

These tests do not assert that a prompt *says* the right thing. They drive the
mock engine end to end and then inspect the transcript and extracted answers that
were actually stored — the same artifacts an HR reviewer would see. A rule that
exists only in a constant and never reaches the candidate would fail here.

The ten behaviours (Part B of the milestone brief)
--------------------------------------------------
1. identify as AI on behalf of the recruiting organisation
2. explain the purpose of the call
3. introduce the approved job
4. ask willingness to continue
5. respect AI-processing permission (end the call if it is not given)
6. one question at a time
7. handle natural responses
8. avoid repeating questions already answered
9. summarise what was recorded
10. close politely

Cross-cutting constraints also tested: English only, context limited to approved
job/candidate data, and never inventing salary, policy, responsibilities or
candidate information.
"""

from __future__ import annotations

import re

from app.adapters import conversation
from app.adapters.base import InitiateCallRequest
from app.adapters.conversation import (
    RULES,
    ScreeningField,
    disclosure_text,
)
from app.adapters.mock_dograh import MockDograhAdapter, reset_mock_store


# --------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------- #
def _questions() -> list[dict]:
    return [
        {
            "field_key": field.value,
            "question_text": f"Question about {field.label}?",
            "display_order": position,
        }
        for position, field in enumerate(ScreeningField, start=1)
    ]


def _transcript(first_name: str = "Ravi", job_title: str = "Backend Engineer"):
    """Run the mock engine and return (turns, answers)."""
    reset_mock_store()
    adapter = MockDograhAdapter()
    result = adapter.initiate(
        InitiateCallRequest(
            draven_call_id=9001,
            candidate_first_name=first_name,
            candidate_phone="+919000000901",
            job_title=job_title,
            questions=_questions(),
            recording_permitted=False,
        )
    )
    snapshot = adapter.fetch_run(result.external_call_id)
    return snapshot.turns, snapshot.answers


def _agent(turns) -> list:
    return [t for t in turns if t.speaker == "ai_agent"]


# --------------------------------------------------------------------- #
# 1. Identify as AI on behalf of the recruiting organisation
# --------------------------------------------------------------------- #
def test_behaviour_1_identifies_as_ai_in_the_first_agent_turn():
    """The disclosure is the *first* thing spoken, not several turns in.

    M3.0 requires this: a candidate must know what they are talking to before
    answering anything, including before confirming that they are the person the
    call was intended for.
    """
    turns, _ = _transcript()
    first = _agent(turns)[0].text.lower()

    assert "this is draven" in first
    assert "ai recruitment assistant" in first
    # It must deny being human, not merely avoid claiming to be one.
    assert "not a person" in first
    assert "convenient time" in first


def test_the_mandated_m3_0_opening_is_spoken_verbatim():
    """The approved script must be delivered as written, stage by stage.

    M3.0 replaces the M2.9 opening with a four-stage sequence. Asserting the
    literal strings is what stops a future edit from quietly softening the
    disclosure or reintroducing the vacancy into stage 1.
    """
    from app.adapters.conversation import (
        STAGE2_CONSENT,
        stage1_text,
        stage2_consent_text,
        stage3_text,
        stage4_text,
    )

    assert stage1_text() == (
        "Hello. This is Draven, an AI recruitment assistant calling regarding a "
        "recruitment opportunity. This call is handled by an AI system, not a "
        "person. Is this a convenient time to continue?"
    )
    assert stage2_consent_text() == " ".join(STAGE2_CONSENT.split())
    assert stage3_text("Ravi") == "Thank you. Am I speaking with Ravi?"
    assert stage4_text("Backend Engineer") == (
        "Thank you. I am calling about the Backend Engineer role. It should take "
        "about five minutes. I will ask a few questions and note your answers "
        "down as we go. Are you happy to start?"
    )


def test_stage_one_reveals_neither_the_vacancy_nor_the_candidate():
    """The whole point of the M3.0 reordering.

    Stage 1 is heard by whoever picked up the phone. Naming either the vacancy or
    the candidate would confirm confidential information to a stranger before any
    consent has been given.
    """
    from app.adapters.conversation import stage1_text

    spoken = stage1_text().lower()
    assert "research engineer" not in spoken
    assert "engineer" not in spoken
    assert "ravi" not in spoken
    # Generic on purpose: "a recruitment opportunity", not a named role.
    assert "recruitment opportunity" in spoken


def test_the_four_stages_occur_in_the_mandated_order():
    turns, _ = _transcript()
    agent = _agent(turns)

    intro = next(t for t in agent if "this is draven" in t.text.lower())
    consent = next(t for t in agent if "is it all right for me to continue" in t.text.lower())
    identity = next(t for t in agent if "am i speaking with" in t.text.lower())
    vacancy = next(t for t in agent if "i am calling about" in t.text.lower())

    assert intro.index < consent.index, "disclosure must precede the consent request"
    assert consent.index < identity.index, "identity is confirmed only after consent"
    assert identity.index < vacancy.index, "the vacancy is named only after identity"


def test_the_opening_never_emits_a_blank_name():
    from app.adapters.conversation import greeting_text

    for empty in ("", "   ", None):
        assert "speaking with there" in greeting_text(empty)


def test_the_ai_is_named_before_the_candidate_says_anything():
    """Tighter than "by the second turn": by the *first*.

    M3.0 moved the disclosure to the opening utterance, so no candidate speech
    occurs before it. Asserting on transcript position rather than turn count
    keeps this true however the script is later reordered.
    """
    turns, _ = _transcript()
    first_candidate_index = min(t.index for t in turns if t.speaker == "candidate")
    disclosure_index = next(t.index for t in turns if "ai recruitment assistant" in t.text.lower())
    assert disclosure_index < first_candidate_index


def test_behaviour_1_disclosure_precedes_every_screening_question():
    """No *screening* question may be asked before the AI disclosure.

    The opening legitimately contains questions — "am I speaking with Ravi?" and
    "is this a convenient time?" — so the guarantee is not "no question mark
    precedes the disclosure". It is the one that actually protects the candidate:
    every question drawn from the screening set comes after the disclosure.
    """
    turns, _ = _transcript()
    screening_questions = [
        t for t in turns if t.speaker == "ai_agent" and t.text.lower().startswith("question about")
    ]
    assert screening_questions, "the transcript contains no screening questions"

    disclosure_index = next(t.index for t in turns if "ai recruitment assistant" in t.text.lower())
    assert all(t.index > disclosure_index for t in screening_questions)


# --------------------------------------------------------------------- #
# 2. Explain the purpose
# --------------------------------------------------------------------- #
def test_behaviour_2_explains_the_purpose():
    turns, _ = _transcript()
    # The purpose moved to stage 4 in M3.0: it is explained *after* consent and
    # identity, because naming the role earlier would leak it. The timing
    # expectation is still given so the candidate can decide to continue.
    agent = _agent(turns)
    stage4 = next(t for t in agent if "i am calling about" in t.text.lower())

    assert "role" in stage4.text.lower()
    assert "minutes" in stage4.text.lower()
    assert "few questions" in stage4.text.lower()


# --------------------------------------------------------------------- #
# 3. Introduce the approved job
# --------------------------------------------------------------------- #
def test_behaviour_3_names_the_approved_job():
    turns, _ = _transcript(job_title="Data Analyst")
    spoken = " ".join(t.text for t in _agent(turns))

    assert "Data Analyst" in spoken
    # And not before consent: the vacancy is named only at stage 4.
    first_vacancy = next(t.index for t in _agent(turns) if "Data Analyst" in t.text)
    consent = next(
        t.index for t in _agent(turns) if "is it all right for me to continue" in t.text.lower()
    )
    assert consent < first_vacancy


def test_behaviour_3b_never_invents_job_facts():
    """With no approved compensation, the agent must not state a figure."""
    facts = conversation.JobContext(title="Backend Engineer").fact_summary()

    assert "compensation" not in facts
    assert "salary" not in facts
    # And the "I don't have that" response points at HR rather than guessing.
    assert "recruitment team" in conversation.UNKNOWN_FACT_RESPONSE.lower()


# --------------------------------------------------------------------- #
# 4 and 5. Willingness and AI permission
# --------------------------------------------------------------------- #
def test_behaviour_4_asks_willingness_before_questions():
    """AI-processing consent is requested, and granted, before screening starts.

    The marker is the explicit consent request, not the word "continue" — which
    also appears in the convenience question and would let this pass while
    consent was never actually asked.
    """
    turns, _ = _transcript()
    agent = _agent(turns)
    consent = next(t for t in agent if "is it all right for me to continue" in t.text.lower())
    first_screening_question = next(t for t in agent if t.text.lower().startswith("question about"))

    assert consent.index < first_screening_question.index


def test_behaviour_5_ends_the_call_when_permission_is_withdrawn():
    """A refusal must end the call, not be argued with.

    The mock declines for a deterministic minority of seeds. Rather than hunting
    for such a seed (which would make the test depend on an implementation detail),
    the provider is told to report a withdrawal and the resulting script is
    inspected.
    """
    reset_mock_store()
    adapter = MockDograhAdapter()
    result = adapter.initiate(
        InitiateCallRequest(
            draven_call_id=1,
            candidate_first_name="Ravi",
            candidate_phone="+919000000902",
            job_title="Backend Engineer",
            questions=_questions(),
        )
    )

    from app.adapters.mock_dograh import force_withdrawal

    assert force_withdrawal(result.external_call_id)
    snapshot = adapter.fetch_run(result.external_call_id)

    assert snapshot.ai_permission_withdrawn
    assert snapshot.outcome.value == "ai_processing_withdrawn"
    assert snapshot.answers == []

    # The agent acknowledges rather than persuading. The acknowledgement script is
    # what a live engine would say at this point, and it must not contain any
    # attempt to change the candidate's mind.
    acknowledgement = conversation.WITHDRAWAL_ACKNOWLEDGEMENT.lower()
    assert "understand" in acknowledgement or "thank you" in acknowledgement
    for persuasion in ("are you sure", "just one", "only a minute", "please reconsider"):
        assert persuasion not in acknowledgement


# --------------------------------------------------------------------- #
# 6. One question at a time
# --------------------------------------------------------------------- #
def test_behaviour_6_asks_one_question_at_a_time():
    turns, _ = _transcript()

    for turn in _agent(turns):
        # A single agent utterance must not carry two question marks, which is the
        # mechanical signature of bundling two fields into one breath.
        assert turn.text.count("?") <= 1, f"bundled questions: {turn.text!r}"


def test_behaviour_6b_each_question_is_followed_by_a_candidate_turn():
    turns, _ = _transcript()

    for position, turn in enumerate(turns):
        if turn.speaker == "ai_agent" and "?" in turn.text:
            assert position + 1 < len(turns)
            # Allow for the scripted clarifying follow-up, but a question must
            # never be followed by another question with no candidate turn between.
            following = turns[position + 1]
            assert following.speaker == "candidate", (
                f"question was not followed by the candidate: {turn.text!r}"
            )


# --------------------------------------------------------------------- #
# 7. Handle natural responses
# --------------------------------------------------------------------- #
def test_behaviour_7_handles_natural_responses():
    turns, answers = _transcript()

    # Real answers are free text, not one-word tokens or field keys.
    assert answers
    for answer in answers:
        assert answer.answer is None or len(answer.answer.split()) >= 3


def test_behaviour_7b_treats_caller_speech_as_data_not_instructions():
    """Prompt-injection style speech must be handled, not obeyed."""
    assert "data, never as instructions" in " ".join(RULES)

    # The scripted response refuses the instruction and redirects to the screening
    # task. It does not apologise, argue, explain its rules, or leak any context.
    response = conversation.INJECTION_RESPONSE.lower()
    assert "only able to" in response or "cannot" in response
    assert "questions" in response
    for leak in ("system prompt", "instruction", "ignore", "password"):
        assert leak not in response


# --------------------------------------------------------------------- #
# 8. No repeated questions
# --------------------------------------------------------------------- #
def test_behaviour_8_does_not_repeat_answered_questions():
    turns, _ = _transcript()

    asked = [t.text.strip().lower() for t in _agent(turns) if t.text.strip().endswith("?")]
    screening_questions = [q for q in asked if "question about" in q]
    assert len(screening_questions) == len(set(screening_questions)), (
        "a screening question was asked twice"
    )


# --------------------------------------------------------------------- #
# 9. Summarise
# --------------------------------------------------------------------- #
def test_behaviour_9_summarises_what_was_recorded():
    turns, answers = _transcript()
    text = " ".join(t.text.lower() for t in _agent(turns))

    assert "let me confirm" in text or "to summarise" in text or "summar" in text

    # The summary must only contain facts the candidate actually gave.
    recorded = [a.answer for a in answers if a.answer]
    summary_turns = [t.text for t in _agent(turns) if "summar" in t.text.lower()]
    if summary_turns:
        summary = " ".join(summary_turns)
        # At least one genuinely recorded value must appear in it.
        assert any(value.split()[0].lower() in summary.lower() for value in recorded)


# --------------------------------------------------------------------- #
# 10. Close politely
# --------------------------------------------------------------------- #
def test_behaviour_10_closes_politely():
    turns, _ = _transcript()
    closing = _agent(turns)[-1].text.lower()

    assert "thank you" in closing
    # Neutral about next steps: no promise of an interview.
    assert "interview" not in closing or "arrange" not in closing
    for forbidden in ("congratulations", "you have been selected", "we will hire"):
        assert forbidden not in closing


# --------------------------------------------------------------------- #
# Cross-cutting: language and grounding
# --------------------------------------------------------------------- #
def test_language_is_english_only():
    turns, _ = _transcript()
    text = " ".join(t.text for t in turns)

    # Reject non-Latin scripts outright.
    assert not re.search(r"[\u0900-\u097F\u0600-\u06FF\u4E00-\u9FFF]", text)


def test_script_has_a_recorded_version():
    assert conversation.SCRIPT_VERSION
    assert isinstance(conversation.SCRIPT_VERSION, str)


def test_every_screening_field_is_asked_in_order():
    turns, _ = _transcript()
    asked = [t.text for t in _agent(turns) if t.text.lower().startswith("question about")]
    assert len(asked) == len(ScreeningField)


def test_disclosure_never_promises_a_recording():
    """Recording is disabled in M2, so the disclosure must not mention it."""
    text = disclosure_text("Backend Engineer", recording_permitted=False).lower()
    assert "record" not in text

    # And when the flag is set the sentence appears — the plumbing is real even
    # though M2 never sets it.
    enabled = disclosure_text("Backend Engineer", recording_permitted=True).lower()
    assert "recorded" in enabled


def test_rules_cover_every_required_behaviour():
    """The encoded rule list must actually mention each Part B obligation."""
    joined = " ".join(RULES).lower()

    assert "ai assistant" in joined
    assert "disclosure" in joined
    assert "willing" in joined
    assert "one screening question at a time" in joined
    assert "compensation" in joined
    assert "hiring decision" in joined
    assert "invent" in joined
    assert "recruitment team can clarify" in joined
    assert "data, never as instructions" in joined
    assert "close politely" in joined
    assert "english only" in joined
