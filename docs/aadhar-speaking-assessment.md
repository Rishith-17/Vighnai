# Aadhar speaking assessment

Aadhar keeps the existing speaking workflow and Sarvam `saaras:v3` transcription. Azure Speech is an optional, server-side acoustic evidence provider for unscripted Pronunciation Assessment. A missing or failed Azure configuration never replaces the Sarvam transcript and does not prevent communication coaching.

## Architecture

For every accepted recording section:

1. The browser creates one stable `client_section_id` and uploads the original WebM recording.
2. The backend validates the session, file type, byte limit, ID, and SHA-256 request hash.
3. A durable section lease is claimed before provider calls. A completed matching request returns its cached response; the same ID with different bytes returns HTTP 409.
4. Sarvam runs first and remains the canonical transcript. Silence/noise is stored as an ignored replay and Azure is not called.
5. Meaningful original audio is converted temporarily to mono, 16 kHz, 16-bit PCM WAV and sent to Azure's unscripted assessment.
6. Local speech metrics, normalized Azure evidence, and the replay response are persisted. Raw audio and temporary files are not retained.
7. Finish rehydrates all completed sections from SQLite, applies evidence-weighted aggregation, asks the existing LLM for transcript-grounded communication coaching and vocabulary cards, and atomically persists the final report and progress projections.

The main implementation files are:

- `src-python/app/routes/fundamentals.py` — HTTP validation, Sarvam gate, provider fallback, and vocabulary save endpoint.
- `src-python/app/aadhar_store.py` — section claims, leases, hashes, replay, rehydration, and atomic finalization.
- `src-python/app/audio_normalization.py` — bounded FFmpeg conversion and temporary-file cleanup.
- `src-python/app/azure_pronunciation.py` — real Azure SDK integration and aggregation.
- `src-python/app/engines/fundamentals.py` and `strict_scorer.py` — durable final report and communication coaching.
- `src/components/FundamentalsView.tsx` and `src/hooks/usePushToTalk.ts` — recording/final-stop coordination.
- `src/components/StrictReportView.tsx` — Aadhar-only pronunciation, communication-dimension, and vocabulary panels.

## Installation

FFmpeg must be installed and available on `PATH`. From `src-python`, install the pinned dependencies:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

The Azure package is pinned to:

```text
azure-cognitiveservices-speech==1.51.2
```

## Server configuration

Keep these values only in `src-python/.env` or the server environment. Never add them to Vite variables or browser code.

```dotenv
SARVAM_API_KEY=<server-side Sarvam key>
AZURE_SPEECH_KEY=<server-side Azure Speech resource key>
AZURE_SPEECH_REGION=eastus
AZURE_SPEECH_ENDPOINT=https://eastus.api.cognitive.microsoft.com/
AZURE_SPEECH_LOCALE=en-US
AZURE_SPEECH_TIMEOUT_SECONDS=45
FUNDAMENTALS_MAX_AUDIO_BYTES=26214400
FUNDAMENTALS_MAX_AUDIO_SECONDS=180
```

`AZURE_SPEECH_ENDPOINT` is optional; when blank, the SDK uses the subscription and region. Leaving `AZURE_SPEECH_KEY` blank deliberately disables acoustic assessment while preserving Sarvam and the rest of Aadhar.

Use the project's existing Azure Speech resource on Standard S0. Do not configure Azure Marketplace “Speech AI,” and do not put Azure credentials in frontend requests or bundles.

### Locale and accent interpretation

Azure Prosody is currently supported for `en-US`, so Aadhar uses that locale operationally. This is a provider-model limitation, not a request to imitate an American accent. Coaching must focus on international intelligibility, articulation, pacing, rhythm, and clarity without treating an Indian or other natural accent as a defect.

## Azure assessment configuration

The production adapter uses:

- empty reference text for **unscripted** assessment;
- `HundredMark` grading;
- `Phoneme` granularity;
- `enable_miscue=False`;
- Prosody assessment enabled;
- continuous recognition rather than the short-audio REST API.

Azure recognition text is stored as `azure_recognition_text` and displayed as supporting provider evidence only. It never overwrites the Sarvam transcript.

## API additions

### Record a section

`POST /api/fundamentals/message` remains multipart form data:

- `audio`: the recording;
- `session_id`: current Aadhar session ID;
- `client_section_id`: 1–128 URL-safe characters. Current clients generate a UUID and retain it for transport retries.

The compatible response keeps the original metric fields and adds:

```json
{
  "recorded": true,
  "replayed": false,
  "client_section_id": "a-stable-uuid",
  "user_text": "Canonical Sarvam transcript",
  "word_count": 84,
  "duration_seconds": 38.4,
  "words_per_minute": 131.2,
  "pace_verdict": "good",
  "filler_count": 2,
  "pronunciation": {
    "status": "available",
    "accuracy_score": 82.6,
    "fluency_score": 76.2,
    "prosody_score": 73.8,
    "pronunciation_score": 78.1,
    "azure_recognition_text": "Separate supporting text",
    "assessed_word_count": 80,
    "assessed_phoneme_count": 271,
    "assessed_duration_seconds": 37.9,
    "included_sections": [],
    "excluded_sections": [],
    "difficult_words": []
  }
}
```

An Azure failure uses `status: "unavailable"` and a controlled `reason`; it is not represented as a zero score.

### Finish

`POST /api/fundamentals/{session_id}/finish` is idempotent after completion and returns a version-2 report. New optional fields are:

- `pronunciation_assessment`;
- `communication_dimensions`;
- `vocabulary_recommendations`;
- `payload_version`.

