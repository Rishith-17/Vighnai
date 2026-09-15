# Eloquence DynamoDB Data Model

## Design Philosophy

The launch model uses one operationally coupled Standard table per environment because every application record has the same backup, retention, encryption, and verified-user authorization boundary. The verified Supabase `sub` is the identifying parent for every item. Session metadata, mutable state, operations, transcript fragments, and reports are separate items to isolate update rates and bound item size. No request-path Scan and no cross-user GSI are allowed.

## Table Design: EloquenceData

Production physical names are `eloquence-staging` and `eloquence-production`; local validation uses `EloquenceData`.

| pk | sk | entity_type | Representative attributes |
|---|---|---|---|
| `USER#user-a` | `PROFILE` | `profile` | `version`, `onboarding_completed`, preferences |
| `USER#user-a` | `SESSION#01J...#META` | `session_meta` | mode, status, timestamps, capability hash |
| `USER#user-a` | `SESSION#01J...#STATE` | `session_state` | version, bounded engine state, finalization status |
| `USER#user-a` | `SESSION#01J...#OP#turn-1` | `operation` | request hash, lease, status, replay response |
| `USER#user-a` | `SESSION#01J...#TURN#000000000001#turn-1` | `turn` | role/text/evidence/timestamp |
| `USER#user-a` | `SESSION#01J...#REPORT` | `report` | canonical score/report payload |
| `USER#user-a` | `SESSION_LIST#interview#completed#8299999999999#01J...` | `session_list` | per-mode recent-session projection |
| `USER#user-a` | `SESSION_INDEX#8299999999999#01J...` | `session_list` | cross-mode index plus bounded score summary |
| `USER#user-a` | `SESSION#01J...#FEEDBACK` | `feedback` | coaching analysis for free-form dialogue modes |
| `USER#user-a` | `PROGRESS#MODE#interview` | `progress` | attempts, completions, score aggregates |
| `USER#user-a` | `VOCAB#<sha256>` | `vocabulary` | normalized word, examples, mastery |
| `USER#user-a` | `ARTIFACT#01J...` | `artifact` | status, checksum, S3 key, content type |
| `USER#user-a` | `EVENT#8299999999999#01J...` | `telemetry` | allow-listed event/mode/source, TTL |

- **Partition key:** `pk` (String), always `USER#<verified Supabase sub>`. It is never accepted from a request payload.
- **Sort key:** `sk` (String), a documented composite string because base tables support one range-key attribute.
- **Capacity:** Standard table, provisioned 5 RCU / 5 WCU initially; Application Auto Scaling may range only from 5 to 25 for each dimension during beta.
- **Encryption:** AWS-owned key for the initial private beta; TLS in transit.
- **TTL attribute:** `expires_at` (epoch seconds), present only on retention-bound records.
- **Point-in-time recovery:** Deferred for cost-controlled staging; required before broad real-user production launch.
- **Streams:** Disabled until a concrete consumer is approved.
- **GSIs/LSIs:** None. This eliminates index write amplification and prevents accidental cross-user access paths.

## Sort-Key Taxonomy

| Prefix | Purpose | Typical / maximum item size |
|---|---|---:|
| `PROFILE` | Profile and onboarding | 1-4 / 8 KiB |
| `SESSION#<id>#META` | Canonical session metadata | 2-4 / 8 KiB |
| `SESSION#<id>#STATE` | Bounded engine state/checkpoint | 8-32 / 64 KiB |
| `SESSION#<id>#OP#<clientId>` | Lease/idempotency/replay record | 1-4 / 8 KiB |
| `SESSION#<id>#TURN#<sequence>#<clientId>` | Chronological transcript turn | 1-4 / 16 KiB |
| `SESSION#<id>#SECTION#<sequence>#<clientId>` | Fundamentals/Honsla section evidence | 4-16 / 48 KiB |
| `SESSION#<id>#REPORT` | Canonical report | 8-32 / 64 KiB |
| `SESSION#<id>#FEEDBACK` | Coaching analysis, separate from the strict report | 2-8 / 16 KiB |
| `SESSION_LIST#<mode>#<status>#<reverseMs>#<id>` | Per-mode recent-session projection | <=2 / 4 KiB |
| `SESSION_INDEX#<reverseMs>#<id>` | Cross-mode newest-first session index | <=2 / 4 KiB |
| `PROGRESS#OVERALL` | Overall progress projection | 1-2 / 4 KiB |
| `PROGRESS#MODE#<mode>` | Mode progress projection | 1-2 / 4 KiB |
| `PROGRESS#SKILL#<mode>#<skill>` | Skill trend projection | 1-2 / 4 KiB |
| `VOCAB#<sha256>` | Vocabulary card | 1-4 / 8 KiB |
| `MISTAKE#<status>#<sha256>` | Mistake signature/frequency | 1-4 / 8 KiB |
| `MEMORY#<key>` | Coaching memory | 1-4 / 8 KiB |
| `ARTIFACT#<id>` | Parsed document metadata and bounded parsed text | 2-12 / 48 KiB |
| `EVENT#<reverseMs>#<id>` | Privacy-safe telemetry | <=1 KiB |

