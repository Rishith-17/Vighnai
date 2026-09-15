# Initial launch inputs

Do not paste secret values into chat or commit them to Git. Enter frontend public values in Vercel and server secrets in AWS. Configure OAuth client secrets directly in the Supabase dashboard.

## Required now

### Supabase

- Production project URL (`VITE_SUPABASE_URL`)
- Publishable browser key (`VITE_SUPABASE_PUBLISHABLE_KEY`)
- Email/password enabled with email verification
- Google provider configured in Supabase with its OAuth client ID and secret
- GitHub provider configured in Supabase with its OAuth App client ID and secret
- Site URL and allowed redirects for local development, Vercel preview, and production

Never expose the Supabase service-role key to the frontend.

### AWS authentication

- Install the current AWS CLI v2 for Windows.
- Prefer `aws login` for browser-based console authentication and temporary credentials.
- Use `aws configure sso` only when the AWS organization already uses IAM Identity Center.
- Set the default region to `ap-south-1` and verify the session with `aws sts get-caller-identity`.
- Never paste AWS access keys into chat, commit them, or place them in Vercel.

### DynamoDB

No database username, password, connection URI, or private networking is required. The Lambda execution role receives only the DynamoDB actions it needs for the environment-specific table.

Initial free-tier beta settings:

- Billing mode: provisioned capacity (`PROVISIONED`)
- Table class: Standard
- Region: `ap-south-1`
- Start capacity: 5 read capacity units (RCU) and 5 write capacity units (WCU)
- Hard beta ceiling: 25 RCU and 25 WCU; autoscaling must not exceed this without approved budget increase
- Table names: `eloquence-staging` and `eloquence-production`
- Encryption: AWS-owned encryption initially
- Point-in-time recovery: defer for the free-tier beta; enable before broad real-user launch
- TTL: use only for approved temporary/retention-bound records
- Streams: disabled until a concrete consumer is implemented

The 25 RCU/25 WCU and first 25 GB Standard-table allocation are the applicable free-tier boundary. Provisioned capacity may throttle bursts above the configured ceiling; do not silently exceed it. After staging measurement confirms the workload needs more, approve an increase or deliberately switch to on-demand pricing.

The data model must be validated against every user-scoped access pattern before CDK creates a table. Never use table scans for user requests, and derive the partition scope from the verified Supabase JWT `sub` claim.

### AWS resources

- AWS account ID and confirmed deployment region (`ap-south-1`)
- Permission to create Lambda, DynamoDB, ECR, S3, SQS, CloudWatch, IAM deployment roles, and Secrets Manager entries
- Bedrock model access in `ap-south-1`, using the Lambda execution role rather than static AWS keys
- A unique S3 upload bucket name and application deployment name

### Vercel

- Vercel CLI authenticated locally or the Git repository connected in Vercel
- Team/account and project name
- Production domain when purchased
- Public frontend environment values from `.env.example`

### Existing AI/speech providers

The backend already defines variables for Sarvam, Azure Speech, Deepgram, and Bedrock. Confirm each production account's region/quota and rotate any development credential before launch. Store external provider secrets in AWS Secrets Manager/Lambda configuration, never in Vercel.

## Product information required before open signup

- Support/contact email
- Terms of Use URL
- Privacy Policy URL explaining external AI/speech processing
- Account deletion and data-export contact or workflow
- Per-user daily limits for interviews, speech minutes, OCR, and reports

## Not required for the first build

- EC2 or an always-running ECS service
- NAT Gateway or private subnets
- Application Load Balancer
- Database credentials or private database networking
- WAF

These can be introduced only after measured usage and reliability requirements justify their fixed cost.
