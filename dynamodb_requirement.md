# DynamoDB Modeling Session

## Status

Requirements and engineering defaults were authorized by the owner on 2026-09-14. The final model and executable access patterns are now generated and locally validated; evidence is recorded in `dynamodb_model_validation.json`. No AWS resource may be provisioned until repository isolation, stateless behavior, infrastructure safeguards, and the final security review pass.

## Application Overview

- **Domain:** Multi-user AI speaking, interview, presentation, project-defense, fundamentals, social-roleplay, and stage-rehearsal coaching.
- **Identity boundary:** Every key is derived from the verified Supabase JWT `sub`; client-supplied owner IDs are forbidden.
- **Entities:** User profile, practice session metadata, bounded session state, turn/section operation, canonical report, progress projection, learning memory, document artifact metadata, and privacy-safe product event.
- **Business rules:** User data is private by default; no cross-user admin access exists; raw audio is not retained; reports/progress are exactly-once; incomplete or abandoned sessions are not progress eligible; large files belong in S3; DynamoDB items target <=64 KiB and must never approach the 400 KiB hard limit.
- **Scale:** 1,000 registered users, approximately 100 DAU, 20 normal simultaneous sessions, 50-session staging target, 15-minute typical session, and approximately 10 voice turns per conversational session.
- **Capacity:** One Standard table in `ap-south-1`, provisioned at 5 RCU / 5 WCU initially with an infrastructure-enforced 25 RCU / 25 WCU maximum. Bursts may throttle rather than exceed the approved ceiling.
- **Retention:** Persistent user records remain until user deletion or an approved policy; privacy-safe telemetry uses TTL. TTL is garbage collection, never authorization.

## Confirmed Product Boundaries

- Engineering RPS/result-size defaults below are accepted for implementation and must be measured in staging.
- There is no support/admin cross-user query in the initial release.
- Full transcript export is required only for the authenticated owner and is cursor-paginated.
- Session IDs and operation IDs are opaque, server-generated identifiers; callers cannot select an owner partition.
- Legacy ownerless SQLite data is quarantined and will not be imported into a live user partition automatically.

## Access Patterns Analysis

| Pattern | Description | Average / peak RPS | Type | Items/result | Consistency | Size band |
|---|---|---:|---|---:|---|---:|
| AP1 | Initialize profile after first authenticated login | <0.01 / 2 | Conditional PutItem | 1 | Conditional | 1-4 KiB |
| AP2 | Get profile/onboarding state | 0.02 / 5 | GetItem | 1 | Eventual | 1-4 KiB |
| AP3 | Update profile/preferences | <0.01 / 2 | Conditional UpdateItem | 1 | Optimistic version | 1-4 KiB |
| AP4 | Create owned session metadata, bounded state, and list projection | 0.02 / 5 | TransactWriteItems | 3 | Atomic | 1-32 KiB/item |
| AP5 | Get exact owned session metadata or state by ID | 0.5 / 20 | GetItem | 1 | Strong for mutation | 2-32 KiB |
| AP6 | List recent sessions by mode, status, and time | 0.02 / 5 | Query | 20/page | Eventual | <=2 KiB/item |
| AP7 | Claim turn/section by client operation ID and lease | 0.5 / 10 | Conditional PutItem/UpdateItem | 1 | Conditional | <=2 KiB |
| AP8 | Persist turn/section, advance state version, complete claim | 0.5 / 10 | TransactWriteItems | 3-4 writes | Atomic | 2-32 KiB/item |
| AP9 | Replay a completed client operation | 0.05 / 5 | GetItem | 1 | Eventual | <=8 KiB |
| AP10 | Finalize canonical report and progress effect exactly once | 0.02 / 5 | TransactWriteItems | <=8 writes | Atomic | 1-64 KiB/item |
| AP11 | Get canonical report for an owned completed session | 0.02 / 5 | GetItem | 1 | Eventual | 8-64 KiB |
| AP12 | Read overall/mode/skill progress summaries | 0.02 / 5 | BatchGetItem/Query | <=20 | Eventual | 1-4 KiB/item |
| AP13 | Add/update vocabulary, mistakes, and coaching memory | 0.05 / 5 | Conditional Put/UpdateItem | 1-5 | Optimistic where needed | 1-8 KiB/item |
| AP14 | Store/get document artifact metadata and parsing status | <0.01 / 2 | Put/Get/UpdateItem | 1 | Strong after completion | 1-4 KiB |
| AP15 | Write privacy-safe telemetry with retention TTL | 0.1 / 10 | PutItem | 1 | Eventual | <=1 KiB |
| AP16 | Export/delete all records owned by the authenticated user | Rare / 1 | Query + BatchWriteItem | <=100/page / <=25 batch | Controlled workflow | Paginated |

## Aggregate and Key Decisions