`reverseMs = 9999999999999 - createdEpochMs`, zero-padded to 13 digits, so ascending Query order returns newest first. All write paths calculate and validate keys server-side.

## Entity Contracts

Every item contains `entity_type`, `schema_version`, `created_at`, and `updated_at` where applicable. Mutable items contain integer `version`. Session-owned items also contain `session_id` for diagnostics, but authorization uses `pk`, never this duplicate attribute.

- **Profile:** display-safe preferences and onboarding only; Supabase remains authoritative for email/auth identity.
- **Session metadata:** opaque ID, mode, status, start/end timestamps, capability hash where required, and bounded setup summary. Plain capability tokens are never stored.
- **Session state:** bounded mode-specific state and checkpoint. Provider output is validated before storage.
- **Operation:** client ID, SHA-256 request hash, pending/completed status, lease token/expiry, base state version, and bounded replay response.
- **Turn/section:** chronological sequence, client ID, bounded transcript/evidence, and timestamp. No raw audio.
- **Report:** one canonical immutable report payload per completed session.
- **Progress:** exactly-once projections updated in the same finalization transaction, recording the applied session ID.
- **Artifact:** original filename (sanitized), type, size, checksum, status, private S3 object key, and parser error code; document bytes/large parsed text stay in S3.
- **Telemetry:** allow-listed names/dimensions only and `expires_at`; no transcript, free text, token, or capability.

## Access Pattern Mapping

| Pattern | Description | Peak RPS | Items | Size | Operation and key expression |
|---|---|---:|---:|---:|---|
| AP1 | Initialize profile | 2 | 1 | 2 KiB | `PutItem(pk=USER#sub, sk=PROFILE)` with nonexistence condition |
| AP2 | Get profile | 5 | 1 | 2 KiB | `GetItem(pk=USER#sub, sk=PROFILE)` eventual |
| AP3 | Update profile | 2 | 1 | 2 KiB | `UpdateItem` with `version = expected` |
| AP4 | Create session/meta/state/list | 5 | 3 | 2/16/1 KiB | `TransactWriteItems`, three conditional puts |
| AP5 | Get exact metadata/state | 20 | 1 | 16 KiB | `GetItem(pk=USER#sub, sk=SESSION#id#META|STATE)`, strong before mutation |
| AP6 | List recent sessions | 5 | 20 | 1 KiB | `Query pk = USER#sub AND begins_with(sk, SESSION_LIST#mode#status#)`, cursor pagination |
| AP7 | Claim operation | 10 | 1 | 2 KiB | Conditional `PutItem` or lease-expiry `UpdateItem` |
| AP8 | Complete turn/section | 10 | 3-4 | 16 KiB avg | Transaction: state version update + turn/section put + operation completion (+meta) |
| AP9 | Replay operation | 5 | 1 | 4 KiB | `GetItem(...#OP#clientId)` |
| AP10 | Finalize exactly once | 5 | <=8 writes | <=64 KiB/item | Transaction: state/meta/report/progress/list status; conditional state transition |
| AP11 | Get report | 5 | 1 | 32 KiB | `GetItem(...#REPORT)` eventual |
| AP12 | Read progress | 5 | <=20 | 2 KiB | `BatchGetItem` known keys or Query `begins_with(PROGRESS#)` |
| AP13 | Update learning | 5 | 1-5 | 4 KiB | Conditional `PutItem`/`UpdateItem` on `VOCAB#`, `MISTAKE#`, `MEMORY#` |
| AP14 | Artifact metadata/status | 2 | 1 | 2 KiB | `PutItem`, `GetItem`, or versioned `UpdateItem` on `ARTIFACT#id` |
| AP15 | Write telemetry | 10 | 1 | 1 KiB | `PutItem(EVENT#reverseMs#id)` with epoch TTL |
| AP16 | Owner export/delete | 1 | <=100/page | mixed | Query exact user partition; delete returned keys in batches <=25 |

