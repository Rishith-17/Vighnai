# Requirements Document

## Introduction

Honsla Stage-Performance Rehearsal is a free, voice-only practice experience for anchoring, event hosting, speeches, and presentations. A Participant can rehearse a pasted or uploaded script, speak directly without a script, or generate a script from event details. Sarvam provides the canonical speech-to-text transcript for every accepted recording, including English. English script generation and report guidance use the existing Amazon Bedrock integration; Indian-language generation and guidance use a Sarvam text/chat model and are returned in the selected language. Microsoft pronunciation evidence is supplementary, English-only, and optional.

The feature replaces Honsla's generic conversation path with an isolated, durable rehearsal flow. It excludes camera, video, eye contact, posture, and gesture analysis. All listed capabilities are free; the feature contains no payment, login, subscription, premium, or entitlement gate.

## Glossary

- **Honsla_Rehearsal_Service**: The dedicated frontend and backend capability that creates, records, evaluates, and reports stage-performance rehearsal sessions.
- **Participant**: A person using Honsla_Rehearsal_Service.
- **Rehearsal_Session**: A durable stage-performance rehearsal containing a Stage_Format, Selected_Language, Practice_Path, input material, Recording_Sections, and an optional Rehearsal_Report.
- **Stage_Format**: One of `anchoring`, `event_hosting`, `speech`, or `presentation`.
- **Practice_Path**: One of `own_script`, `direct_speaking`, or `generate_script`.
- **Selected_Language**: A language selected from the server-configured Honsla language catalog.
- **Own_Script**: Non-empty rehearsal text supplied by paste or a Supported_Script_File.
- **Supported_Script_File**: A server-configured text-bearing upload format accepted for Own_Script extraction.
- **Event_Brief**: Validated details for generated rehearsal material: Stage_Format, event title, audience, occasion, desired duration, and Selected_Language.
- **Generated_Script**: Rehearsal text produced from an Event_Brief.
- **Recording_Section**: One microphone-audio submission in a Rehearsal_Session, identified by a stable client-generated identifier and content hash.
- **Audio_Ingress_Limit**: Server-configured limits for Recording_Section media type, byte size, duration, and processing time.
- **Sarvam_Transcription_Service**: The sole Sarvam speech-to-text provider for Canonical_Transcript creation.
- **Canonical_Transcript**: The Sarvam_Transcription_Service text for a completed Recording_Section.
- **Bedrock_Text_Service**: The existing Amazon Bedrock text integration used for English generated scripts and reports.
- **Sarvam_Text_Service**: A Sarvam text/chat model integration used for Indian-language generated scripts and reports.
- **Provider_Status**: A controlled operation state of `completed`, `unavailable`, `failed`, or `retryable` with a safe reason.
- **Pronunciation_Evidence**: Optional Microsoft pronunciation-assessment evidence for an English Recording_Section.
- **Rehearsal_Report**: A durable, transcript-grounded evaluation and improvement guide for a Rehearsal_Session.

## Requirements

### Requirement 1: Provide free voice-only stage rehearsal

**User Story:** As a Participant, I want a dedicated stage-performance rehearsal experience, so that I can practice delivery for an audience.

#### Acceptance Criteria

1. WHEN a Participant starts a Rehearsal_Session, THE Honsla_Rehearsal_Service SHALL record the chosen Stage_Format and Selected_Language.
2. WHEN a Participant opens a Rehearsal_Session, THE Honsla_Rehearsal_Service SHALL provide microphone-audio recording, rehearsal text, Canonical_Transcript, evaluation, and guidance capabilities.
3. THE Honsla_Rehearsal_Service SHALL limit performance capture and evaluation inputs to microphone audio and text.
4. WHEN a Participant uses a Honsla_Rehearsal_Service capability, THE Honsla_Rehearsal_Service SHALL provide the capability without payment, login, subscription, premium, or entitlement validation.

### Requirement 2: Offer all rehearsal practice paths

**User Story:** As a Participant, I want to select a preparation path, so that rehearsal matches my available material.

#### Acceptance Criteria

1. WHEN a Participant creates a Rehearsal_Session, THE Honsla_Rehearsal_Service SHALL offer `own_script`, `direct_speaking`, and `generate_script` Practice_Path values.
2. WHEN a Participant selects `own_script`, THE Honsla_Rehearsal_Service SHALL require an Own_Script before accepting a Recording_Section.
3. WHEN a Participant selects `direct_speaking`, THE Honsla_Rehearsal_Service SHALL accept a Recording_Section without an Own_Script.
4. WHEN a Participant selects `generate_script`, THE Honsla_Rehearsal_Service SHALL require a valid Event_Brief before creating a Generated_Script.

