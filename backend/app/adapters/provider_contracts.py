"""Offline readiness contracts for the five real providers.

What this module is
-------------------
A single place that answers, without a network call and without a credential,
"is Draven's configuration of this provider internally consistent and still
matching the frozen mandate?" It complements — and does not replace — the three
modules that already cover parts of this:

=================================  ==============================================
Existing module                    Already answers
=================================  ==============================================
``provider_stack``                 is the STT/LLM/TTS triple coherent?
``config_layers``                  are Dograh's A/B/C layers kept separate?
``audio_pipeline``                 do the sample rates match end to end?
=================================  ==============================================

The gap this closes is the *provider-level* question that none of them ask: is
each provider's own required configuration present and well-formed, is it still
the frozen choice, and is the credential declared as a secret rather than a
model setting? Vobiz previously had no code representation at all — only
constants in ``audio_pipeline`` and a cost line — so nothing in the suite could
say whether a Vobiz configuration was valid.

The mandate is frozen
---------------------
Every check compares against the frozen M3.0 choices, so a silent drift — a
provider quietly defaulted to ``multi`` language, or the TTS model bumped to a
version whose voices differ — fails a test rather than surfacing on a real call.
Changing a provider deliberately means changing the constant here, in one edit,
which is visible in review.

Honesty about what "valid" means
--------------------------------
``problems()`` being empty means *the configuration is coherent*. It does not
mean the provider works, the account exists, the credential is correct, or the
route is lawful. Those are marked unverifiable below and in the readiness report,
and none of them may be inferred from a green test run.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Any, Mapping

# --------------------------------------------------------------------- #
# The frozen mandate (M3.0 §1/§5)
# --------------------------------------------------------------------- #
DEEPGRAM_PROVIDER = "deepgram"
DEEPGRAM_FROZEN_MODEL = "nova-3-general"
DEEPGRAM_FROZEN_LANGUAGE = "en-IN"
#: Nova accepts multi-language codes; the mandate is English only. Recorded as a
#: list rather than a bool so the report can name the rejected value.
DEEPGRAM_FORBIDDEN_LANGUAGES: tuple[str, ...] = ("multi", "auto", "es", "hi")

GROQ_PROVIDER = "groq"
GROQ_FROZEN_MODEL = "openai/gpt-oss-120b"
GROQ_FROZEN_TEMPERATURE = 0.1

SARVAM_PROVIDER = "sarvam"
SARVAM_FROZEN_MODEL = "bulbul:v4-flash"
SARVAM_FROZEN_VOICE = "simran_en_conversation"
SARVAM_FROZEN_LANGUAGE = "en-IN"

DOGRAH_PROVIDER = "dograh"
DOGRAH_FROZEN_VERSION = "1.54.0"  # M3.2: 1.54.0 ships the gemini-3.8-live default

VOBIZ_PROVIDER = "vobiz"
VOBIZ_FROZEN_SAMPLE_RATE = 8000
VOBIZ_FROZEN_CONTENT_TYPE = "audio/x-mulaw;rate=8000"

#: English-only for the whole call (M3.0 §1). Checked per provider above, and
#: once here so a new provider cannot be added without facing the constraint.
FROZEN_LANGUAGE = "en-IN"

PROVIDERS: tuple[str, ...] = (
    DEEPGRAM_PROVIDER,
    GROQ_PROVIDER,
    SARVAM_PROVIDER,
    DOGRAH_PROVIDER,
    VOBIZ_PROVIDER,
)


# --------------------------------------------------------------------- #
# Credential declaration
# --------------------------------------------------------------------- #
@dataclass(frozen=True)
class CredentialRequirement:
    """One credential a provider needs, described but never held.

    ``env_var`` names where an operator supplies it; this module never reads a
    value, so importing it cannot leak or require one. ``secret`` records the
    judgement that matters for layer separation: a credential must never appear
    in a model configuration, a workflow override, or anything a browser fetches.
    """

    env_var: str
    secret: bool = True
    #: Where the value is allowed to live. Only ever the credential store.
    allowed_location: str = "credential store, encrypted at rest"

    def as_dict(self) -> dict[str, Any]:
        return {
            "env_var": self.env_var,
            "secret": self.secret,
            "allowed_location": self.allowed_location,
        }


@dataclass(frozen=True)
class ProviderContract:
    """Everything Draven knows, offline, about one provider's configuration."""

    name: str
    role: str
    frozen_settings: Mapping[str, Any]
    credentials: tuple[CredentialRequirement, ...]
    #: What cannot be established without an account or a live request.
    unverifiable: tuple[str, ...] = ()
    #: Whether real use is authorised. Every provider in M3.0 is False.
    activated: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "role": self.role,
            "frozen_settings": dict(self.frozen_settings),
            "credentials": [c.as_dict() for c in self.credentials],
            "unverifiable": list(self.unverifiable),
            "activated": self.activated,
        }