## Concurrency and Transaction Design

1. **Create:** `attribute_not_exists(pk) AND attribute_not_exists(sk)` prevents duplicate identifiers.
2. **State mutation:** compare `version` and atomically increment. A failed condition becomes HTTP 409 or replay handling.
3. **Operation claim:** create pending operation with a short lease. Reclaim requires pending status, matching request hash, and expired lease; a completed operation is replayed.
4. **Turn completion:** at most four transaction actions. The operation response is bounded to 8 KiB; larger response bodies are reconstructed from canonical items.
5. **Finalization:** at most twelve actions and exactly one scoring invocation, well inside DynamoDB's 100-action transaction limit. One transaction covers the state transition, session metadata, canonical report, the owning operation's replay record, up to three progress projections, an optional profile update, the per-mode session-list status replacement, and the cross-mode session index. Paid scoring is checkpointed into session state before this transaction runs, so a retry after a failure reuses the stored score instead of paying for it again. Retrying after success reads the canonical report.
6. **Deletion:** a controlled paginated workflow repeatedly queries one user partition and issues `BatchWriteItem` batches of at most 25, retrying unprocessed keys. Private S3 objects are enumerated from artifact metadata and deleted separately.

## Tenant-Isolation Proof

For every repository method, `UserContext.user_id` is mandatory and transformed to `USER#<sub>`. Session IDs never determine `pk`. Consequently, user B plus user A's session ID/capability queries `(USER#B, SESSION#A#...)`, which does not exist and returns 404. Legacy records with no verified owner have no live DynamoDB key and remain inaccessible.

## Bounded Reads and Pagination

- Session history: 20 projection items/page with an opaque encoded `LastEvaluatedKey`.
- Transcript/export: 50 turn/section items/page by `SESSION#id#TURN#` or `#SECTION#` prefix.
- User export/deletion: 100 items/page on exact `pk`.
- Learning/progress: prefix Query with page limits; known progress cards use BatchGetItem.
- Logical expiry is checked in application code because TTL removal may be delayed.

## Hot Partition and Cost Trade-offs

The beta's 50-session target produces about 1.7 user turns/second distributed across authenticated users. No expected user approaches 1 write/second, so neither table nor key sharding is justified. Transactions multiply capacity: a typical three-action turn completion with <=1 KiB writes costs about 6 WCUs transactionally, and larger state items cost more. Initial 5 WCU may throttle concentrated bursts; autoscaling cannot exceed 25 WCU without approval. The one session-list projection is accepted write amplification in exchange for no GSI and scan-free history.

## External Storage Boundary

S3 stores private source documents and any parsed payload too large for the DynamoDB item ceiling. Keys are server-generated under an owner-scoped prefix. SQS carries only owner/session/artifact identifiers and idempotency metadata, never provider secrets. DynamoDB remains the source of truth for job status and exactly-once result attachment.

**Current status:** object storage is not yet provisioned. Until it is, uploads store only bounded parsed text inline (decks capped at 60 slides, resume text at 20,000 characters, Honsla scripts at 16,000 UTF-8 bytes) and any document exceeding the 48 KiB artifact ceiling is rejected with HTTP 413 rather than silently truncated. Raw uploaded bytes are never persisted. Retention intent (`retention_expires_at` / `retention_expires_epoch`) is already written onto durable items so TTL and S3 lifecycle rules can be attached without a data migration.

## Validation Results