### Requirement 3: Accept participant-supplied scripts

**User Story:** As a Participant, I want to paste or upload my script, so that I can rehearse prepared material.

#### Acceptance Criteria

1. WHEN a Participant submits non-empty pasted text within the server-configured character limit, THE Honsla_Rehearsal_Service SHALL store normalized text as the Own_Script.
2. WHEN a Participant uploads a Supported_Script_File within the server-configured file-size and extracted-text limits, THE Honsla_Rehearsal_Service SHALL extract and store normalized non-empty text as the Own_Script.
3. IF pasted text or extracted text is empty after whitespace normalization, THEN THE Honsla_Rehearsal_Service SHALL return a validation status without changing the Own_Script.
4. IF an uploaded file has an unsupported format or exceeds a server-configured limit, THEN THE Honsla_Rehearsal_Service SHALL return a validation status before text extraction.

### Requirement 4: Support direct speaking rehearsal

**User Story:** As a Participant, I want to practice impromptu speaking, so that I can prepare for unscripted stage moments.

#### Acceptance Criteria

1. WHEN a Participant starts a Recording_Section in `direct_speaking`, THE Honsla_Rehearsal_Service SHALL accept the Recording_Section without script text.
2. WHEN a Participant completes a `direct_speaking` Rehearsal_Session with completed Canonical_Transcript content, THE Honsla_Rehearsal_Service SHALL generate a Rehearsal_Report from the completed Canonical_Transcript content.

### Requirement 5: Generate free language-appropriate scripts

**User Story:** As a Participant, I want a free generated script from event details, so that I can rehearse even when I have not drafted material.

#### Acceptance Criteria

1. WHEN a Participant submits a valid English Event_Brief, THE Honsla_Rehearsal_Service SHALL use Bedrock_Text_Service to create a Generated_Script in English.
2. WHEN a Participant submits a valid Indian-language Event_Brief, THE Honsla_Rehearsal_Service SHALL use Sarvam_Text_Service to create a Generated_Script in the Selected_Language.
3. WHEN Honsla_Rehearsal_Service creates a Generated_Script, THE Honsla_Rehearsal_Service SHALL include the Event_Brief Stage_Format, event title, audience, occasion, desired duration, and Selected_Language in the provider request.
4. IF an Event_Brief uses a Selected_Language absent from the server-configured Honsla language catalog, THEN THE Honsla_Rehearsal_Service SHALL return a language-validation status before provider invocation.
5. IF a text provider returns a Provider_Status other than `completed`, THEN THE Honsla_Rehearsal_Service SHALL persist the Event_Brief and expose a retry action when Provider_Status is `retryable`.

### Requirement 6: Validate selected languages at every provider boundary

**User Story:** As a Participant, I want language-specific rehearsal behavior, so that text, transcript, and guidance match my chosen language.

#### Acceptance Criteria

1. WHEN a Participant selects a Selected_Language, THE Honsla_Rehearsal_Service SHALL validate the Selected_Language against the server-configured Honsla language catalog.
2. WHEN Honsla_Rehearsal_Service invokes Sarvam_Transcription_Service, THE Honsla_Rehearsal_Service SHALL pass the language code mapped from Selected_Language.
3. WHEN Honsla_Rehearsal_Service invokes a text provider, THE Honsla_Rehearsal_Service SHALL select Bedrock_Text_Service for English and Sarvam_Text_Service for an Indian language.
4. IF a persisted Rehearsal_Session contains a Selected_Language no longer present in the Honsla language catalog, THEN THE Honsla_Rehearsal_Service SHALL expose a language-unavailable Provider_Status and preserve existing session data.

### Requirement 7: Transcribe every accepted recording with Sarvam

**User Story:** As a Participant, I want one consistent transcript source, so that my report uses a predictable transcription basis.

#### Acceptance Criteria