- **Table:** One environment-specific table (`eloquence-staging` or `eloquence-production`) with string `pk` and `sk`; no GSI is required for launch.
- **User aggregate:** `pk = USER#<verified-sub>`. All owner-scoped records share this identifying relationship. Code must construct this value from `request.state.current_user.user_id` only.
- **Canonical session records:** `SESSION#<sessionId>#META`, `#STATE`, `#REPORT`, `#OP#<clientOperationId>`, `#TURN#<sequence>#<clientTurnId>`, and `#SECTION#<sequence>#<clientSectionId>`.
- **Recent-session projection:** `SESSION_LIST#<mode>#<status>#<reverseEpochMs>#<sessionId>`. Mode+status queries are naturally ordered newest-first. A bounded caller that needs multiple statuses queries the finite allowed statuses and merges at most one page from each; it never scans.
- **Progress:** Point-readable `PROGRESS#OVERALL`, `PROGRESS#MODE#<mode>`, and `PROGRESS#SKILL#<mode>#<skill>` items.
- **Learning:** `VOCAB#<sha256-normalized-word>`, `MISTAKE#<status>#<sha256-signature>`, and `MEMORY#<key>`.
- **Artifacts/events:** `ARTIFACT#<artifactId>` contains metadata and an S3 object key only; `EVENT#<reverseEpochMs>#<eventId>` contains allow-listed telemetry and an epoch-seconds TTL.
- **No request-path scans:** Exact reads use GetItem; collections use partition-bound Query with `begins_with`; known progress keys use BatchGetItem.

## Aggregate Analysis

### Session aggregate

- Metadata/state are frequently accessed together but have different update rates; turns are independently appended and unbounded.
- Report generation is one-time and may be much larger than metadata.
- **Decision:** Item collection, not a single item. This prevents transcript growth and state rewrites from approaching 400 KiB.

### Profile, progress, and learning aggregate

- All are owner-scoped and commonly used in the home/progress workflows, but update independently.
- **Decision:** Same user item collection, separate items. This supports point reads and targeted updates without a GSI.

### Documents and audio

- Source documents can exceed DynamoDB limits and raw audio is not retained.
- **Decision:** S3 for bounded source/parsed payloads; DynamoDB stores metadata/status/checksum/object key only. Audio is processed ephemerally.

## Capacity and Hot-Partition Analysis

- At 50 simultaneous sessions and roughly one user turn every 30 seconds, aggregate turn arrival is about 1.7 turns/second before retries. Transactional completion can consume roughly 6-8 WCUs per turn depending on item sizes, so the staging burst can exceed the initial 5 WCU setting and throttle; autoscaling may increase only to 25 WCU.
- Writes are distributed by user ID. Even a single highly active user is expected below 1 write/second, far below DynamoDB's per-partition limit; write sharding is not justified.
- Reports/state over 4 KiB consume multiple RCUs and state/report writes over 1 KiB consume multiple WCUs. Routes must bound provider output and reject any modeled item above 64 KiB before persistence.
- The recent-session projection adds one small write per session/status transition but avoids a GSI and its write/storage amplification.
- Transactions are capped at eight actions in this design, well under DynamoDB's 100-action and 4 MiB transaction limits.

## Failure, Concurrency, and Privacy Rules

- Create operations use `attribute_not_exists(pk) AND attribute_not_exists(sk)`.
- Mutable state/profile/progress updates compare an integer `version` and increment it atomically.
- Operation claims include `status`, `lease_token`, `lease_expires_at`, `request_hash`, and `response`; expired claims may be reclaimed conditionally, but TTL is not used to authorize reclamation.
- Finalization conditionally transitions session state once and writes report/progress/list projection in one transaction. Transaction cancellation is a replay/conflict signal, not an instruction to rescore.
- User B requesting User A's opaque ID still constructs User B's partition and receives 404. A valid owner with an invalid session capability receives 403. Missing/invalid account JWT receives 401 before persistence access.
- DynamoDB encryption at rest and TLS are mandatory. No JWT, session capability, raw audio, provider secret, or unrestricted transcript is written to logs/telemetry.

## Validation Checklist

- [x] Application domain, scale, and RPS estimates documented
- [x] Owner authorization/defaults recorded
- [x] No cross-user admin access confirmed
- [x] User-scoped paginated transcript export confirmed
- [x] Entities and identifying relationships mapped
- [x] Aggregate boundaries and table consolidation finalized
- [x] Every read/write pattern mapped without scans
- [x] Representative item-size bands and a 64 KiB design ceiling documented
- [x] Hot-partition, WCU burst, and transaction limits analyzed
- [x] Legacy ownerless data quarantine defined
- [x] Final `dynamodb_data_model.md` created
- [x] Capacity/cost analysis appended (comparison assumptions documented in the final model)
- [x] `dynamodb_data_model.json` validated against DynamoDB Local 3.3.1; all 22 executable operations and isolation/finalization/deletion/index assertions passed (`dynamodb_model_validation.json`)
- [x] No AWS resource provisioned before later implementation/security gates