- [x] Aggregate boundaries reasoned from access/update/size correlation
- [x] Every approved access pattern mapped to a point operation, transaction, BatchGet, or partition Query
- [x] No Scan or cross-user index
- [x] No GSI/LSI required
- [x] All items have documented target and maximum size bands below 400 KiB
- [x] Hot-key and transaction-action analysis complete
- [x] Identity, capability, TTL, and legacy-data boundaries documented
- [x] Capacity/cost tool analysis appended (tool output is an on-demand us-east-1 comparison, not the selected beta billing plan)
- [x] Executable JSON model validated against DynamoDB Local 3.3.1: 22 operations and 17 seed items passed; cross-user exact lookup returned no item, canonical finalization persisted, owner deletion left zero items, and the table had zero secondary indexes (`dynamodb_model_validation.json`)
- [ ] Repository code enforces this model (next implementation phase)

## Cost-Report Interpretation

The generated report below is a conservative comparison, not the launch bill forecast: the tool prices constant request rates as **on-demand in us-east-1** and uses a 64 KiB table-wide sizing ceiling. The approved deployment instead uses **provisioned Standard capacity in ap-south-1 at 5 RCU / 5 WCU, capped at 25 / 25**, and expected average items are materially smaller. The useful finding is capacity pressure, not the displayed dollar total: AP8 dominates writes, so state/checkpoint payloads must be minimized and staging must measure consumed capacity/throttles before public signup.


## Cost Report

> **Disclaimer:** This estimate covers **read/write request costs** and **storage costs** only,
> based on DynamoDB Standard table class on-demand pricing for the **US East (N. Virginia) /
> us-east-1** region. Prices were last verified in **January 2026**. Additional features such as
> Point-in-Time Recovery (PITR), backups, streams, and data transfer may incur additional costs.
> Actual costs may also vary based on your AWS region, pricing model (on-demand vs. provisioned),
> reserved capacity, and real-world traffic patterns. This report assumes constant RPS and average
> item sizes. For the most current pricing, refer to the
> [Amazon DynamoDB Pricing](https://aws.amazon.com/dynamodb/pricing/) page.

**Total Monthly Cost: $95.18**

| Source                  | Monthly Cost |
| ----------------------- | ------------ |
| Storage                 | $3.06        |
| Read and write requests | $92.12       |

### Storage Costs

**Monthly Cost:** $3.06

| Resource      | Type  | Storage (GB) | Monthly Cost |
| ------------- | ----- | ------------ | ------------ |
| EloquenceData | Table | 12.23        | $3.06        |

### Read and Write Request Costs

**Monthly Cost:** $92.12

| Resource      | Type  | Monthly Cost |
| ------------- | ----- | ------------ |
| EloquenceData | Table | $92.12       |

#### EloquenceData Table

**Monthly Cost:** $92.12

| Pattern | Operation          | RPS   | RRU / WRU | Monthly Cost |
| ------- | ------------------ | ----- | --------- | ------------ |
| AP1     | PutItem            | 0.01  | 2.00      | $0.03        |
| AP2     | GetItem            | 0.02  | 0.50      | $0.00        |
| AP3     | UpdateItem         | 0.01  | 2.00      | $0.03        |
| AP4     | TransactWriteItems | 0.02  | 48.00     | $1.58        |
| AP5     | GetItem            | 0.5   | 4.00      | $0.66        |
| AP6     | Query              | 0.02  | 2.50      | $0.02        |
| AP7     | PutItem            | 0.5   | 2.00      | $1.65        |
| AP8     | TransactWriteItems | 0.5   | 96.00     | $79.06       |
| AP9     | GetItem            | 0.05  | 0.50      | $0.01        |
| AP10    | TransactWriteItems | 0.02  | 256.00    | $8.43        |
| AP11    | GetItem            | 0.02  | 4.00      | $0.03        |
| AP12    | BatchGetItem       | 0.02  | 10.00     | $0.07        |
| AP13    | UpdateItem         | 0.05  | 4.00      | $0.33        |
| AP14    | UpdateItem         | 0.01  | 2.00      | $0.03        |
| AP15    | PutItem            | 0.1   | 1.00      | $0.16        |
| AP16    | Query              | 0.001 | 100.00    | $0.03        |

<!-- end-cost-report -->