1. WHEN a Recording_Section passes Audio_Ingress_Limit validation, THE Honsla_Rehearsal_Service SHALL submit the Recording_Section to Sarvam_Transcription_Service using the mapped Selected_Language.
2. WHEN Sarvam_Transcription_Service completes transcription, THE Honsla_Rehearsal_Service SHALL persist the resulting text as the Canonical_Transcript.
3. WHEN a Recording_Section uses English, THE Honsla_Rehearsal_Service SHALL use Sarvam_Transcription_Service as the Canonical_Transcript provider.
4. IF Sarvam_Transcription_Service returns a Provider_Status other than `completed`, THEN THE Honsla_Rehearsal_Service SHALL persist the Provider_Status and preserve the Recording_Section for recovery.

### Requirement 8: Enforce bounded, retry-safe recording ingestion

**User Story:** As a Participant, I want recording retries to be safe, so that network problems do not duplicate work or corrupt rehearsal progress.

#### Acceptance Criteria

1. WHEN a Participant submits a Recording_Section, THE Honsla_Rehearsal_Service SHALL require a stable client-generated Recording_Section identifier and calculate a content hash from accepted audio bytes.
2. WHEN a completed Recording_Section identifier and matching content hash are submitted again, THE Honsla_Rehearsal_Service SHALL return the persisted Recording_Section result without repeating provider work.
3. IF a Recording_Section identifier matches an existing identifier with a different content hash, THEN THE Honsla_Rehearsal_Service SHALL return a conflict status.
4. WHEN a Recording_Section processing lease expires before terminal completion, THE Honsla_Rehearsal_Service SHALL make the Recording_Section eligible for controlled retry.
5. IF a Recording_Section exceeds an Audio_Ingress_Limit, THEN THE Honsla_Rehearsal_Service SHALL reject the Recording_Section before Sarvam_Transcription_Service invocation.
6. THE Honsla_Rehearsal_Service SHALL validate Recording_Section media type, byte size, duration, and processing time against server-configured Audio_Ingress_Limit values.

### Requirement 9: Preserve durable rehearsal state and reports

**User Story:** As a Participant, I want rehearsal progress to survive reloads and retries, so that I can complete or revisit a session safely.

#### Acceptance Criteria

1. WHEN a Recording_Section reaches a terminal Provider_Status, THE Honsla_Rehearsal_Service SHALL durably persist Recording_Section status, Canonical_Transcript when available, provider metadata, and replay data before returning the terminal result.
2. WHEN a Participant reloads an existing Rehearsal_Session, THE Honsla_Rehearsal_Service SHALL restore persisted input material, Recording_Section statuses, and completed Canonical_Transcript content.
3. WHEN a Participant requests completion for a Rehearsal_Session with a completed Rehearsal_Report, THE Honsla_Rehearsal_Service SHALL return the persisted Rehearsal_Report without repeating report generation.
4. WHEN Rehearsal_Report generation is interrupted before terminal completion, THE Honsla_Rehearsal_Service SHALL retain a recoverable processing checkpoint and permit controlled retry.
5. WHEN a Rehearsal_Session includes a Generated_Script, THE Honsla_Rehearsal_Service SHALL retain the Generated_Script for the Rehearsal_Session report and reload response.

### Requirement 10: Produce selected-language reports with truthful evidence

**User Story:** As a Participant, I want guidance in my selected language, so that I can act on the rehearsal report.

#### Acceptance Criteria

1. WHEN completed Canonical_Transcript content is evaluated for an English Rehearsal_Session, THE Honsla_Rehearsal_Service SHALL use Bedrock_Text_Service for Rehearsal_Report evaluation and guidance.
2. WHEN completed Canonical_Transcript content is evaluated for an Indian-language Rehearsal_Session, THE Honsla_Rehearsal_Service SHALL use Sarvam_Text_Service for Rehearsal_Report evaluation and guidance in the Selected_Language.
3. WHEN Honsla_Rehearsal_Service completes a Rehearsal_Report, THE Honsla_Rehearsal_Service SHALL include transcript-grounded delivery feedback, improvement guidance, and Stage_Format feedback in the Selected_Language.
4. IF a report text provider returns a Provider_Status other than `completed`, THEN THE Honsla_Rehearsal_Service SHALL persist the Provider_Status and preserve completed Recording_Section data for recovery.
5. WHEN Honsla_Rehearsal_Service presents a score or assessment value, THE Honsla_Rehearsal_Service SHALL identify the evidence source or derived scoring method for the value.

### Requirement 11: Present optional English pronunciation evidence accurately

