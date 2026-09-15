# Production Readiness Plan

**Application:** English Coach / Interview App  
**Plan date:** 2026-09-13  
**Status:** Proposed implementation plan; no cloud resources have been provisioned  
**Target stack:** Supabase Auth, Amazon DynamoDB, Vercel frontend, AWS Lambda/S3/SQS backend

> **Architecture amendment:** section 22 supersedes MongoDB Atlas, ECS/Fargate, ALB, NAT, and private-network requirements elsewhere in this document for the initial usage-based launch. Older sections remain as migration history until the implementation plan is rewritten around the validated DynamoDB model.

## 1. Executive decision

The production architecture will be:

- **Frontend:** the existing React + TypeScript + Vite SPA deployed to Vercel.
- **Authentication:** Supabase Auth for account creation, email verification, password reset, Google sign-in, access-token refresh, and logout.
- **API:** the existing FastAPI application packaged as a container and deployed to Amazon ECS on AWS Fargate.
- **Application database:** MongoDB Atlas, hosted in the same AWS region as the backend.
- **Object storage:** private Amazon S3 buckets for uploaded source documents and any audio that must outlive a request.
- **Slow jobs:** Amazon SQS plus an ECS worker for long OCR, scoring, and report-generation work where synchronous latency is unsafe.
- **Edge and networking:** HTTPS Application Load Balancer (ALB), AWS WAF, private ECS tasks, ACM certificates, and Route 53 or an existing DNS provider.
- **Operations:** Amazon ECR, CloudWatch Logs/Metrics/Alarms, AWS Secrets Manager, IAM task roles, and infrastructure as code.

This is not a simple hosting change. Today the app has a visual-only login, globally shared data, wildcard CORS, local SQLite storage, startup schema mutation, and several process-local session engines. Those must be corrected before exposing the application publicly.

## 2. Non-negotiable production invariants

1. A valid Supabase access token is required for every user-data endpoint.
2. The backend derives `user_id` exclusively from the verified JWT `sub` claim. A client-supplied user ID is never trusted.
3. Every user-owned MongoDB document contains `user_id`, and every read/update/delete filter includes it.
4. A user can never read, mutate, finish, or abandon another user's session, even when a valid session ID is known.
5. A report is visible only when its session is fully completed and `progress_eligible=true`.
6. Report creation, session completion, progress eligibility, and idempotency state are committed atomically or replay safely.
7. Active practice sessions survive API restarts and requests reaching different ECS tasks.
8. No provider secret, MongoDB credential, Supabase secret key, or AWS credential is present in the frontend bundle.
9. The frontend and API use HTTPS only in production.
10. Production deployment and schema changes are repeatable through CI/CD and infrastructure as code.

## 3. Target topology

```mermaid
flowchart LR
    U[Browser / Mobile Browser] -->|HTTPS| V[Vercel React SPA]
    U -->|Bearer JWT + HTTPS| W[AWS WAF]
    W --> ALB[Application Load Balancer]
    ALB --> API[ECS Fargate FastAPI service]

    V -->|Sign in / refresh| SA[Supabase Auth]
    API -->|JWKS key discovery| SA
    API -->|TLS / private endpoint| M[(MongoDB Atlas)]
    API -->|IAM task role| B[Amazon Bedrock]
    API -->|Private objects| S3[(Amazon S3)]
    API -->|Long jobs| Q[Amazon SQS]
    Q --> WK[ECS worker service]
    WK --> M
    WK --> S3
    WK --> B
    API --> EXT[Sarvam / Deepgram / Azure Speech]
    WK --> EXT
    API --> CW[CloudWatch]
    WK --> CW
```

### Why ECS Fargate instead of Lambda first

The backend currently uses multipart audio/documents, requests that may wait on several AI providers, ffmpeg, PDF/OCR native tooling, and in-process analysis. A container is a safer initial fit than API Gateway/Lambda. ECS also allows the API and worker to share one image while using separate commands and resource limits.

