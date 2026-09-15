# Design Document: Honsla Stage-Performance Rehearsal

## Overview

Honsla becomes a dedicated, free, voice-only stage-performance rehearsal mode rather than using the generic `conversation` route and `useRealtimeConversation` loop. The feature supports anchoring, event hosting, speeches, and presentations through three free paths:

1. **Own script** — paste text or upload a supported text-bearing document.
2. **Direct speaking** — record an impromptu rehearsal without script material.
3. **Generate script** — submit an event brief and receive a free rehearsal script.

Every accepted recording is transcribed by Sarvam. English generation and reports use the existing `app.llm_client` Bedrock client. Indian-language generation and reports use a new server-side Sarvam chat client. Azure/Microsoft pronunciation assessment remains an optional supplementary source for English only; it does not replace Sarvam text and never yields a fabricated Indian-language pronunciation score.

The design deliberately does not add payments, authentication, subscriptions, premium flags, entitlement checks, camera/video capture, or visual-performance evaluation. It also leaves Aadhar/Fundamentals unchanged. Honsla adopts the proven Aadhar durable-section pattern, but owns separate models, route contracts, storage helpers, and frontend state.

### Research findings

- Existing [Aadhar speaking assessment documentation](../../../docs/aadhar-speaking-assessment.md) establishes the local reference pattern: bounded multipart ingress, content-hash replay, durable leases/checkpoints, Sarvam canonical transcripts, optional Azure evidence, safe logging, and no raw-audio persistence.
- `app.audio_transcribe.transcribe_audio` currently hardcodes `en-IN`; the shared boundary must accept a validated language code so Honsla does not silently transcribe Indian-language recordings as English.
- `app.llm_client.LLMClient` already supplies a synchronous Bedrock text interface, while `app.sarvam_client.SarvamClient` has STT/TTS only. A distinct server-side Sarvam chat adapter is required.
- Sarvam documents chat completions and Indian-language support through its [chat API overview](https://docs.sarvam.ai/api/api-guides-tutorials/chat-completion/overview) and [chat completion reference](https://docs.sarvam.ai/api-reference-docs/chat/chat-completions). The adapter should use Sarvam’s documented API contract rather than browser requests.
- Azure’s [pronunciation assessment guidance](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/how-to-pronunciation-assessment) remains the implementation reference for the existing optional English evidence path. Honsla uses no Azure pronunciation call outside its explicitly eligible English branch.

Content based on external documentation was rephrased for compliance with licensing restrictions.

## Architecture

```mermaid
flowchart LR
  UI[HonslaRehearsalView] --> API[Dedicated /api/honsla routes]
  API --> VAL[Validation and ingress boundary]
  API --> STORE[Honsla durable store]
  VAL --> STT[Sarvam STT]
  API --> TEXT{Selected language}
  TEXT -->|English| BR[Bedrock text service]
  TEXT -->|Indian language| SC[Sarvam chat service]
  VAL --> AZ{English and Azure available?}
  AZ -->|Yes| AP[Azure pronunciation]
  AZ -->|No| UNSUP[Unavailable or unsupported evidence]
  STORE --> DB[(SQLite durable state)]
  API --> UI
```

### Session lifecycle

1. The UI validates the selected Stage_Format, Selected_Language, and Practice_Path, then creates a `Rehearsal_Session` using `POST /api/honsla/start`.
2. For `own_script`, a paste or upload endpoint validates and checkpoints `Own_Script`. For `generate_script`, an Event_Brief endpoint validates the brief, claims the generation operation, dispatches to the language-selected text provider, checkpoints the generated script, and returns a replay-safe result.
3. The UI records one section at a time through a Honsla-specific push-to-talk hook. It creates and retains one UUID-like `client_section_id` while transport retries occur.
4. `POST /api/honsla/message` validates media before reading beyond the configured cap, calculates SHA-256 for accepted bytes, claims a durable section lease, and serves a completed matching replay before calling any provider.
5. The route calls Sarvam STT using the validated language mapping. It checkpoints the transcript immediately. Meaningful speech then receives local delivery metrics. Only eligible English recordings invoke the existing Azure adapter; Sarvam remains the canonical transcript.
6. The route commits section status, evidence, cumulative transcript, and sanitized replay response atomically. Raw audio remains request-memory or temporary normalization input only.
7. `POST /api/honsla/{session_id}/finish` leases finalization. It rehydrates durable sections, selects the report provider by Selected_Language, checkpoints the normalized report payload before final effects, and atomically saves the report for replay.
8. State reload reads only durable input, generated script, sections, canonical transcripts, evidence states, and report. It does not reconstruct state from in-memory engine maps.

### Design decisions

| Decision | Rationale |
|---|---|
| Dedicated mode, route, view, state, and database tables | Honsla has materially different inputs, report semantics, languages, and durable recovery needs from generic conversation. This prevents regressions to Baatcheet and Aadhar. |
| Shared `audio_transcribe` accepts validated language code | Retains one Sarvam STT/chunking implementation while fixing the hard-coded `en-IN` boundary. Existing callers pass `en-IN` explicitly to preserve behavior. |
| Honsla-owned durable store modeled after Aadhar | Supplies established replay/lease/finalization mechanisms without coupling or migrating Fundamentals data. |
| Provider routing at a single service boundary | Makes English/Indian language selection testable and prevents provider logic from leaking into routes or UI. |
| Structured report payload with provenance | Separates derived delivery observations, transcript-grounded model guidance, and Azure evidence so unsupported evidence cannot masquerade as a score. |
| No identity or monetization concepts | Satisfies the free-now product decision and reduces state, external dependencies, and accidental access gating. |

## Components and Interfaces

### Frontend

| Component | Responsibility |
|---|---|
| `HonslaRehearsalView` | Replaces the generic Honsla launch target; owns setup, practice, provider state, and report stages. Displays only audio/text controls. |
| `HonslaSetupForm` | Collects Stage_Format, Selected_Language, Practice_Path, script source, or Event_Brief. Applies client-side validation matching server limits. |
| `HonslaScriptPanel` | Pasts/uploads Own_Script or requests Generated_Script; retains server response for reload/retry. |
| `useHonslaRecorder` | Uses push-to-talk audio capture; generates one stable section ID per capture and retries the same multipart request safely. |
| `HonslaPracticePanel` | Shows current script, section recorder, canonical transcripts, safe provider state, and retry controls. |
| `HonslaReportView` | Renders selected-language guidance, source-labeled score/evidence cards, and an explicit unsupported/unavailable pronunciation state. |
| `src/api.ts` additions | Typed start, script, generate, record, state, retry, and finish request/response functions. |

`MODE_REGISTRY.confidence` remains the Honsla navigation identity and label but changes from `launch: "conversation"` to `launch: "screen"`. `App.tsx` routes the mode to `HonslaRehearsalView`; generic `ConversationView`, `useRealtimeConversation`, and `/api/conversation` retain their generic behavior.

### Backend route surface

All routes remain server-side and return safe errors only.

| Endpoint | Input | Result |
|---|---|---|
| `POST /api/honsla/start` | `stage_format`, `selected_language`, `practice_path` | Durable session, language metadata, allowed next action. |
| `POST /api/honsla/{id}/script` | Paste text or bounded multipart Supported_Script_File | Persisted Own_Script or validation error. |
| `POST /api/honsla/{id}/generate-script` | Event_Brief with stable operation ID | Generated_Script or durable Provider_Status. |
| `POST /api/honsla/message` | Multipart audio, `session_id`, `client_section_id` | Canonical transcript, local metrics, evidence status, replay marker. |
| `GET /api/honsla/{id}/state` | Session ID | Rehydrated input, sections, provider statuses, report when complete. |
| `POST /api/honsla/{id}/retry/{operation}` | A retryable script, section, or report operation | Existing durable operation resumes or replays. |
| `POST /api/honsla/{id}/finish` | Session ID | Idempotent Rehearsal_Report or recoverable failure state. |

Routes validate all IDs, enum values, language membership, file types, byte limits, text limits, and operation state before provider invocation. Routes map malformed requests to 400/422, ID/hash conflicts and active leases to 409, ingress-size violations to 413, and controlled provider states to stable response bodies rather than raw exceptions.

### Language and provider services

```python
class HonslaLanguageCatalog:
    def validate(selected_language: str) -> HonslaLanguage: ...
    def sarvam_stt_code(language: HonslaLanguage) -> str: ...
    def text_provider(language: HonslaLanguage) -> Literal["bedrock", "sarvam"]: ...
    def pronunciation_eligibility(language: HonslaLanguage) -> Literal["eligible", "unsupported"]: ...

class HonslaTextService:
    def generate_script(self, brief: EventBrief) -> GeneratedScriptResult: ...
    def evaluate_report(self, session: RehearsalSnapshot) -> RehearsalReportResult: ...

class SarvamChatClient:
    async def complete(self, messages: list[dict], *, model: str, max_tokens: int, temperature: float) -> str: ...
```

`HonslaLanguageCatalog` is the only source of language/provider routing. It contains the initially configured English and supported Indian-language entries. It stores a display name, Sarvam STT BCP-47 code, text provider, report output language instruction, and pronunciation eligibility. The catalog is server-owned; unknown languages never reach a provider.

`HonslaTextService` selects the existing `LLMClient.single_prompt` for English and `SarvamChatClient.complete` for Indian languages. It builds bounded structured prompts and parses a strict JSON response schema. Provider response parsing failures normalize to safe `retryable` or `failed` statuses, with raw response bodies excluded from persistence and client output.

`SarvamChatClient` uses the same server-only `SARVAM_API_KEY`, base URL configuration, bounded timeout, and safe error normalization pattern as `SarvamClient`. It adds model and timeout settings in `app.config`; it does not expose a browser key. The precise model name is configuration, enabling provider-supported model changes without code routing changes.

`transcribe_audio(audio_bytes, filename, language_code)` becomes language-aware. Existing callers provide `"en-IN"`; Honsla supplies the catalog mapping. Chunked calls reuse the same `language_code` value. `is_meaningful_utterance` must become Unicode-aware so valid Indian-language speech is not rejected by an ASCII-only letter check.

### Durable operation services

`honsla_store.py` follows Aadhar’s separated section/finalization mechanism:

- `create_session_with_state`: creates base Session plus `HonslaSessionState` atomically.
- `claim_script_generation` / `complete_script_generation` / `release_script_generation`: use an operation lease and event-brief hash for retry-safe generation.
- `claim_section` / `checkpoint_transcript` / `checkpoint_analysis` / `complete_section` / `release_section`: serialize recording work, replay completed matching submissions, and retain checkpoints after recoverable errors.
- `claim_finalization` / `checkpoint_finalization` / `finalize_session` / `release_finalization`: ensure at-most-once durable report effects despite provider retries or server restarts.

No raw audio column exists. Hashes identify retry equivalence, while durable payloads contain only validated text, normalized evidence, safe status, and sanitized response fields.

### Report and evidence interface

```typescript
interface PronunciationEvidence {
  eligibility: "eligible" | "unsupported";
  status: "available" | "unavailable" | "unsupported";
  reason?: SafeProviderReason;
  source: "azure_speech" | null;
  pronunciationScore?: number;
  accuracyScore?: number;
  fluencyScore?: number;
  prosodyScore?: number;
}

interface ScoreWithProvenance {
  value: number | null;
  source: "derived_local_metric" | "bedrock_text_evaluation" | "sarvam_text_evaluation" | "azure_speech" | null;
  status: "available" | "unavailable" | "unsupported";
}

interface HonslaReport {
  reportLanguage: string;
  stageFormat: StageFormat;
  transcriptSummary: string;
  strengths: string[];
  deliveryFeedback: string[];
  improvementGuidance: string[];
  stageFormatFeedback: string[];
  scorecards: Record<string, ScoreWithProvenance>;
  pronunciationEvidence: PronunciationEvidence;
  providerStatus: ProviderStatus;
}
```

All generated report fields are validated and bounded before persistence. Azure values appear only under `pronunciationEvidence` and an Azure-provenance scorecard. English with unavailable Azure configuration shows `unavailable` and no numeric pronunciation value. Every Indian-language report has `eligibility: "unsupported"`, `status: "unsupported"`, `source: null`, and no numeric pronunciation fields.

## Data Models

Existing generic `Session` remains the parent session record with `session_type="honsla_rehearsal"`. New SQLite/SQLAlchemy records are Honsla-specific and created through the existing idempotent schema-upgrade path.

| Model | Core fields | Constraints and purpose |
|---|---|---|
| `HonslaSessionState` | `session_id`, `stage_format`, `selected_language`, `practice_path`, `own_script`, `event_brief`, `generated_script`, `operation_kind`, `operation_token`, `operation_expires_at`, `finalization_status`, `finalization_payload`, `final_report`, `state_version` | One row per session; tracks setup, in-flight ownership, report replay, and lightweight session state. |
| `HonslaRecordingSection` | `session_id`, `client_section_id`, `request_sha256`, `status`, `claim_token`, `lease_expires_at`, `attempts`, `canonical_transcript`, `local_metrics`, `pronunciation_evidence`, `provider_status`, `safe_error`, `replay_response` | Unique `(session_id, client_section_id)`; does not contain audio bytes. |
| `HonslaScriptOperation` | `session_id`, `client_operation_id`, `brief_sha256`, `status`, `claim_token`, `lease_expires_at`, `provider_status`, `safe_error`, `replay_response` | Unique `(session_id, client_operation_id)`; prevents repeated generation on retry. |
| `HonslaReport` or namespaced `StrictReport` payload | `session_id`, `mode`, `report_payload`, `report_language`, `provider_metadata`, `retention_expires_at` | One compatible report per session; preserves report provenance and scheduled retention metadata. |

A one-time migration adds required tables and indexes without altering Aadhar/Fundamentals tables. Retention cleanup removes expired transcript/report text according to server configuration and leaves non-sensitive aggregate operation metadata required for replay/audit semantics.

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system-essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

Correctness coverage reflection: provider routing requirements are consolidated into Property 1; all unsupported-language checks are consolidated there. Indian-language and unavailable-pronunciation assertions combine into Property 6. Hash determinism and conflicting reuse combine into Property 4. This removes duplicated properties while retaining a unique validation target for every pure, variable-input behavior identified in prework.

### Property 1: Validated language routing is deterministic

For all language inputs and valid script-generation, transcription, or report requests, a language in the Honsla language catalog SHALL map to its configured Sarvam STT code and exactly one configured text provider, English SHALL map to Bedrock_Text_Service, each supported Indian language SHALL map to Sarvam_Text_Service, and a language outside the catalog SHALL be rejected before any provider invocation.

**Validates: Requirements 5.1, 5.2, 5.4, 6.1, 6.2, 6.3, 7.1, 10.1, 10.2**

### Property 2: Own-script normalization preserves valid content and rejects empty content

For all non-whitespace bounded pasted script strings, storing an Own_Script SHALL produce a non-empty normalized value; for all whitespace-only bounded strings, storing an Own_Script SHALL return validation status and preserve the prior stored script.

**Validates: Requirements 3.1, 3.3**

### Property 3: Generated-script requests preserve validated brief fields

For all valid bounded Event_Briefs, the normalized provider request SHALL contain the same Stage_Format, event title, audience, occasion, desired duration, and Selected_Language values supplied in the Event_Brief.

**Validates: Requirements 5.3**

### Property 4: Recording request identity is deterministic and conflict-safe

For all Recording_Section identifiers and audio byte sequences, identical byte sequences SHALL produce the same content hash and be replay-eligible after completion; for all unequal byte sequences submitted with the same identifier, the second request SHALL receive conflict status.

**Validates: Requirements 8.1, 8.2, 8.3**

### Property 5: Normalized report data retains required content and provenance

For all provider-shaped report payloads that satisfy the report schema, normalized Rehearsal_Report data SHALL contain delivery feedback, improvement guidance, Stage_Format feedback, the requested report language, and provenance for every available displayed numeric assessment.

**Validates: Requirements 10.3, 10.5**

### Property 6: Unsupported or unavailable pronunciation has no numeric score

For all supported Indian languages and all unavailable English pronunciation outcomes, the normalized Pronunciation_Evidence SHALL have `unsupported` or `unavailable` status respectively and SHALL contain no numeric pronunciation, accuracy, fluency, or prosody score; Canonical_Transcript content SHALL remain unchanged.

**Validates: Requirements 11.2, 11.3, 11.4**

### Property 7: Durable recording records never contain raw audio

For all accepted audio byte sequences and terminal Recording_Section outcomes, the durable recording row and sanitized replay response SHALL contain the request hash and allowed text/evidence fields but SHALL not contain the original audio byte sequence.

**Validates: Requirements 12.2**

### Property 8: Logging and safe errors exclude untrusted payload fields

For all operational metadata maps and provider error payloads, emitted Honsla operational logs and participant-visible safe errors SHALL contain only allow-listed metadata and controlled safe reasons, excluding credentials, authorization headers, audio bytes, full transcript content, and raw provider payloads.

**Validates: Requirements 12.3, 12.4**

## Error Handling

| Condition | Durable state | Participant response | Retry behavior |
|---|---|---|---|
| Invalid language, path, brief, file, media type, or ID | No provider operation created | Validation status and field-safe message | Correct input and resubmit. |
| Audio over byte/duration limit | No STT call; optional rejected-attempt metric only | 413 with configured-limit message | Record a smaller section. |
| Matching completed section retry | Completed replay response | `replayed: true` | No provider call. |
| Same section ID with differing audio | Existing record unchanged | 409 conflict | Create a new section ID. |
| Sarvam STT timeout/unavailability | Section remains pending/retryable with safe code; any transcript checkpoint retained | `retryable` or `unavailable` | Retry the same section ID and bytes. |
| Azure unavailable for eligible English | Section completes with unavailable evidence | Canonical transcript and report continue; no numeric Azure score | No required retry. |
| Indian language pronunciation request | No Azure call | `unsupported` evidence label; no score | Not retryable until language eligibility changes. |
| Text generation/report provider failure | Brief/sections and checkpointed payload retained | Safe Provider_Status and retry availability | Resume same claimed operation after lease/release. |
| Process restart during operation | Lease eventually expires; checkpoints retained | Processing/retryable state | Controlled retry claims expired work. |
| Retention expiration | Text/report content removed by policy | Session history shows retention-expired state | No restoration from deleted data. |

All exception mapping is centralized so raw HTTP bodies, provider response data, keys, headers, and transcript content never reach logs or response errors. The frontend shows an accessible status card with a retry button only for `retryable` operations.

## Testing Strategy

The feature has a significant pure logic layer (language routing, input normalization, request identity, report normalization, evidence provenance, and safe metadata filtering), so property-based testing applies there. It does not apply to visual rendering, audio providers, Azure availability, browser capture, file parser libraries, or SQLite/route wiring; those use focused example, integration, or smoke tests.

### Unit and property tests

- Add `hypothesis==6.131.8` to backend development dependencies and use Hypothesis for Python pure-logic tests with at least 100 examples per property.
- Implement one property test per numbered Correctness Property. Tag each test with `Feature: honsla-stage-performance-rehearsal, Property N: <property title>`.
- Unit-test validation boundaries: path prerequisites, file extension/type/size, media type, duration, safe status mapping, and UI availability of the three free paths.
- Unit-test `audio_transcribe` language propagation and Unicode-aware meaningful-speech detection while retaining existing English behavior.

### Integration tests with provider mocks

- Route tests use temporary SQLite state and mocked Sarvam STT, Sarvam chat, Bedrock, and Azure adapters.
- Cover start/reload, own-script extraction fixtures, generated-script checkpoint and replay, audio cap enforcement before provider invocation, matching replay, hash conflict, lease expiry, STT failure/retry, report finalization replay, and raw-audio absence from durable records.
- Cover English and one configured Indian-language representative route for STT and text routing. Verify Sarvam is canonical for English too.
- Cover Azure available and unavailable English responses, plus Indian-language unsupported evidence with no numeric score.
- Frontend tests render setup and provider-state surfaces and verify Honsla’s specialized flow does not invoke generic conversation APIs.

### Smoke and regression commands

Use single-run commands only:

```powershell
Set-Location "src-python"
.\.venv\Scripts\python.exe -m pytest -q
```

```powershell
npm test -- --run
npm run build
```

Property tests use at least 100 generated examples each. Network calls remain mocked by default. Any opt-in real-provider test requires explicit consented non-sensitive audio and server-side credentials; it is not part of the standard suite.