**User Story:** As a Participant, I want optional English pronunciation evidence clearly identified, so that I can distinguish measured evidence from unavailable evidence.

#### Acceptance Criteria

1. WHERE a Rehearsal_Session uses English and Pronunciation_Evidence is configured and operational, THE Honsla_Rehearsal_Service SHALL request Pronunciation_Evidence as supplementary evidence without replacing Canonical_Transcript.
2. WHERE a Rehearsal_Session uses English and Pronunciation_Evidence is unavailable, THE Honsla_Rehearsal_Service SHALL expose an unavailable Provider_Status with a controlled reason.
3. WHEN a Rehearsal_Session uses an Indian language, THE Honsla_Rehearsal_Service SHALL omit pronunciation scores and label Pronunciation_Evidence as unsupported for the Selected_Language.
4. THE Honsla_Rehearsal_Service SHALL represent unavailable or unsupported Pronunciation_Evidence as unavailable or unsupported evidence rather than a numeric pronunciation score.

### Requirement 12: Handle audio and provider data with privacy-respecting controls

**User Story:** As a Participant, I want sensitive rehearsal audio handled carefully, so that spoken content is not unnecessarily retained or exposed.

#### Acceptance Criteria

1. WHEN Honsla_Rehearsal_Service processes a Recording_Section, THE Honsla_Rehearsal_Service SHALL retain raw audio only for the configured processing interval and delete temporary audio artifacts after terminal processing.
2. THE Honsla_Rehearsal_Service SHALL exclude raw Recording_Section audio from durable Rehearsal_Session persistence.
3. WHEN Honsla_Rehearsal_Service writes operational logs, THE Honsla_Rehearsal_Service SHALL include only allow-listed operational metadata and safe error codes.
4. WHEN Honsla_Rehearsal_Service returns a Provider_Status to a Participant, THE Honsla_Rehearsal_Service SHALL return a controlled reason that excludes credentials, authorization headers, audio bytes, complete transcript content, and raw provider payloads.
5. THE Honsla_Rehearsal_Service SHALL apply a server-configured retention period to persisted Canonical_Transcript and Rehearsal_Report content.

### Requirement 13: Expose controlled provider recovery states

**User Story:** As a Participant, I want clear recovery information, so that I know whether a failed rehearsal action can be retried.

#### Acceptance Criteria

1. WHEN a provider-backed operation reaches a terminal outcome, THE Honsla_Rehearsal_Service SHALL expose Provider_Status of `completed`, `unavailable`, `failed`, or `retryable`.
2. WHEN a provider-backed operation has Provider_Status `retryable`, THE Honsla_Rehearsal_Service SHALL expose a retry action that preserves associated Rehearsal_Session input data.
3. WHEN a provider-backed operation has Provider_Status `unavailable` or `failed`, THE Honsla_Rehearsal_Service SHALL expose the controlled reason and retry availability.
4. IF a provider-backed operation fails after a durable input checkpoint, THEN THE Honsla_Rehearsal_Service SHALL retain the durable input checkpoint for later recovery.

### Requirement 14: Protect the feature with regression coverage

**User Story:** As a service owner, I want automated regression coverage, so that free access, language routing, durability, and truthful reporting remain reliable.

#### Acceptance Criteria

1. THE Honsla_Rehearsal_Service SHALL provide automated tests for the three Practice_Path values without payment, login, subscription, premium, or entitlement fixtures.
2. THE Honsla_Rehearsal_Service SHALL provide automated tests for Own_Script paste, Supported_Script_File validation, Event_Brief validation, and unsupported Selected_Language handling.
3. THE Honsla_Rehearsal_Service SHALL provide automated tests that confirm English generated scripts and reports route to Bedrock_Text_Service and Indian-language generated scripts and reports route to Sarvam_Text_Service.
4. THE Honsla_Rehearsal_Service SHALL provide automated tests that confirm every supported Selected_Language routes Recording_Section transcription to Sarvam_Transcription_Service.
5. THE Honsla_Rehearsal_Service SHALL provide automated tests for matching-request replay, conflicting-request rejection, interrupted-operation recovery, Audio_Ingress_Limit rejection, Provider_Status representation, and raw-audio non-persistence.
6. THE Honsla_Rehearsal_Service SHALL provide automated tests that confirm unavailable or unsupported Pronunciation_Evidence is not represented as a numeric pronunciation score and does not replace Canonical_Transcript.
