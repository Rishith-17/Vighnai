# Deployment runbook

Two independent pieces: a static frontend on a free CDN host, and an owner-scoped
backend on AWS. Nothing in this repository provisions cloud resources on its own —
every step below is an explicit command you run and can review first.

## Architecture and why

| Piece | Choice | Reason |
|---|---|---|
| Frontend | Vercel (or Cloudflare Pages / Netlify) | A Vite SPA is static files. These hosts are free at this scale, give HTTPS and a global CDN, and keep frontend traffic off the AWS bill. |
| Backend | Lambda container image + Function URL | Scales to zero, so cost follows usage. A container is required because speech metrics shell out to `ffmpeg`. |
| Data | One DynamoDB table, provisioned 5 RCU / 5 WCU | The always-free allowance is 25 GB plus 25 provisioned RCU/WCU. On-demand is *not* covered by that allowance, so provisioned is the free-tier choice. |
| Secrets | SSM Parameter Store SecureString | Keeps provider keys out of git, templates, and deployment state. |

### Why a Function URL and not API Gateway

API Gateway caps an integration at 29 seconds. A spoken turn can exceed that:
transcription, then a model call, then scoring. A Function URL is bounded by the
function timeout instead, so a slow turn returns a real answer rather than a
gateway timeout.

The trade-off: if p99 turn latency ever approaches the timeout, the fix is to move
scoring behind a queue and have the client poll. The operation-lease and replay
design already supports that, but it needs frontend polling work, so it is
deliberately not part of this deployment.

## Cost controls that ship with the stack

- **Monthly budget** with alerts at 20%, 80%, and forecast-over-100%. The email is
  a required parameter; provisioning without a cost alert is how a free-tier
  account produces a surprise bill.
- **Reserved concurrency (default 5)** caps parallel invocations, so a retry storm
  cannot fan out into an unbounded bill.
- **Log retention (default 14 days)**. Indefinite retention accrues storage cost forever.
- **ECR lifecycle policy** expires untagged layers after a day and keeps 5 images,
  staying inside the 500 MB registry allowance.
- **DynamoDB throttle alarms** so capacity problems surface as alerts rather than
  as silent user-visible failures.
- **TTL enabled** on `retention_expires_epoch`, which is what actually enforces the
  documented retention window.

## Backend deployment

Prerequisites: AWS CLI authenticated, Docker running, a Supabase project.

### 1. Foundation stack

Review the change set before anything is created:

```bash
aws cloudformation deploy \
  --template-file infra/foundation.yaml \
  --stack-name vighnai-foundation-staging \
  --capabilities CAPABILITY_NAMED_IAM \
  --region ap-south-1 \
  --parameter-overrides \
      EnvironmentName=staging \
      BudgetAlertEmail=you@example.com \
      MonthlyBudgetUsd=5 \
      BedrockRegion=ap-south-1 \
  --no-execute-changeset
```

That prints a change set to inspect. Re-run without `--no-execute-changeset` to
apply. Confirm the budget subscription email that arrives afterwards.

The table uses `DeletionPolicy: Retain`, so deleting the stack never destroys user
data. Removing data is a separate, deliberate act.

### 2. Secrets

Written directly to SSM so they never enter a template, git, or state file:

```bash
for NAME in SARVAM_API_KEY DEEPGRAM_API_KEY AZURE_SPEECH_KEY; do
  aws ssm put-parameter --type SecureString --overwrite \
    --name "/vighnai/staging/${NAME}" --value "REPLACE_ME" --region ap-south-1
done
```

Only names on the allow-list in `app/secret_loader.py` are ever read into the
process. Anything else under that path is ignored, so a stray parameter cannot
become application configuration.

The scoring model is invoked through the execution role, so no long-lived AWS
access key is created anywhere.

### 3. Build and push the image

```bash
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
REGION=ap-south-1
REPO="${ACCOUNT}.dkr.ecr.${REGION}.amazonaws.com/vighnai-backend-staging"

aws ecr get-login-password --region "${REGION}" \
  | docker login --username AWS --password-stdin "${ACCOUNT}.dkr.ecr.${REGION}.amazonaws.com"

docker build -t "${REPO}:$(git rev-parse --short HEAD)" src-python
docker push "${REPO}:$(git rev-parse --short HEAD)"
```