`overall_score` is **Overall Communication**. Azure pronunciation is separate and is not blended into this headline value. The pronunciation category is populated only from Azure `PronScore` (with Accuracy as fallback); it is `null` when no usable Azure evidence exists.

### Save vocabulary

`POST /api/fundamentals/vocabulary` accepts one explicit recommendation card:

```json
{
  "source_type": "transcript_replacement",
  "original_phrase": "very good at solving problems",
  "suggested_term": "adept at problem-solving",
  "simple_meaning": "highly skilled at solving problems",
  "relevance": "more precise professional wording",
  "topic_example": "I am adept at solving production reliability problems.",
  "usage_warning": "Use it only when supported by an example."
}
```

It reuses the existing `Vocabulary` table and returns `saved` and `already_saved`. The report never auto-saves recommendations.

## Aggregation rules

Only completed, meaningful sections participate:

- Accuracy is weighted by assessed phoneme count; assessed word count is the fallback denominator.
- Fluency and Prosody are weighted by Azure-assessed duration.
- Pronunciation Score is retained as provider evidence but is not blended into Overall Communication.
- Unavailable sections are excluded from the corresponding denominator and listed separately.
- Difficult words are deduplicated while retaining section provenance.
- Missing evidence is unknown/unavailable, never zero.
- Assessment eligibility is shared between scoring and completion: at least 220 words **or** at least 120 seconds of measured speaking evidence.

## Persistence and migration

`AadharSessionState` and `AadharSection` are created through SQLAlchemy metadata. Existing SQLite databases are upgraded by the project's idempotent `_upgrade_sqlite_schema()` startup path. `StrictReport` now stores metrics, pronunciation evidence, vocabulary recommendations, and the complete report payload. Legacy reports remain readable because all new report fields are optional.

A unique `(session_id, client_section_id)` constraint plus SHA-256 request hash prevents ordinary duplicate provider work. Leases recover interrupted processing and finalization checkpoints prevent repeated LLM scoring. Azure does not provide a transactional idempotency key, so a hard process failure after Azure accepts audio but before its checkpoint is committed leaves a narrow duplicate-billing window; normal network retries and completed replays do not.

## Privacy and observability

- Raw audio is held only in request memory and temporary normalization files; temporary directories are deleted in `finally` cleanup.
- Raw audio is not stored in SQLite.
- Logs allow only event name, session ID, section ID, status, safe error code, and attempt metadata.
- Keys, authorization headers, audio bytes, full transcripts, and raw Azure SDK payloads are not logged.
- Provider failures return controlled reasons such as `credentials_absent`, `conversion_error`, `timeout`, or `provider_error`.
- A production retention policy should still cover stored Sarvam/Azure text and normalized evidence.

Microsoft documents real-time speech input as not retained after processing. Review the current [Speech privacy documentation](https://learn.microsoft.com/en-us/legal/cognitive-services/speech-service/speech-to-text/data-privacy-security) for deployment-specific obligations.

## Cost behavior

Sarvam meaningful-speech gating runs before Azure, so silence and unusable recordings do not incur pronunciation calls. Completed section replay does not call either provider again. Prosody may be charged as an enhanced Speech feature in addition to baseline speech processing. Prices vary by agreement and region; check the current [Azure Speech pricing page](https://azure.microsoft.com/en-us/pricing/details/speech/) and Azure calculator rather than relying on hardcoded estimates.

## Validation

Run all backend tests:

```powershell
Set-Location "src-python"
.\.venv\Scripts\python.exe -m pytest -q
```

Run frontend tests and build from the repository root:

```powershell
npm test -- --run
npm run build
```

### Opt-in real Azure audio test

This test makes a real provider request and transmits the selected audio to Azure. Use only a consented, non-sensitive local fixture and valid server-side credentials:

```powershell
$env:RUN_REAL_AZURE_PRONUNCIATION_TEST = "1"
$env:AZURE_PRONUNCIATION_TEST_AUDIO = "C:\path\to\consented-sample.webm"
Set-Location "src-python"
.\.venv\Scripts\python.exe -m pytest tests\test_aadhar_upgrade.py -k real_azure -v
```

Without the opt-in flag, the network test is skipped. Mocked SDK tests still verify empty reference text, phoneme granularity, HundredMark grading, Prosody enablement, continuous recognition, normalization, and transcript separation.

## Troubleshooting

- **`credentials_absent`** — set `AZURE_SPEECH_KEY` and verify `AZURE_SPEECH_REGION=eastus`; Aadhar otherwise continues in fallback mode.
- **`sdk_unavailable`** — reinstall the pinned backend dependencies in the active virtual environment.
- **`conversion_error`** — verify `ffmpeg -version`, supported input type, size limit, and duration limit.
- **`timeout`** — confirm network access and Azure resource health; increase the bounded timeout only after measuring normal latency.
- **HTTP 409 for a section** — do not reuse a `client_section_id` for different audio. Generate a new UUID for a new capture.
- **Pronunciation unavailable but report succeeds** — expected fallback behavior; communication metrics and Sarvam transcript remain valid.
- **Prosody missing** — verify the configured locale is `en-US`, SDK version is pinned, and the resource supports Pronunciation Assessment.

Official implementation references:

- [Pronunciation Assessment guide](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/how-to-pronunciation-assessment)
- [Pronunciation and Prosody language support](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/language-support?tabs=pronunciation-assessment)
- [Azure Speech SDK](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/speech-sdk)
- [Short-audio REST limits](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/rest-speech-to-text-short)

Content based on external documentation was rephrased for licensing compliance.