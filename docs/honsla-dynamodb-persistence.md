# Honsla owner-scoped persistence boundaries

Honsla durable sessions use mode `honsla_rehearsal`. In DynamoDB mode, the authenticated Supabase `UserContext` is the only source of the owner partition, session IDs are opaque strings, and SQLite is never opened. SQLite remains a development-only compatibility adapter.

## Durable mutation model

Every mutable DynamoDB flow acquires one per-session, hash-bound operation lease. Ordinary transitions complete STATE+OP atomically; recording completion writes STATE+SECTION+OP atomically. Canonical Sarvam STT, local speech analysis, Azure pronunciation evidence, generated scripts, and final reports are checkpointed independently before later provider work. Recovery reconstructs transcript and evidence from immutable SECTION items rather than process memory or a transcript embedded in STATE. Finalization atomically commits lifecycle, REPORT, operation replay, mode/overall progress, and profile actions, so retry cannot double-apply effects.

## Script and item-size boundary

`HONSLA_MAX_SCRIPT_BYTES` defaults to **16,000 UTF-8 bytes** and is the single script limit for pasted text, extracted uploads, generated provider output, persistence, API replay, and the browser editor. The limit is byte-based rather than character-based so multilingual text cannot exceed the DynamoDB serialization budget. Oversized request/upload scripts return HTTP 413; oversized generated scripts and event briefs return HTTP 422. Scripts are never silently truncated. This conservative ceiling leaves room for the event brief and transient operation/finalization checkpoints under the repository's existing 64 KiB serialized STATE ceiling.

Raw uploaded documents and audio are not persisted. Immutable SECTION evidence has its own pre-persistence bound; oversized canonical transcripts are rejected rather than producing an oversized SECTION item.

## Retention and infrastructure boundary

Honsla creates a 90-day `retention_expires_at` timestamp and epoch value in durable session state/metadata and carries the same retention metadata into SECTION and REPORT payloads where the current model permits. These values define application retention intent only.

Physical DynamoDB TTL enablement and any future S3 object lifecycle belong to **infrastructure task #2**. This migration does not provision S3, DynamoDB TTL settings, AWS tables, buckets, or lifecycle policies.