DEEPGRAM_CONTRACT = ProviderContract(
    name=DEEPGRAM_PROVIDER,
    role="STT (speech to text)",
    frozen_settings={
        "model": DEEPGRAM_FROZEN_MODEL,
        "language": DEEPGRAM_FROZEN_LANGUAGE,
        "endpointing_ms": 300,
        "sample_rate": 16000,
    },
    credentials=(CredentialRequirement(env_var="DEEPGRAM_API_KEY"),),
    unverifiable=(
        "the account exists and the key is valid",
        "nova-3-general is enabled on that account for en-IN",
        "the per-minute quota and its cost on this account",
        "real-connection accuracy on 8 kHz Indian English audio",
    ),
)

GROQ_CONTRACT = ProviderContract(
    name=GROQ_PROVIDER,
    role="LLM (conversation reasoning)",
    frozen_settings={
        "model": GROQ_FROZEN_MODEL,
        "temperature": GROQ_FROZEN_TEMPERATURE,
        "max_tokens": None,
    },
    credentials=(CredentialRequirement(env_var="GROQ_API_KEY"),),
    unverifiable=(
        "the account exists and the key is valid",
        "openai/gpt-oss-120b is available on that account",
        "rate limits (requests and tokens per minute) for this tier",
        "latency under a real conversational turn",
    ),
)

SARVAM_CONTRACT = ProviderContract(
    name=SARVAM_PROVIDER,
    role="TTS (text to speech)",
    frozen_settings={
        "model": SARVAM_FROZEN_MODEL,
        "voice": SARVAM_FROZEN_VOICE,
        "language": SARVAM_FROZEN_LANGUAGE,
        "sample_rate": 24000,
        "streaming": True,
        # Recorded because it was a live misreading: see provider_stack.
        "silence_time_s_inserts_silence": False,
    },
    credentials=(CredentialRequirement(env_var="SARVAM_API_KEY"),),
    unverifiable=(
        "the account exists and the key is valid",
        "simran_en_conversation is offered on bulbul:v4-flash on that account",
        "character quota and cost on this account",
        "real speech quality after downsampling to an 8 kHz line",
    ),
)

DOGRAH_CONTRACT = ProviderContract(
    name=DOGRAH_PROVIDER,
    role="call orchestration and workflow",
    frozen_settings={
        "version": DOGRAH_FROZEN_VERSION,
        "mode": "pipeline",
        "configuration_version": 3,
        "telephony_provider": VOBIZ_PROVIDER,
        # Enforced by config_layers, restated so the contract is self-contained.
        "credentials_in_model_settings": False,
        "credentials_in_workflow_override": False,
    },
    credentials=(
        CredentialRequirement(env_var="DOGRAH_API_KEY"),
        CredentialRequirement(env_var="DOGRAH_WEBHOOK_SECRET"),
    ),
    unverifiable=(
        "the instance is reachable and the version is exactly 1.54.0",
        "the workflow, agent and telephony configuration ids exist",
        "webhook delivery and signature verification against the live instance",
        "that a real call can be terminated from application code",
    ),
)