Deploy by digest rather than tag so a redeploy cannot silently change code:

```bash
aws ecr describe-images --repository-name vighnai-backend-staging \
  --image-ids imageTag=$(git rev-parse --short HEAD) \
  --query 'imageDetails[0].imageDigest' --output text --region "${REGION}"
```

### 4. Service stack

```bash
aws cloudformation deploy \
  --template-file infra/service.yaml \
  --stack-name vighnai-service-staging \
  --region ap-south-1 \
  --parameter-overrides \
      EnvironmentName=staging \
      ImageUri="${REPO}@sha256:REPLACE_WITH_DIGEST" \
      AllowedFrontendOrigins=https://vighnai.in,https://www.vighnai.in \
      SupabaseJwtIssuer=https://YOUR_REF.supabase.co/auth/v1 \
      BedrockRegion=ap-south-1 \
  --no-execute-changeset
```

`AllowedFrontendOrigins` accepts a comma-separated list of explicit HTTPS origins
(for example the apex and `www`). Wildcards are deliberately not used.

### 5. Verify

```bash
BACKEND=$(aws cloudformation describe-stacks --stack-name vighnai-service-staging \
  --query "Stacks[0].Outputs[?OutputKey=='BackendUrl'].OutputValue" --output text)

curl -fsS "${BACKEND}health"                 # expect 200
curl -s -o /dev/null -w '%{http_code}\n' "${BACKEND}api/home"   # expect 401
```

A 401 on `/api/home` without a token is the correct result: every account-scoped
route fails closed.

## Frontend deployment

The frontend needs two things: the backend URL and Supabase's public keys. No
server secret ever belongs in a `VITE_` variable, because those are compiled into
the JavaScript bundle that anyone can read.

Set these as build environment variables on the host:

```
VITE_API_BASE_URL=https://<function-url-id>.lambda-url.<region>.on.aws
VITE_SUPABASE_URL=https://YOUR_REF.supabase.co
VITE_SUPABASE_PUBLISHABLE_KEY=<publishable key>
```

Then deploy:

```bash
npx vercel --prod        # or: npx netlify deploy --prod --dir=dist
```

`vercel.json` already sets HSTS, `X-Frame-Options: DENY`, `nosniff`, a referrer
policy, and a permissions policy that allows the microphone but denies camera and
geolocation. It also rewrites `/auth/callback` to the SPA so Supabase redirects
resolve, fingerprints assets as immutable, and keeps `index.html` uncached so a
deploy takes effect immediately.

### Wiring the two together

Three values must agree, or requests fail in ways that look unrelated:

1. `AllowedFrontendOrigin` on the service stack must equal the deployed frontend origin exactly.
2. `VITE_API_BASE_URL` must equal the Function URL, including the trailing slash behaviour the client expects.
3. Supabase **Authentication → URL Configuration** must list the frontend origin as a redirect URL, or sign-in bounces back to nothing.

Authentication travels as a `Authorization: Bearer` header, not a cookie, so the
CORS configuration deliberately sets `AllowCredentials: false`. There is no
cross-site cookie to protect, which removes CSRF from the threat model.

## Known limitations, stated plainly

- **No S3 yet.** Oversized documents are rejected with HTTP 413 rather than spilled
  to object storage. Decks cap at 60 slides, resume text at 20,000 characters,
  Honsla scripts at 16,000 UTF-8 bytes. Raw uploaded bytes are never persisted.
- **Cold starts.** A container image with `ffmpeg` takes a few seconds to start
  cold. Acceptable for a practice app; provisioned concurrency would fix it but
  bills hourly and is not free.
- **Single region.** The table is regional with no cross-region replication.
- **Rate limiting is concurrency-based only.** Reserved concurrency bounds total
  load but does not stop one authenticated user from consuming a share of it. Per-user
  quotas would need application-level accounting.