The ALB is public, but ECS tasks run in private subnets. The ECS security group accepts traffic only from the ALB security group. AWS documents this public-load-balancer/private-task pattern for Fargate and ECS service registration ([AWS Fargate networking](https://aws.amazon.com/blogs/compute/task-networking-in-aws-fargate/), [ECS with an ALB](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/alb.html)).

## 4. Identity and authorization design

### 4.1 Supabase configuration

Use separate Supabase projects for at least **staging** and **production**. Configure:

- Email/password with verified email before normal application access.
- Google OAuth after the email flow is stable.
- Exact callback URLs for local, Vercel preview/staging, and production.
- An asymmetric signing key, preferably ES256.
- A publishable key in the frontend; never a secret/service-role key.
- Short-lived access tokens with normal refresh-token rotation.
- CAPTCHA and Supabase Auth rate limits before public signup.
- MFA as a later account-security feature, not a launch blocker for ordinary users.

Supabase recommends asymmetric JWT signing so an external API can verify tokens locally from the project's JWKS endpoint instead of sharing the signing secret ([Supabase JWT verification](https://supabase.com/docs/guides/auth/jwts), [signing keys](https://supabase.com/docs/guides/auth/signing-keys)).

### 4.2 Frontend auth flow

Create these boundaries:

```text
src/lib/supabase.ts             Supabase browser client
src/auth/AuthProvider.tsx       Session lifecycle and auth state
src/auth/RequireAuth.tsx        Protected application boundary
src/auth/AuthCallback.tsx       OAuth callback handling
src/lib/apiClient.ts            Authenticated fetch, timeout, errors, request ID
```

`apiClient` will:

- obtain the current access token from Supabase;
- send `Authorization: Bearer <access_token>` to FastAPI;
- preserve multipart `FormData` without forcing a JSON content type;
- apply request timeouts and `AbortSignal` support;
- normalize backend errors;
- retry only operations that have an idempotency key;
- handle a single token refresh/retry after a 401;
- attach a client request ID for tracing.

All existing exports in `src/api.ts` should initially retain their public signatures and delegate to `apiClient`. This avoids rewriting every screen during the authentication phase.

The current **Continue as guest** action will be disabled for the first production release. If guest mode is added later, it should use Supabase anonymous identities, strict quotas, expiration, and an explicit account-linking flow—not a shared backend profile.

### 4.3 Backend token validation

Add a FastAPI `CurrentUser` dependency that:

1. extracts a Bearer token;
2. verifies the signature against the Supabase JWKS endpoint;
3. checks the permitted algorithm, `iss`, `aud`, `exp`, and nonempty `sub`;
4. returns an immutable user context;
5. never logs the token;
6. refreshes cached JWKS safely during signing-key rotation.

Public routes should be limited to liveness, readiness, and genuinely non-sensitive metadata such as supported languages. Every session, profile, progress, report, document, audio, TTS, coaching, and telemetry route requires identity.

Session capability tokens currently used by Mulaqat and Tark may remain temporarily as defense in depth, but they do not replace user authorization. Every capability check must also enforce session ownership.

### 4.4 Authorization tests required for launch

- Missing/expired/malformed/wrong-issuer/wrong-audience token returns 401.
- A valid user accessing another user's resource returns 404 or 403 consistently.
- Cross-user tests cover every session mode, artifacts, reports, progress, and profile.
- No route accepts `user_id` to override JWT ownership.
- Logout and account deletion invalidate application access as designed.

## 5. MongoDB application data model

### 5.1 Driver and access layer

Use the official PyMongo async API rather than starting a new Motor integration. MongoDB now directs async Python applications toward `AsyncMongoClient` ([PyMongo async migration](https://www.mongodb.com/docs/languages/python/pymongo-driver/current/reference/migration/)).

Do not replace SQLAlchemy calls inline route by route. First define domain repositories and a unit-of-work boundary, implement those interfaces over the existing SQLite code, then add MongoDB implementations. This separates behavior changes from storage changes.

Suggested backend structure:

```text
src-python/app/domain/                 Domain models and repository protocols
src-python/app/application/            Use cases and transaction boundaries
src-python/app/infrastructure/sqlite/  Temporary compatibility adapters
src-python/app/infrastructure/mongo/   PyMongo repositories, indexes, migrations
src-python/app/infrastructure/auth/    Supabase JWT verification
src-python/app/infrastructure/storage/ S3 adapter
src-python/app/workers/                SQS job handlers
```

### 5.2 Public identifiers

New entities use application-generated UUID strings. MongoDB `_id` remains internal. API contracts expose `session_id`, `artifact_id`, and `job_id` as UUID strings.

During migration, retain `legacy_sql_id` for traceability. Do not continue exposing sequential database IDs in a public multi-user API.

### 5.3 Collections

#### `users`

One document per Supabase user:

```json
{
  "_id": "internal",
  "user_id": "supabase-sub-uuid",
  "profile": {},
  "onboarding_completed": false,
  "preferences": {},
  "schema_version": 1,
  "created_at": "date",
  "updated_at": "date"
}
```

Indexes:

- unique `{ user_id: 1 }`

#### `sessions`

The aggregate root for all practice modes:

```json
{
  "session_id": "uuid",
  "user_id": "supabase-sub-uuid",
  "mode": "conversation",
  "topic": "",
  "status": "active|completed|abandoned",
  "progress_eligible": false,
  "state_version": 0,
  "lifecycle": {},
  "evidence_summary": {},
  "metrics": {},
  "final_report": null,
  "started_at": "date",
  "completed_at": null,
  "created_at": "date",
  "updated_at": "date",
  "schema_version": 1,
  "legacy_sql_id": null,
  "legacy_unverified": false
}
```

Keep the document bounded. Full turn history belongs in `session_turns`; only bounded orchestration state, evidence totals, metrics, and the canonical final report belong in `sessions`.

Indexes:

- unique `{ session_id: 1 }`
- `{ user_id: 1, created_at: -1 }`
- `{ user_id: 1, mode: 1, status: 1, progress_eligible: 1, completed_at: -1 }`
- optional TTL index on abandoned temporary state only after retention policy approval

#### `session_turns`

Canonical transcript and replay-safe operation records:

```json
{
  "session_id": "uuid",
  "user_id": "supabase-sub-uuid",
  "client_operation_id": "uuid",
  "request_hash": "sha256",
  "kind": "turn|section|script_generation",
  "status": "pending|processing|completed|failed|stale",
  "claim_token": null,
  "lease_expires_at": null,
  "base_state_version": 0,
  "participant_text": "",
  "assistant_text": "",
  "evidence": {},
  "replay_response": null,
  "attempt_count": 0,
  "created_at": "date",
  "updated_at": "date"
}
```

Indexes:

- unique `{ session_id: 1, client_operation_id: 1 }`
- `{ user_id: 1, session_id: 1, created_at: 1 }`
- `{ session_id: 1, status: 1, lease_expires_at: 1 }`

Claim work with conditional `findOneAndUpdate` filters on status, lease, and `state_version`. Preserve the request-hash conflict behavior already implemented by Mulaqat, Tark, Aadhar, and Honsla.

#### `learning_memory`

User-scoped mistakes, vocabulary, and coaching observations. Use a discriminated `kind` field with bounded documents. Index `{ user_id: 1, kind: 1, updated_at: -1 }` and unique business keys where needed.

#### `artifacts`

Metadata and parsed content for resumes and presentations:

- `artifact_id`, `user_id`, `session_id`, `kind`, sanitized filename;
- private S3 object key and checksum;
- parsing status/version/error;
- bounded parsed summary or references to chunk documents;
- retention timestamps.

Do not put raw PPT/PDF files in MongoDB. Do not embed parsed content that can approach MongoDB's document-size limit.

#### `product_events`

Privacy-safe operational/product events with no raw transcript, resume, or prompt content. Index by timestamp, event, mode, and a pseudonymous user identifier. Apply a TTL retention policy.

### 5.4 Strict finalization contract

A successful finalization must, in one MongoDB transaction or one atomic aggregate update where possible:

1. verify ownership and active lifecycle;
2. verify the mode-specific completion/evidence gate;
3. create or reconcile exactly one canonical report;
4. set `status="completed"`;
5. set `progress_eligible=true` only after report persistence;
6. store the final replay response;
7. release the finalization lease;
8. update any progress/skill projection idempotently.

Retry transient transaction errors. Replaying the same finalization returns the canonical report without rescoring or duplicating progress. An abandoned or incomplete session can never become reportable through a retry.

MongoDB Atlas clusters are replica sets and support the high-availability/transaction model required here; production networking should use TLS and, where the chosen tier supports it, private endpoints ([Atlas high availability](https://www.mongodb.com/docs/atlas/architecture/current/high-availability/), [private endpoints](https://www.mongodb.com/docs/atlas/security-private-endpoint), [transaction considerations](https://www.mongodb.com/docs/manual/core/transactions-production-consideration/)).

## 6. Existing-data migration policy

The local database currently contains **495 preserved session rows**. At least 486 were historical rows from before strict eligibility was introduced, and later test-created rows were also preserved. Because synthetic and real legacy sessions cannot be reliably separated, none should silently become production progress.

Migration policy:

1. Back up the SQLite file and record its SHA-256 checksum.
2. Export every table to immutable JSON Lines files.
3. Transform IDs to UUIDs while retaining `legacy_sql_id`.
4. Mark imported sessions `legacy_unverified=true` and `progress_eligible=false`.
5. Do not assign legacy records to a Supabase user until the owner explicitly confirms the destination account.
6. Import into a staging database first.
7. Verify source/target counts, required fields, report/session mode consistency, and representative transcripts.
8. Run progress calculations and confirm imported legacy records contribute zero.
9. Perform a production dry run and retain a rollback manifest.
10. Cut over during a controlled window; keep SQLite read-only as an audit backup.

Do not use uncoordinated dual writes between SQLite and MongoDB. If a transition period is necessary, use an outbox/migration ledger with idempotent consumers and reconciliation reports.

## 7. Stateless session runtime

Before running more than one API task, remove authoritative module-level `_active_engines` state from conversation, presentation, resume interview, and social modes.

For every request:

1. authenticate the user;
2. load the owned session aggregate and state version;
3. claim an idempotent operation lease;
4. rebuild the engine from durable state;
5. perform external-provider work outside the transaction;
6. checkpoint or complete using compare-and-set on the original state version;
7. return the durable/replay response.

Use the existing adaptive interview and Tark stores as the behavioral reference. Caches may improve performance, but a cache miss must never change correctness or create a shadow session.

## 8. Files, audio, and asynchronous jobs

### 8.1 Synchronous voice turns

Keep short voice turns synchronous initially because the user expects an immediate conversational response. Enforce:

- content-length and streamed byte limits on every audio endpoint;
- MIME/signature validation;
- duration limits after decoding;
- provider timeout budgets;
- per-user concurrent-operation limits;
- idempotency keys for retries;
- no raw audio retention by default.

The current middleware buffers complete request bodies. Replace it with server/proxy limits and bounded route-level streaming/spooling so a large request is not duplicated in memory.

### 8.2 Documents and long jobs

Use direct-to-S3 presigned uploads for larger resumes and presentations:

1. authenticated client requests an upload intent;
2. backend returns a short-lived, content-type/size-restricted presigned URL;
3. browser uploads directly to private S3;
4. backend verifies object metadata/checksum and enqueues parsing;
5. worker parses, stores bounded results in MongoDB, and updates job status;
6. client polls a job endpoint initially; SSE can be considered later.

Move report generation or OCR to SQS when measured p95 latency approaches the ALB/request timeout budget or causes API saturation. Configure a dead-letter queue and make every worker job idempotent.

## 9. AWS deployment design

### 9.1 Resources

Use AWS CDK in TypeScript under `infrastructure/` to define:

- VPC across at least two Availability Zones;
- public subnets for ALB and private subnets for ECS;
- ECS cluster and Fargate API service;
- separate Fargate worker service;
- ECR repository with immutable tags and image scanning;
- ALB HTTPS listener, target group, health checks, and access logs;
- ACM certificate and DNS records;
- WAF managed rules and rate-based rules;
- S3 artifact bucket with Block Public Access, encryption, versioning as appropriate, and lifecycle rules;
- SQS job queue and dead-letter queue;
- Secrets Manager entries/references;
- IAM task execution and least-privilege application roles;
- CloudWatch log groups, dashboards, and alarms.

Start staging with one API task only while process-local modes remain. Production launch requires at least two healthy API tasks across Availability Zones and proven cross-task session recovery.

### 9.2 Container

Create a multi-stage backend `Dockerfile` that:

- pins Python and all dependencies;
- runs as a non-root user;
- includes only required ffmpeg/PDF/OCR runtime packages;
- exposes one application port;
- has an ECS-compatible health check;
- contains no `.env`, database, upload, or test data;
- emits logs to stdout/stderr;
- handles SIGTERM and ALB connection draining cleanly.

Create separate `/health/live` and `/health/ready` endpoints. Readiness checks MongoDB connectivity and required configuration without calling every external AI provider on every probe.

### 9.3 Secrets and IAM

- Bedrock access uses the ECS task role, not static AWS keys.
- Sarvam, Deepgram, Azure, MongoDB, and Supabase runtime configuration comes from Secrets Manager or non-secret task environment variables.
- Separate task roles for API and worker.
- Restrict S3 access to environment-specific prefixes/buckets.
- Restrict Bedrock permissions to required model actions and regions.
- Rotate current development provider keys before production launch.

## 10. Vercel deployment design

Deploy the repository's Vite frontend as a static Vercel project:

- build command: `npm run build`;
- output directory: `dist`;
- Node version pinned in project/repository configuration;
- production domain: `app.<domain>`;
- backend domain: `api.<domain>`;
- environment-specific `VITE_API_BASE_URL`, `VITE_SUPABASE_URL`, and `VITE_SUPABASE_PUBLISHABLE_KEY`;
- no secret values in any `VITE_` variable;
- security headers including CSP, HSTS, frame restrictions, referrer policy, and permissions policy for microphone use;
- a SPA rewrite only if browser routes are introduced.

Vite variables are embedded at build time, so changes require a new deployment. Vercel supports Vite builds and PR preview deployments; its documentation also notes that SPA deep links need explicit routing configuration ([Vite on Vercel](https://vercel.com/docs/frameworks/frontend/vite)).

Do not proxy production audio through Vercel. The browser calls the AWS API directly over HTTPS. Configure FastAPI CORS with exact production/staging origins. Preview deployments should use a staging API and a tightly validated preview-origin pattern rather than `*` with credentials.

## 11. API and security hardening

- Introduce `/api/v1` while maintaining temporary compatibility aliases during migration.
- Standardize errors as `{ "error": { "code", "message", "request_id" } }`.
- Validate and cap every JSON, multipart, transcript, filename, and provider response.
- Add request IDs and structured JSON logs with user IDs hashed/redacted.
- Never log JWTs, provider keys, raw audio, resumes, full transcripts, or presigned URLs.
- Add per-user and per-IP throttles, especially for STT, TTS, OCR, LLM, and report endpoints.
- Add per-user daily/monthly AI usage quotas before open signup.
- Add dependency/container scanning and secret scanning in CI.
- Add account export and deletion workflows covering Supabase, MongoDB, S3, logs, and queued jobs.
- Define retention separately for raw uploads, parsed artifacts, transcripts, reports, telemetry, and backups.
- Publish privacy policy and consent explaining which external AI/speech providers receive user data.

## 12. Observability and reliability

### Logs

Structured records should include:

- request/job ID;
- route or operation type;
- mode;
- hashed user identifier;
- session ID;
- latency and status;
- external provider name and safe outcome;
- retry/replay indicator;
- no sensitive content.

### Metrics and alarms

Track:

- API request rate, p50/p95/p99 latency, 4xx/5xx, task CPU/memory;
- unhealthy ALB targets and ECS desired/running task mismatch;
- MongoDB latency, connections, transaction retries, and storage;
- SQS age, depth, retries, and dead-letter count;
- STT/LLM/OCR provider latency, error rate, and cost units;
- session starts, valid completions, incomplete-finalization rejections, and replay rate;
- report/progress integrity invariant violations.

### Recovery objectives

Initial targets to approve before launch:

- API availability target: 99.9% monthly after multi-task release.
- MongoDB point-in-time backup/restore according to the selected Atlas tier.
- Infrastructure recreation from CDK.
- Documented recovery runbook and a staging restore drill.
- No promise of zero data loss until measured backup and transaction guarantees are documented.

## 13. Environment strategy

| Environment | Frontend | Auth | Database | Backend | Data policy |
|---|---|---|---|---|---|
| Local | Vite localhost | Supabase dev project or local test tokens | local Mongo/Atlas dev | local container/FastAPI | synthetic only |
| Preview | Vercel preview | staging Supabase | staging database | AWS staging | synthetic only |
| Staging | Vercel staging domain | staging Supabase | staging Atlas | AWS staging | sanitized/synthetic |
| Production | Vercel production | production Supabase | production Atlas | AWS production | real user data |

Never share credentials, databases, S3 buckets, queues, or callback settings between staging and production.

## 14. CI/CD pipeline

### Pull request

1. Frontend type check and unit tests.
2. Backend full tests.
3. API contract checks.
4. Tenant-isolation and authorization tests.
5. MongoDB repository contract tests against an ephemeral replica set/Atlas local environment.
6. Build the production frontend.
7. Build the backend container.
8. Dependency, secret, and container vulnerability scans.
9. CDK synth and policy checks.
10. Vercel preview deployment using staging services.

### Main branch

1. Build one immutable container image tagged with the Git SHA.
2. Deploy infrastructure/application to staging.
3. Run readiness, auth, ownership, upload, voice-turn, strict-report, and progress smoke tests.
4. Require approval for production.
5. Deploy ECS with rolling or blue/green safeguards.
6. Deploy/promote Vercel production.
7. Run post-deployment synthetic checks and verify alarms.
8. Roll back the application image/configuration when gates fail; never roll back data blindly.

Database/index migrations are additive first, backward compatible, observable, and separated from destructive cleanup.

## 15. Phased implementation backlog

Effort ranges are directional for one engineer and should be recalibrated after each phase.

### Phase 0 — Decisions and account foundation (2–3 days)

- Choose product domain and AWS region.
- Select Supabase and Atlas regions close to AWS.
- Decide whether launch supports email/password only or Google as well.
- Confirm guest mode is disabled.
- Define transcript/audio/document retention and account deletion policy.
- Create separate staging/production cloud projects only after cost approval.
- Rotate development provider credentials before copying any configuration.

**Exit gate:** architecture decisions and data policy are approved; no secret is committed.

### Phase 1 — Authentication and ownership on the existing store (5–8 days)

- Add Supabase client and auth provider to React.
- Replace preview login with signup, login, verification, reset, callback, and logout.
- Centralize frontend HTTP calls in `apiClient`.
- Add backend JWKS verification and `CurrentUser`.
- Add an immutable `owner_user_id` compatibility field to SQLite root records.
- Scope every route/repository/store operation by current user.
- Replace wildcard CORS with environment configuration.
- Add comprehensive cross-user isolation tests.

Primary files:

- `src/App.tsx`
- `src/components/LoginView.tsx`
- `src/api.ts`
- new `src/auth/*` and `src/lib/apiClient.ts`
- `src-python/main.py`
- new `src-python/app/auth.py` or `infrastructure/auth/*`
- `src-python/app/models.py`, repositories, stores, and all routes

**Exit gate:** two test users cannot access each other's profile, artifact, session, state, report, or progress; every private route rejects unauthenticated requests.

### Phase 2 — Domain boundaries and atomic behavior (6–10 days)

- Define repository/UoW protocols for users, sessions, turns, artifacts, learning memory, reports, and progress.
- Implement compatibility adapters over SQLite.
- Remove direct `db.query` and internal commits from routes and engines.
- Make presentation, resume interview, conversation, and social finalization atomic and idempotent.
- Resolve Honsla's canonical mode/report/progress projection inconsistency.
- Convert public API identifiers to UUID strings with temporary legacy compatibility.

**Exit gate:** existing behavior passes through interfaces; every finalization has crash/retry tests; Honsla appears consistently in counts and report history.

### Phase 3 — Durable, stateless session engines (8–12 days)

- Persist full bounded state for conversation, presentation, resume interview, and social.
- Rehydrate all modes after process restart.
- Apply operation IDs, hashes, leases, replay responses, and optimistic versions consistently.
- Remove correctness dependence on `_active_engines` dictionaries.
- Add cross-process/concurrent operation tests.

**Exit gate:** an active session can move between two backend processes and continue exactly once without shadow sessions or duplicate reports.

### Phase 4 — MongoDB adapter and migration tooling (10–15 days)

- Add pinned PyMongo dependency and lifecycle-managed `AsyncMongoClient`.
- Implement Mongo repositories, schema validation, and indexes.
- Implement transaction retry and compare-and-set helpers.
- Run the same repository contract tests against SQLite and MongoDB.
- Build export, transform, dry-run, import, verification, and rollback-manifest tools.
- Import unverified legacy data into staging only.
- Verify strict progress remains zero for legacy rows.

**Exit gate:** all application and integrity tests pass on MongoDB; migration count/checksum reports reconcile; no production cutover yet.

### Phase 5 — Files, jobs, and backend container (7–11 days)

- Add S3 upload-intent and completion APIs.
- Add SQS job model, worker, retries, dead-letter queue, and status API.
- Move long document parsing/report work based on measured latency.
- Standardize upload limits and temporary-file cleanup.
- Build and scan a non-root production container with native dependencies.
- Add liveness/readiness and graceful shutdown.

**Exit gate:** large files bypass API memory, duplicate jobs replay safely, failed jobs are observable/recoverable, and the container passes staging smoke tests.

### Phase 6 — AWS and Vercel staging (6–10 days)

- Create CDK infrastructure.
- Deploy Atlas networking, ECS API/worker, ALB/WAF, ECR, S3/SQS, secrets, logs, and alarms.
- Deploy Vercel staging with Supabase staging Auth.
- Configure domains, HTTPS, exact CORS, CSP, callback URLs, and environment variables.
- Run browser microphone/document flows against staging.

**Exit gate:** staging works end to end with no local process, disk, or SQLite dependency.

### Phase 7 — Production hardening and launch (7–12 days)

- Perform load tests for concurrent voice turns, reports, and uploads.
- Run a security review focused on auth bypass, IDOR/cross-user access, upload attacks, SSRF, secret exposure, and prompt/log data leakage.
- Test signing-key rotation, secret rotation, Mongo failover, task replacement, worker retries, and restore procedures.
- Add quotas/cost alarms and provider circuit breakers.
- Complete privacy/retention/account-deletion workflows.
- Execute production migration and staged rollout.

**Exit gate:** every launch criterion in section 16 is evidenced and signed off.

**Directional total:** approximately 7–11 focused engineering weeks for one engineer, excluding external account approval, privacy/legal work, provider contract review, and major UI redesign.

## 16. Production launch checklist

### Security

- [ ] Supabase asymmetric JWTs verified by FastAPI.
- [ ] All private routes authenticated.
- [ ] Cross-user isolation suite passes for every mode.
- [ ] Exact CORS, HTTPS, CSP, WAF, and rate limits enabled.
- [ ] Secrets rotated and stored outside source/Vercel public variables.
- [ ] Dependency, container, and upload security checks pass.

### Correctness

- [ ] Every mode survives API restart/task switching.
- [ ] Strict evidence gates remain unchanged.
- [ ] Incomplete sessions cannot produce reports or progress.
- [ ] Finalization/retry cannot duplicate reports, skills, or progress.
- [ ] Honsla mode/report history is consistent.
- [ ] Legacy imports remain unverified and progress-ineligible.

### Reliability

- [ ] Two or more production API tasks are healthy.
- [ ] Readiness, graceful shutdown, and connection draining work.
- [ ] MongoDB transaction/failover behavior is tested.
- [ ] SQS retry/DLQ recovery is tested.
- [ ] Backup restore drill is completed.
- [ ] Dashboards, alarms, and on-call/runbook ownership exist.

### Product and privacy

- [ ] Email verification/reset/logout flows work.
- [ ] User export and deletion work across all stores.
- [ ] Retention and external-provider disclosures are published.
- [ ] AI usage quotas and cost alerts are enabled.
- [ ] Mobile microphone flow is tested on supported browsers.

### Delivery

- [ ] Infrastructure is reproducible from CDK.
- [ ] CI/CD staging and production gates pass.
- [ ] Vercel production and AWS API custom domains are active.
- [ ] Rollback procedure is tested.
- [ ] Post-deploy smoke tests pass.

## 17. Decisions needed before Phase 1

1. **Domain:** the intended production domain and whether DNS is already owned.
2. **Region:** primary user geography, used to choose AWS, Atlas, and Supabase regions.
3. **Login methods:** email/password only initially, or email plus Google.
4. **Guest policy:** recommended default is no guest access at launch.
5. **Legacy data owner:** whether the local 495 rows should remain an offline archive or be attached as unverified history to one confirmed Supabase account.
6. **Retention:** how long to retain transcripts, parsed documents, source files, and telemetry; raw audio defaults to no retention.
7. **Scale target:** expected launch users, daily active users, and concurrent voice sessions.
8. **Budget:** monthly staging and production ceiling, required before provisioning paid Supabase, Atlas, AWS, or Vercel resources.

## 18. Recommended immediate implementation slice

After the decisions above, implement **Phase 1 only** first:

- real Supabase authentication;
- centralized authenticated API client;
- FastAPI JWT validation;
- per-user ownership across the existing SQLite implementation;
- strict CORS and cross-user tests.

Do not begin MongoDB migration and AWS deployment in the same change. Authentication/ownership must be proven first so that any later persistence adapter inherits a secure, testable contract.

---

External platform content in this plan was rephrased for compliance with licensing restrictions. Source links are provided inline to official Supabase, MongoDB, AWS, and Vercel documentation.

## 19. Architecture review amendments (normative)

This section records the final architecture review. Where an earlier section is less specific or appears to conflict with this section, **this section takes precedence**.

### 19.1 Freeze legacy evidence before Phase 1

Legacy preservation is the first executable task, not a Phase 4 task. Before further schema or authentication work:

1. stop writes to the current SQLite database;
2. copy the database to an access-controlled backup location;
3. record the file checksum, SQLite schema, table counts, application revision, and timestamp;
4. export an encrypted, access-controlled logical snapshot;
5. verify that the backup can be opened and restored;
6. remove schema mutation and deduplication from normal application startup.

The current startup path performs additive DDL and deduplicates strict-report and vocabulary rows. Production migrations must instead run as explicit, versioned, one-off tasks. The value **495** is a planning snapshot, not a permanent invariant; counts must be recorded again at freeze and cutover.

### 19.2 Complete ownership inventory and legacy quarantine

The transitional SQLite ownership migration covers all user-owned roots and their children:

- profile;
- sessions and summaries;
- strict reports and skill scores;
- documents/artifacts;
- durable mode state and operation rows;
- mistakes, vocabulary, and coaching memory;
- product events where user association is retained.

The singleton profile becomes one profile per Supabase `sub`, with a unique ownership key. Existing ownership fields are nullable. Rows with no owner are inaccessible through normal application APIs, including direct session/artifact/report endpoints—not merely excluded from progress.

No signup, first login, or onboarding path may auto-claim legacy rows. The default is an offline/quarantined archive. A future import must be an explicit, read-only, visibly unverified flow after ownership and row-level reconciliation.

Add an automated route inventory gate proving that every non-public route has both authentication and an ownership-aware use case/repository path.

### 19.3 Token revocation, account deletion, and production email

Local JWKS verification accepts a valid access token until it expires. Therefore:

- choose and document the maximum acceptable post-logout or token-compromise window;
- use short access-token lifetimes appropriate to that window;
- keep a local disabled/deleted-user tombstone when immediate account deletion or administrative disablement must block an otherwise valid token;
- fail closed when an authenticated `sub` has no valid application user;
- test signing-key rotation, JWKS cache refresh, temporary discovery outage, and emergency revocation behavior.

Phase 1 also includes production auth email delivery: custom SMTP, SPF, DKIM, DMARC, branded verification/reset templates, redirect allowlists, verified-email enforcement, CAPTCHA, and abuse limits. These are required before public signup.

### 19.4 Correct idempotency guarantee

The production guarantee is:

> **At-most-once durable session/report/progress effects with replayable committed responses.**

It is not possible to guarantee exactly-once execution of an external STT/LLM/OCR provider call across every crash boundary unless that provider supplies a usable idempotency contract. A crash after a provider responds but before a checkpoint can cause a repeated provider call.

Every operation therefore uses request hashes, fenced claim tokens, state-version compare-and-set, lease heartbeats, bounded attempts, durable provider checkpoints, and explicit unknown-outcome reconciliation. Provider idempotency keys/job IDs are passed when supported. Duplicate provider calls are measured and reconciled; duplicate durable reports, session advancement, or progress are forbidden.

The Phase 3 exit gate is revised to: a session can move between two backend processes with no shadow session and no duplicate durable turn, report, or progress effect.

### 19.5 Canonical report, progress, and job records

The canonical report is the bounded `final_report` embedded in the owned `sessions` aggregate. All report history and progress derive from completed, eligible session documents. Separate analytics or skill documents are rebuildable projections, never an alternative report source of truth.

Finalization uses majority write concern and either one atomic session update or a retryable MongoDB transaction when projections/operation rows span collections. Unknown transaction commit outcomes are retried by operation ID and reconciled against the canonical session report.

Add a durable `jobs` collection:

```json
{
  "job_id": "uuid",
  "user_id": "supabase-sub-uuid",
  "kind": "document_parse|ocr|report",
  "operation_hash": "sha256",
  "artifact_id": "uuid-or-null",
  "session_id": "uuid-or-null",
  "status": "queued|processing|completed|failed|dead_lettered",
  "attempt_count": 0,
  "claim_token": null,
  "lease_expires_at": null,
  "result": null,
  "safe_error": null,
  "created_at": "date",
  "updated_at": "date",
  "retention_expires_at": "date"
}
```

Required indexes include unique `{ job_id: 1 }`, a unique deduplication key for the selected operation scope, `{ user_id: 1, created_at: -1 }`, and `{ status: 1, lease_expires_at: 1 }`.

### 19.6 Mandatory document isolation before multi-user staging

All resume and presentation parsing/OCR must use the S3-to-SQS worker flow before multi-user staging. Only report-generation offload remains measurement-driven.

Uploads first enter a quarantine prefix. The upload intent binds the owner, exact random object key, expected content type, maximum size, checksum, expiry, and one-time completion state. Prefer a presigned POST policy when S3 must enforce a content-length range; otherwise verify `HeadObject` metadata/checksum and delete violations before enqueueing work.

The worker must:

- inspect magic bytes rather than trusting filename/content type;
- cap pages, pixels, decompressed/archive size, temporary disk, CPU, memory, and processing time;
- reject or explicitly handle encrypted documents;
- isolate or scan untrusted parser inputs;
- promote only validated objects out of quarantine;
- heartbeat SQS visibility while processing;
- classify retryable versus permanent failures;
- support poison-file handling and DLQ redrive;
- clean orphaned uploads and incomplete multipart uploads;
- handle deletion while a job is queued or running.

S3 CORS is exact and environment-specific.

### 19.7 Private-subnet egress and connection budgets

The AWS design must explicitly provide outbound connectivity for Supabase JWKS, Atlas, Sarvam, Deepgram, Azure, Bedrock, S3, SQS, ECR, Secrets Manager, and CloudWatch.

Phase 0 chooses between NAT per Availability Zone and an approved controlled-egress design. Use gateway/interface VPC endpoints where operationally and economically appropriate, configure private DNS and route tables, and restrict security-group egress where destinations permit it. Atlas uses PrivateLink when supported by the selected tier.

The budget must include NAT, VPC endpoint, cross-AZ, ALB, CloudWatch ingestion/retention, and Atlas private-networking costs—not only compute/storage. Size MongoDB connection pools and provider concurrency from the maximum ECS API/worker task counts so autoscaling cannot exhaust Atlas connections.

### 19.8 Abuse and spend controls move earlier

Before any staging or preview environment can call paid providers, implement:

- authenticated per-user and per-IP limits;
- per-operation concurrency limits;
- durable usage accounting;
- audio/page/token/time budgets;
- provider circuit breakers and timeout budgets;
- ECS API/worker maximum task counts;
- AWS Budgets and anomaly alerts;
- provider-side spend alerts where available;
- finite CloudWatch log retention and S3 lifecycle policies.

Preview deployments require authentication and small synthetic quotas. Pull requests from untrusted forks receive no cloud secrets or unrestricted staging access.

### 19.9 Versioned migration orchestration

API and worker startup validate configuration and schema compatibility but never mutate production data.

Each storage migration is a versioned, locked, one-off CI/CD task using:

1. preflight checks and backup evidence;
2. expand-compatible schema/index changes;
3. deployment of code compatible with old and new forms;
4. idempotent backfill with reconciliation output;
5. cutover after measured verification;
6. contract/removal only after the rollback compatibility window closes.

Deploy ECS images by digest. CI authenticates to AWS through OIDC and protected environments rather than long-lived deployment keys. Migration manifests, counts, checksums, logs, and failure recovery instructions are retained.

### 19.10 Fail-closed runtime and frontend configuration

The production container binds to `0.0.0.0`. Liveness is process-only. Readiness fails on missing production configuration, incompatible schema, or loss of required MongoDB connectivity.

Before staging, define and test:

- ECS health-check grace period;
- ALB idle timeout and target response budgets;
- ALB deregistration delay;
- ECS stop timeout and Uvicorn graceful-shutdown timeout;
- SQS visibility timeout/extension;
- shutdown fencing so abandoned claims become safely retryable;
- bounded executors for any blocking work that remains in the API.

A production Vercel build fails when API or Supabase public configuration is missing, malformed, or non-HTTPS. The frontend must not silently fall back to its own Vercel origin. CSP `connect-src` includes only the required AWS API and Supabase endpoints. Test CORS preflights for JSON, Authorization, and multipart traffic and configure matching S3 CORS.

The production plan targets the Vercel browser app. Continued Tauri support is a separate decision because OAuth callbacks, token storage, CORS, and update distribution differ.

### 19.11 Production credential rules and measurable gates

Production configuration rejects static AWS access keys and Bedrock API-key mode. AWS access uses task roles. CI runs working-tree and history secret scans; all development provider credentials are rotated before staging.

Trace context propagates browser → API → SQS → worker. User identifiers in logs use a keyed HMAC, not a plain hash. Metrics use low-cardinality dimensions; session IDs and user IDs belong in trace/log fields, not metric dimensions. Redaction tests verify that tokens, prompts, transcripts, resumes, presigned URLs, and provider payloads are not logged.

Phase 0 must assign numeric targets for:

- expected concurrent voice sessions and daily active users;
- p95/p99 voice and non-voice API latency;
- maximum queue age;
- RPO and RTO;
- account-deletion completion time;
- monthly staging/production/provider spending ceilings;
- maximum tolerated post-logout token-validity window;
- log and artifact retention.

Launch still requires zero cross-user access and zero duplicate durable report/progress effects.

### 19.12 Revised first execution sequence

The first implementation sequence is now:

1. approve the decisions and numeric targets in sections 17 and 19.11;
2. freeze, checksum, export, and restore-test the SQLite legacy database;
3. remove mutation/deduplication from normal startup and create explicit migration commands;
4. implement Supabase Auth, production email configuration, authenticated `apiClient`, backend JWT verification, complete ownership inventory, and inaccessible null-owner quarantine;
5. implement rate limits, durable usage accounting, and spend ceilings;
6. prove route-level authentication and cross-user isolation;
7. only then begin repository/UoW and MongoDB migration work.

No paid cloud resource should be created and no production data should be uploaded until the user has approved the organization/account, region, tier, and expected recurring cost.

## 20. Approved launch profile and cost guardrails

This section records the product decisions provided after the architecture review and supersedes the corresponding open questions in section 17.

### 20.1 Approved product decisions

| Decision | Approved direction |
|---|---|
| Production domain | To be purchased; use `app.<domain>` and `api.<domain>` after selection |
| Primary users | India |
| Login methods | Email/password, Google OAuth, and GitHub OAuth |
| Guest access | Removed; every application user must authenticate |
| Raw audio | Never retained after request processing |
| Launch size | 1,000 registered users |
| MongoDB funding | Existing USD 500 Atlas credits; treat as temporary runway, not sustainable monthly budget |
| Supabase | Free during development/private beta if limits and pause behavior are acceptable; reassess before public launch |
| Vercel | Hobby only for non-commercial development; use Pro before commercial/public production |
| AWS | Cost-efficient Mumbai deployment with strict budgets, quotas, and autoscaling ceilings |
| Legacy SQLite data | Default to encrypted offline/quarantined archive; do not attach it to the first production user |

Email signup requires verification. Google and GitHub accounts are linked according to Supabase identity rules only after duplicate-email and account-linking behavior has been tested. The guest button, callback, copy, and unauthenticated application path must be removed rather than merely hidden.

### 20.2 Region placement

Use the following default placement:

- **AWS API and workers:** Asia Pacific (Mumbai), `ap-south-1`.
- **MongoDB Atlas:** AWS Mumbai, Atlas region `AP_SOUTH_1`.
- **Supabase Auth:** choose the closest available India/Mumbai region in the project-creation UI. If an exact India region is unavailable for the selected plan, compare Singapore latency and document the resulting cross-border identity-data path before creating the production project.
- **Vercel:** global edge delivery; dynamic API and authentication traffic still terminates in the selected AWS/Supabase regions.
- **S3, SQS, ECR, Secrets Manager, and CloudWatch:** `ap-south-1` unless a service requirement explicitly dictates otherwise.

Supabase projects are infrastructure-bound to their selected region, so staging must validate the location before production creation. MongoDB Atlas supports dedicated M10+ clusters in Mumbai. The configured Bedrock model and inference profile must be invoked successfully from the production AWS account in `ap-south-1` before application rollout; documentation availability alone is not sufficient evidence.

### 20.3 Privacy-first retention schedule

These defaults minimize sensitive-data exposure while preserving useful coaching history. They can be shortened by users or adjusted after privacy/legal review, but should not be lengthened silently.

| Data class | Default retention | Enforcement |
|---|---:|---|
| Raw voice audio | No retention | Process in memory/bounded temporary storage; remove immediately after transcription/analysis, with a one-hour emergency temp-file sweeper |
| Quarantined or incomplete uploads | 24 hours | S3 lifecycle deletion |
| Successfully parsed source resume/PPT/PDF | 24 hours after successful parsing | Delete source object after checksum/result commit; user re-uploads if reprocessing is needed |
| Parsed resume/presentation content | 90 days after last use | Mongo expiration job; user can delete immediately |
| Incomplete/abandoned session state | 30 days | Scheduled deletion after no active lease/job remains |
| Completed session transcript and evidence | 12 months after completion | Scheduled deletion; retain the bounded report separately |
| Final reports and progress history | Until account deletion | User-facing core record; exportable and deletable |
| Completed operation replay payloads | 30 days | TTL after session/finalization safety window |
| Failed operation records | 7 days, unless under active incident review | TTL with safe error only |
| Product analytics events | 90 days | TTL; no transcript or document content |
| Application logs | 30 days | CloudWatch retention policy |
| Security/audit events | 180 days | Restricted log group/archive with no raw content |
| Database backups/PITR | 35 days target | Atlas backup policy selected before launch |
| S3 access/ALB access logs | 90 days | Lifecycle transition/deletion |
| Deleted-account live data | Purged within 24 hours | Orchestrated deletion across Supabase, MongoDB, S3, and queues |
| Deleted-account backup remnants | Age out within 35 days | Documented in privacy notice; inaccessible to normal application paths |

A user can delete an individual artifact, transcript, session, or account earlier. Account deletion first disables access immediately, cancels/invalidates queued jobs, and then performs idempotent deletion across every store. Reports cannot retain hidden transcript copies after transcript expiry.

### 20.4 Capacity assumptions for 1,000 users

Design and test against this initial profile:

- 1,000 registered users;
- 100 daily active users as the planning baseline;
- 20 simultaneous active practice sessions as the normal target;
- 50 simultaneous practice sessions as the pre-launch load-test target;
- one active voice operation per user/session;
- one concurrent document-processing job per user;
- no unbounded report, OCR, STT, TTS, or LLM concurrency;
- API autoscaling capped until Atlas connections and provider quotas are measured;
- worker autoscaling capped independently from API tasks.

These are engineering assumptions, not promised product limits. Replace them with observed staging data after load tests.

### 20.5 Initial user-level abuse and spend limits

Until unit economics are measured, use conservative limits:

- maximum one active practice session per user;
- maximum 30 processed voice minutes per user per day;
- maximum three completed scored sessions per user per day;
- maximum five document uploads per user per day;
- maximum 25 MB per document and the existing mode-specific bounded audio limits;
- maximum one report finalization in progress per session;
- explicit monthly per-user AI allowance enforced by a durable usage ledger;
- administrator-controlled emergency kill switches per provider and operation type.

Limits must return a clear 429/usage-limit response and must not corrupt an active session. They are configuration, not hard-coded constants, and can later vary by subscription tier.

### 20.6 Provisional cost envelope

The launch objective is to prove reliability and unit economics without allowing open-ended AI spend. Exact prices must be produced with the AWS Pricing Calculator, Atlas estimate, Supabase organization quote, provider pricing, and expected usage immediately before provisioning.

Use these provisional controls:

| Cost area | Initial policy |
|---|---|
| AWS fixed platform baseline | Target at or below USD 125/month during private beta; this is a design target, not a quote |
| Total AWS bill including Bedrock | Warning at USD 100, escalation at USD 175, and provisional monthly ceiling at USD 250 |
| Non-AWS speech/AI providers | Combined warning at USD 75 and provisional monthly ceiling at USD 150 |
| Combined AWS + external AI cash spend | Provisional ceiling USD 400/month until unit economics are reviewed |
| MongoDB Atlas | Use credits for staging/initial production, but track daily burn and forecast post-credit cost |
| Supabase | Free for development/private beta; production upgrade decision required before public availability |
| Vercel | Hobby for non-commercial development only; budget for Pro before a commercial launch |

AWS Budgets alerts alone do not stop charges. Application quotas, provider caps, worker/API maximum task counts, queue admission controls, and emergency kill switches enforce the practical ceiling. Configure alerts at approximately 50%, 75%, 90%, and 100% of each approved budget.

The low-cost private-beta topology may use one API task, workers scaled down when idle, and one controlled egress path. This is not the public-production availability topology. Before general availability, price at least two API tasks across Availability Zones and the approved highly available egress design. Do not reduce security boundaries or expose MongoDB to arbitrary public networks merely to save NAT/PrivateLink cost.

### 20.7 Free-tier limitations accepted for planning

- Supabase currently includes 50,000 MAU on Free, which is sufficient for the 1,000-user identity count, but free projects can pause and are not the final availability commitment. See [Supabase billing](https://supabase.com/docs/guides/platform/billing-on-supabase).
- MongoDB Free/Flex can support early development, but private endpoints are unavailable there. Production private networking requires an eligible dedicated cluster. See [Atlas private endpoints](https://www.mongodb.com/docs/atlas/security-cluster-private-endpoint) and [Atlas AWS regions](https://www.mongodb.com/docs/atlas/reference/amazon-aws).
- Vercel Hobby is restricted to non-commercial personal use. Use it for development only and move to Pro before commercial production. See [Vercel Hobby](https://vercel.com/docs/plans/hobby).

Credits and free quotas reduce temporary cash outlay; they do not remove the need to model steady-state cost.

### 20.8 Remaining gates before Phase 0 execution

Only these inputs remain:

1. purchase/select the production domain;
2. confirm which AWS account and MongoDB Atlas organization/project will own production;
3. create or select Supabase staging and production organizations/projects after reviewing any recurring cost;
4. confirm the provisional USD 250 AWS and USD 400 combined infrastructure/provider ceilings, or provide replacements;
5. approve the retention schedule above;
6. decide whether the browser-only Vercel app replaces Tauri for production or Tauri remains a separately supported client.

Local implementation can begin before the domain is purchased by using localhost and temporary staging callback URLs. Paid resources, production uploads, and public exposure still require explicit approval.

## 21. Final readiness corrections and operating targets

This section completes the final consistency review and supersedes any remaining ambiguity in sections 17 and 20.

### 21.1 What may start before the domain is purchased

Local **Phase 0 inventory and legacy-freeze work** may begin before domain purchase. Phase 1 schema/auth mutations must not begin until the SQLite database has been frozen, checksummed, exported, and restore-tested.

No cloud provisioning, paid-plan activation, production-data upload, or public exposure is authorized by this plan alone.

### 21.2 Production client decision

The first production release is **browser-only on Vercel**. Tauri remains a development/legacy client and is outside the production launch scope. Supporting Tauri later requires a separate OAuth callback, secure token-storage, CORS, signing, and update-distribution design.

### 21.3 Authentication email and token targets

Use **Amazon SES in `ap-south-1` as the preferred SMTP provider** for Supabase verification, password-reset, and security emails, subject to SES regional availability and production-access approval in the chosen AWS account. Configure a dedicated sender subdomain after domain purchase, including SPF, DKIM, DMARC, bounce/complaint handling, and branded templates.

Operating targets:

- access-token lifetime and maximum normal post-logout validity window: **15 minutes**;
- account deletion or administrative disablement: blocked immediately through the application-user tombstone even if an access token remains cryptographically valid;
- verified email required for email/password application access;
- OAuth callback allowlist limited to localhost, controlled staging, and production domains;
- Google/GitHub identity linking and duplicate-email behavior verified before enabling both providers publicly.

### 21.4 Raw-audio privacy promise

The application promise is **no durable first-party raw-audio retention**. Audio may exist only in bounded memory or encrypted temporary storage while a request is processed and must be removed on success, error, timeout, cancellation, task shutdown, or sweeper recovery.

Before launch, verify and document each STT/pronunciation provider's retention, training, regional-processing, and deletion terms. Configure zero-retention or the shortest available provider retention and opt out of model training where supported. If a provider cannot meet the published privacy policy, it cannot receive production audio.

### 21.5 Reliability and performance objectives

Initial measurable objectives for staging and launch:

| Objective | Target |
|---|---:|
| Ordinary authenticated non-AI API latency | p95 <= 750 ms; p99 <= 1.5 s |
| Synchronous voice-turn response | p95 <= 12 s; p99 <= 20 s |
| Accepted async job start delay | p95 <= 30 s |
| Oldest healthy queue item | less than 5 minutes |
| Availability after multi-task production launch | 99.9% monthly target |
| MongoDB/application-data RPO | 15 minutes or better |
| Service RTO | 4 hours or better |
| Live-store account deletion | within 24 hours |
| Backup-remnant expiry after deletion | within 35 days |
| Normal post-logout token exposure | no more than 15 minutes |
| Cross-user data access | zero tolerated |
| Duplicate durable report/progress effects | zero tolerated |

Provider outages may prevent the voice-latency target; those failures must be bounded, observable, and presented honestly rather than leaving requests indefinitely active.

### 21.6 Complete capacity model

Use these initial sizing inputs in load tests and cost calculations:

- 1,000 registered users and 100 DAU planning baseline;
- typical practice session: 15 minutes;
- p95 practice session: 45 minutes;
- maximum supported session: 60 minutes unless a mode has a lower limit;
- average 10 voice turns per conversational session;
- normal target: 20 simultaneous practice sessions;
- load-test target: 50 simultaneous practice sessions;
- burst test: 100 voice requests beginning within one minute, with admission control rather than unlimited fan-out;
- planning workload: up to 1,500 processed voice minutes/day at the 100-DAU baseline;
- document workload: 10% of DAU uploading one document/day, plus a 5x burst test;
- one active voice operation and one document job per user;
- API private beta: one task only after restart safety is proven locally;
- public production: minimum two API tasks across Availability Zones;
- worker tasks: scale independently, with a hard maximum defined from provider quotas and MongoDB connections;
- initial MongoDB pool budget: maximum 20 connections per API/worker process and maximum 80 application connections across the first production service, recalibrated from Atlas tier limits;
- bounded executor/provider-call concurrency per task; no concurrency derived solely from incoming request count.

The staging load report must record arrival rate, payload size, provider latency, bandwidth, CPU, memory, temporary disk, MongoDB latency/connections, retries, SQS age, and per-session variable cost.

### 21.7 Cost scope correction

The USD 400 figure in section 20.6 is an **AWS plus external AI operating ceiling**, not an all-in company infrastructure ceiling. It excludes MongoDB after credits, paid Supabase, Vercel Pro, transactional email, domain/DNS, taxes, and support.

Recommended initial all-in ceiling:

- **USD 500/month cash spend** during private beta and initial 1,000-user launch;
- MongoDB credits are tracked as consumed cost even when current cash payment is zero;
- an explicit forecast is required for the first month after Atlas credits expire;
- no paid tier or resource may be upgraded automatically beyond the approved ceiling;
- unit cost is reported per active user, completed eligible session, processed voice minute, document, and report.

The USD 500 all-in ceiling is a recommendation and remains the only financial value requiring user confirmation. If expected usage cannot fit it, the application must reduce free usage quotas, optimize provider/model choices, add a paid plan, or obtain a larger approved budget before admitting more users.

A durable usage ledger converts current provider prices into global and per-user monthly allowances. Daily limits alone are insufficient: admission checks must reserve estimated cost before provider invocation, settle actual usage afterward, and stop new paid work when the global ceiling is reached.

### 21.8 Free-tier environment restrictions

- **Vercel Hobby:** non-commercial local/personal development only. Commercial beta or production uses Vercel Pro.
- **Supabase Free:** development or tightly controlled private beta only when pause behavior, email throughput, backup, RPO/RTO, and support limitations are explicitly accepted. Public production upgrades to a plan that satisfies the approved reliability targets.
- **MongoDB Free/Flex:** development only. Production uses an Atlas tier supporting the required transaction, backup, connection, and private-networking behavior; credits may fund that tier temporarily.
- Real-user beta data is treated as production data for security, privacy, deletion, and backup controls even when user access is invite-only.

### 21.9 Remaining user and provisioning decisions

The technical plan, retention policy, launch capacity model, and browser-only product direction are now complete. Remaining inputs are:

1. the production domain after purchase;
2. the AWS account and MongoDB Atlas organization/project that will own staging and production;
3. the Supabase organizations/projects and exact region shown as available at creation time;
4. confirmation or replacement of the recommended **USD 500/month all-in ceiling**;
5. confirmation that Amazon SES should be used for production auth email after the domain is available.

Items 1–3 and 5 do not block local Phase 0 preservation work. They block cloud provisioning and completion of production authentication configuration.

## 22. Architecture amendment — usage-based Lambda and DynamoDB

This section is normative and supersedes MongoDB Atlas, ECS/Fargate, ALB, NAT, and private-endpoint requirements elsewhere in this document for the initial launch. Those sections remain historical context for a possible later always-on/high-availability deployment.

### 22.1 Initial launch topology

- Vercel hosts the React/Vite SPA.
- Supabase provides email/password, Google, and GitHub authentication.
- AWS Lambda runs bounded stateless FastAPI operations from a container image.
- DynamoDB in `ap-south-1` stores all durable user, session, operation, report, progress, artifact-metadata, and telemetry records.
- S3 stores source documents and other bounded temporary objects; raw audio is not durably retained.
- SQS invokes bounded asynchronous Lambda workers for work that cannot safely complete in the browser request.
- The initial release does not provision EC2, an always-running ECS service, ALB, NAT Gateway, MongoDB Atlas, or database private networking.

The current backend is not deployable to this topology unchanged. SQLite startup mutation, globally shared records, process-local engine state, large multipart requests, and native/long-running work must be removed or isolated before each affected route is enabled.

### 22.2 DynamoDB ownership and billing rules

- Use provisioned capacity for the free-tier beta: start at 5 RCU / 5 WCU and cap autoscaling at 25 RCU / 25 WCU. Do not switch to on-demand capacity or raise the cap without measured load evidence and budget approval.
- Use separate `eloquence-staging` and `eloquence-production` tables.
- Derive the user partition scope exclusively from the verified Supabase JWT `sub` claim.
- Every user-facing operation must use `GetItem`, `Query`, conditional writes, batch operations, or transactions with user-scoped keys; request-path table scans are forbidden.
- Use condition expressions, client operation IDs, request hashes, leases, optimistic state versions, and `TransactWriteItems` to preserve existing replay/finalization guarantees.
- Keep every item bounded below DynamoDB's 400 KB hard limit. Store transcript turns as paginated items and source files in S3.
- Enable point-in-time recovery before storing real user data.
- Use TTL only for approved retention cleanup. Expired data must be treated as unavailable before asynchronous TTL deletion occurs.
- Lambda accesses DynamoDB through its IAM execution role. DynamoDB introduces no database password or frontend secret.

`dynamodb_requirement.md` is the active requirements scratchpad. The final `dynamodb_data_model.md`, capacity/cost analysis, DynamoDB Local validation, and generated CDK are required before table provisioning.

### 22.3 Migration and route enablement

1. Implement Supabase JWT verification and immutable current-user context.
2. Define repository contracts around existing behavior.
3. Create the validated DynamoDB model from confirmed access patterns.
4. Generate and review the Python data-access layer and CDK table definition.
5. Port one bounded aggregate at a time while preserving cross-user and replay tests.
6. Make conversation, presentation, resume interview, and social engines rehydratable without process-local correctness dependencies.
7. Move large uploads to presigned S3 flows and long work to SQS-triggered jobs.
8. Package and smoke-test native dependencies in the Lambda container; disable routes that exceed payload, timeout, memory, or temporary-storage limits.
9. Import approved legacy data only through a checksum/reconciliation migration. Unowned historical data remains offline.
10. Open production only after two-user isolation, restart recovery, idempotent finalization, retention, and account-deletion checks pass.

### 22.4 Cost posture

DynamoDB provisioned free-tier capacity and Lambda remove the dedicated Atlas cluster and always-on API-task costs from the initial design. During beta, database throughput is deliberately capped at 25 RCU / 25 WCU; a measured capacity review is required before increasing the cap or switching DynamoDB to on-demand. Cost scales mainly with Lambda execution duration/memory, DynamoDB storage or capacity beyond the free allocation, provider calls, logs, and data transfer. Budget alarms, Lambda reserved-concurrency limits, per-user quotas, S3 lifecycle policies, and CloudWatch retention remain mandatory before public signup.