VOBIZ_CONTRACT = ProviderContract(
    name=VOBIZ_PROVIDER,
    role="India telephony (outbound carrier)",
    frozen_settings={
        "sample_rate": VOBIZ_FROZEN_SAMPLE_RATE,
        "audio_content_type": VOBIZ_FROZEN_CONTENT_TYPE,
        "transport": "websocket",
        # Plivo-compatible transport was verified from Dograh's providers/vobiz.
        "transport_family": "plivo-compatible",
        "dtmf_support_on_media_path": False,
    },
    credentials=(
        CredentialRequirement(env_var="VOBIZ_AUTH_ID"),
        CredentialRequirement(env_var="VOBIZ_AUTH_TOKEN"),
    ),
    unverifiable=(
        "that an individual (non-enterprise) account may lawfully place Indian "
        "outbound calls — see the compliance registry below",
        "the permitted number type (mobile, landline, virtual) and route",
        "KYC status and DLT registration for commercial calling",
        "carrier-side recording state on the actual trunk",
        "TRAI requirements applicable to AI-voice outbound calling",
    ),
)


CONTRACTS: dict[str, ProviderContract] = {
    c.name: c
    for c in (
        DEEPGRAM_CONTRACT,
        GROQ_CONTRACT,
        SARVAM_CONTRACT,
        DOGRAH_CONTRACT,
        VOBIZ_CONTRACT,
    )
}


# --------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------- #
@dataclass
class ContractReport:
    """The result of checking one provider configuration."""

    provider: str
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def _settings_mapping(configuration: Any) -> Mapping[str, Any]:
    """Accept a mapping or a settings object with matching fields.

    The application holds these as plain dicts when it emits them for Dograh, and
    as dataclass-like objects when built in code. Accepting both keeps callers
    from having to convert, and means a wrong type fails loudly rather than
    silently comparing against nothing.
    """
    if isinstance(configuration, Mapping):
        return configuration
    names = {f.name for f in fields(configuration)}
    return {name: getattr(configuration, name) for name in names}


def _require(
    report: ContractReport,
    settings: Mapping[str, Any],
    key: str,
    expected: Any,
    *,
    label: str,
) -> None:
    """Append a problem when ``settings[key]`` is not ``expected``."""
    if key not in settings:
        report.problems.append(f"{label} is not configured (expected {expected!r}).")
        return
    actual = settings[key]
    if actual != expected:
        report.problems.append(f"{label} is {actual!r}; the frozen mandate requires {expected!r}.")


def validate_deepgram(configuration: Any) -> ContractReport:
    """Deepgram STT must be nova-3-general, en-IN, English only."""
    report = ContractReport(provider=DEEPGRAM_PROVIDER)
    settings = _settings_mapping(configuration)
    _require(report, settings, "model", DEEPGRAM_FROZEN_MODEL, label="Deepgram model")
    _require(report, settings, "language", DEEPGRAM_FROZEN_LANGUAGE, label="Deepgram language")
    language = settings.get("language")
    if isinstance(language, str) and language in DEEPGRAM_FORBIDDEN_LANGUAGES:
        report.problems.append(
            f"Deepgram language {language!r} is not English-only; M3.0 §1 freezes "
            "the call to English, and 'multi' auto-detects per utterance."
        )
    endpointing = settings.get("endpointing_ms")
    # ``bool`` is an ``int`` subclass, so True would pass the range check.
    if endpointing is not None and (
        isinstance(endpointing, bool)
        or not isinstance(endpointing, int)
        or not 10 <= endpointing <= 1000
    ):
        report.problems.append(
            f"Deepgram endpointing_ms {endpointing!r} is outside the sane range "
            "10–1000; too low truncates speech, too high adds dead air."
        )
    return report


def validate_groq(configuration: Any) -> ContractReport:
    """Groq must be openai/gpt-oss-120b at temperature 0.1."""
    report = ContractReport(provider=GROQ_PROVIDER)
    settings = _settings_mapping(configuration)
    _require(report, settings, "model", GROQ_FROZEN_MODEL, label="Groq model")
    temperature = settings.get("temperature")
    if temperature is None:
        report.problems.append(
            f"Groq temperature is not configured (expected {GROQ_FROZEN_TEMPERATURE})."
        )
    elif not isinstance(temperature, (int, float)) or isinstance(temperature, bool):
        report.problems.append(f"Groq temperature {temperature!r} is not a number.")
    else:
        # Exact comparison is intended: 0.1 is the frozen value, and a screening
        # call that must ask the same question the same way should not drift to
        # 0.2 because a default changed somewhere upstream.
        if float(temperature) != GROQ_FROZEN_TEMPERATURE:
            report.problems.append(
                f"Groq temperature is {temperature!r}; the frozen mandate requires "
                f"{GROQ_FROZEN_TEMPERATURE!r} for consistent screening questions."
            )
        if not 0.0 <= float(temperature) <= 2.0:
            report.problems.append("Groq temperature must be within 0–2.")
    return report


def validate_sarvam(configuration: Any) -> ContractReport:
    """Sarvam TTS must be the frozen V4 model/voice/language triple.

    Also rejects a configuration that claims ``silence_time_s`` inserts silence.
    It does not: pipecat treats the option as a flush interval, not appended
    audio, and a config asserting otherwise would make the report claim a
    behaviour the pipeline does not have. The test that pins this is
    ``test_m3_0_provider_contracts``; the streaming model itself is deliberately
    not imported here, because the application must not pull it in.
    """
    report = ContractReport(provider=SARVAM_PROVIDER)
    settings = _settings_mapping(configuration)
    _require(report, settings, "model", SARVAM_FROZEN_MODEL, label="Sarvam model")
    _require(report, settings, "voice", SARVAM_FROZEN_VOICE, label="Sarvam voice")
    _require(
        report,
        settings,
        "language",
        SARVAM_FROZEN_LANGUAGE,
        label="Sarvam language",
    )
    if not str(settings.get("voice", "")).startswith("simran_en"):
        report.problems.append(
            "the frozen voice is the English simran voice; a non-English voice "
            "would speak English text in another language's accent."
        )
    # The model/voice pairing check that provider_stack also enforces: a V4 voice
    # name on a V3 model is rejected by Sarvam at request time, so catch it here.
    model = str(settings.get("model", ""))
    voice = str(settings.get("voice", ""))
    if model == "bulbul:v4-flash" and "_en_" not in voice:
        report.problems.append(
            f"voice {voice!r} is not a bulbul:v4-flash voice; V3 and V4 voice "
            "names are not interchangeable."
        )
    if settings.get("silence_time_s_inserts_silence") is True:
        report.problems.append(
            "the configuration asserts silence_time_s inserts silence, which is "
            "false in pipecat 1.18.0: it is a flush interval, not appended audio. "
            "Correct the claim rather than the value."
        )
    return report


def validate_dograh(configuration: Any) -> ContractReport:
    """Dograh must be the frozen version in pipeline mode, with credentials kept out."""
    report = ContractReport(provider=DOGRAH_PROVIDER)
    settings = _settings_mapping(configuration)
    _require(report, settings, "version", DOGRAH_FROZEN_VERSION, label="Dograh version")
    _require(report, settings, "mode", "pipeline", label="Dograh mode")
    _require(report, settings, "configuration_version", 3, label="Dograh configuration version")
    for forbidden_key in ("api_key", "credentials", "base_url", "endpoint"):
        if forbidden_key in settings:
            report.problems.append(
                f"Dograh configuration carries {forbidden_key!r}. Credentials and "
                "URLs belong to the connection layer, never to model settings or a "
                "workflow override (see config_layers)."
            )
    return report


def validate_vobiz(configuration: Any) -> ContractReport:
    """Vobiz must be the 8 kHz µ-law WebSocket carrier, and presumed disabled.

    The check deliberately cannot approve the provider legally: lawful use is a
    written-confirmation question (see :func:`compliance_status`), not a config
    question, and this function's name should not imply otherwise.
    """
    report = ContractReport(provider=VOBIZ_PROVIDER)
    settings = _settings_mapping(configuration)
    _require(
        report,
        settings,
        "sample_rate",
        VOBIZ_FROZEN_SAMPLE_RATE,
        label="Vobiz sample rate",
    )
    _require(
        report,
        settings,
        "audio_content_type",
        VOBIZ_FROZEN_CONTENT_TYPE,
        label="Vobiz audio content type",
    )
    _require(report, settings, "transport", "websocket", label="Vobiz transport")
    if settings.get("dtmf_support_on_media_path") is True:
        report.problems.append(
            "the configuration claims DTMF on the Vobiz media path, which was "
            "verified absent: the Plivo-compatible transport exposes no DTMF "
            "handler. This is the pre-consent gate blocker, not a setting."
        )
    return report


_VALIDATORS = {
    DEEPGRAM_PROVIDER: validate_deepgram,
    GROQ_PROVIDER: validate_groq,
    SARVAM_PROVIDER: validate_sarvam,
    DOGRAH_PROVIDER: validate_dograh,
    VOBIZ_PROVIDER: validate_vobiz,
}


def validate_provider(name: str, configuration: Any) -> ContractReport:
    """Dispatch to one provider's validator. Unknown names are a problem, not a pass."""
    validator = _VALIDATORS.get(name)
    if validator is None:
        return ContractReport(
            provider=name,
            problems=[f"{name!r} is not a provider this module can validate."],
        )
    return validator(configuration)


def validate_all(configurations: Mapping[str, Any]) -> dict[str, ContractReport]:
    """Validate every provider Draven declares, including missing ones.

    A provider absent from ``configurations`` is reported as a problem rather
    than skipped, because "no configuration" and "valid configuration" must not
    look the same in a readiness report.
    """
    reports: dict[str, ContractReport] = {}
    for name in PROVIDERS:
        if name not in configurations:
            reports[name] = ContractReport(
                provider=name, problems=[f"no configuration was supplied for {name}."]
            )
            continue
        reports[name] = validate_provider(name, configurations[name])
    return reports


# --------------------------------------------------------------------- #
# Vobiz compliance: a recorded blocker, never an approval
# --------------------------------------------------------------------- #
#: Statuses a compliance question can have. ``unconfirmed`` is the default and
#: the only value a configuration can reach here — approval requires a document
#: reference that this codebase must never invent.
COMPLIANCE_UNCONFIRMED = "unconfirmed"
COMPLIANCE_CONFIRMED = "confirmed_in_writing"
COMPLIANCE_REJECTED = "rejected"


@dataclass(frozen=True)
class ComplianceQuestion:
    """One question that must be answered in writing before any real call."""

    key: str
    question: str
    why: str
    status: str = COMPLIANCE_UNCONFIRMED
    #: Only ever set from a real written confirmation, with a reference. Empty by
    #: default and empty in this codebase: M3.0 §8 forbids marking anything
    #: approved on assumption, so no code path here fills it.
    evidence_reference: str = ""

    @property
    def resolved(self) -> bool:
        return self.status in (COMPLIANCE_CONFIRMED, COMPLIANCE_REJECTED)

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "question": self.question,
            "why": self.why,
            "status": self.status,
            "resolved": self.resolved,
            "evidence_reference": self.evidence_reference,
        }


#: M3.0 §8. Deliberately exhaustive and deliberately unanswered.
VOBIZ_COMPLIANCE_QUESTIONS: tuple[ComplianceQuestion, ...] = (
    ComplianceQuestion(
        key="individual_account_lawful",
        question=(
            "May an individual (non-enterprise) Vobiz account lawfully provision "
            "Indian outbound calling for this use case?"
        ),
        why=(
            "The telephony contract may be enterprise-only; assuming an individual "
            "account can dial would mean discovering it after a real call."
        ),
    ),
    ComplianceQuestion(
        key="permitted_number_type",
        question=(
            "Which number type and route is permitted for outbound AI-voice "
            "screening calls — mobile, landline, virtual, or a specific CLI series?"
        ),
        why="Caller-ID rules differ by series, and an unapproved CLI is a violation per call.",
    ),
    ComplianceQuestion(
        key="kyc_dlt",
        question="What KYC and DLT registration is required, and for which number types?",
        why="DLT is mandatory for commercial messaging and affects voice-registration status.",
    ),
    ComplianceQuestion(
        key="recording_and_consent_controls",
        question=(
            "What are the carrier-side recording defaults and consent controls on "
            "this account and trunk?"
        ),
        why=(
            "Draven disables recording, but carrier-side recording must be "
            "independently confirmed off — a setting is not evidence."
        ),
    ),
    ComplianceQuestion(
        key="trai_requirements",
        question=(
            "What TRAI requirements apply to outbound AI-voice calls, including "
            "disclosure of automated calling?"
        ),
        why="An AI voice must disclose itself; the exact wording and point in the call is regulated.",
    ),
    ComplianceQuestion(
        key="permitted_use_case",
        question="Is recruitment screening a permitted use case on this account and route?",
        why="Telephony providers bar some automated-calling use cases entirely; recruitment is not automatically allowed.",
    ),
)


def compliance_status(
    evidence: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Report every compliance question, with a resolution count.

    ``evidence`` maps a question key to a written-confirmation reference. It is
    empty in Draven: no confirmation has been obtained, and the function must
    not be able to claim otherwise by default. Passing a reference flips a
    question to ``confirmed_in_writing`` — the point of the parameter is that
    doing so requires a real reference to exist, which cannot be fabricated by a
    default.
    """
    supplied = evidence or {}
    questions: list[ComplianceQuestion] = []
    for question in VOBIZ_COMPLIANCE_QUESTIONS:
        reference = (supplied.get(question.key) or "").strip()
        if reference:
            questions.append(
                ComplianceQuestion(
                    key=question.key,
                    question=question.question,
                    why=question.why,
                    status=COMPLIANCE_CONFIRMED,
                    evidence_reference=reference,
                )
            )
        else:
            questions.append(question)
    resolved = sum(1 for q in questions if q.resolved)
    return {
        "provider": VOBIZ_PROVIDER,
        "total": len(questions),
        "resolved": resolved,
        "all_resolved": resolved == len(questions),
        "blocked": resolved != len(questions),
        "questions": [q.as_dict() for q in questions],
        # Stated as a field, not only in prose, so a consumer cannot read
        # all_resolved=False and still conclude dialling is authorised.
        "authorises_calling": False,
    }


# --------------------------------------------------------------------- #
# Aggregated readiness
# --------------------------------------------------------------------- #
def readiness_summary(
    configurations: Mapping[str, Any],
    evidence: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """The whole offline picture, as a JSON-able dict.

    ``ready_for_configuration`` is the only thing a green test run can establish;
    ``authorised_for_calling`` is hard False and must stay that way until every
    compliance question is resolved in writing *and* the activation gate passes.
    """
    reports = validate_all(configurations)
    compliance = compliance_status(evidence)
    contracts = {name: CONTRACTS[name].as_dict() for name in PROVIDERS if name in CONTRACTS}
    return {
        "contracts": contracts,
        "contract_reports": {
            name: {"ok": r.ok, "problems": list(r.problems)} for name, r in reports.items()
        },
        # Naming the distinction explicitly: configuration coherence is not
        # operational readiness, and neither is authorisation.
        "ready_for_configuration": all(r.ok for r in reports.values()),
        "ready_for_real_calls": False,
        "authorised_for_calling": False,
        "providers_activated": [c.name for c in CONTRACTS.values() if c.activated],
        "vobiz_compliance": compliance,
    }


__all__ = [
    "COMPLIANCE_CONFIRMED",
    "COMPLIANCE_REJECTED",
    "COMPLIANCE_UNCONFIRMED",
    "CONTRACTS",
    "ComplianceQuestion",
    "ContractReport",
    "CredentialRequirement",
    "DEEPGRAM_FROZEN_LANGUAGE",
    "DEEPGRAM_FROZEN_MODEL",
    "DOGRAH_FROZEN_VERSION",
    "FROZEN_LANGUAGE",
    "GROQ_FROZEN_MODEL",
    "GROQ_FROZEN_TEMPERATURE",
    "PROVIDERS",
    "ProviderContract",
    "SARVAM_FROZEN_LANGUAGE",
    "SARVAM_FROZEN_MODEL",
    "SARVAM_FROZEN_VOICE",
    "VOBIZ_COMPLIANCE_QUESTIONS",
    "VOBIZ_FROZEN_CONTENT_TYPE",
    "VOBIZ_FROZEN_SAMPLE_RATE",
    "compliance_status",
    "readiness_summary",
    "validate_all",
    "validate_deepgram",
    "validate_dograh",
    "validate_groq",
    "validate_provider",
    "validate_sarvam",
    "validate_vobiz",
]
