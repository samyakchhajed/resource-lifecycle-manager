# Architectural Design Decisions - resource-lifecycle-manager

## 1. Control Plane, Discovery & State

### Decision: One Mumbai control plane, regional clients

- **Chosen:** Keep Lambda, both DynamoDB tables, SNS, EventBridge and CloudWatch in Mumbai. Check only the unique region names configured in `GLOBAL.regions`, currently Mumbai and Singapore. Use region-specific AWS clients rather than deploying a second application stack.

- **Rationale:** One deployment and one state store are easier to operate. Singapore does not need another scheduler, Lambda or tables. A Singapore failure is reported while Mumbai is processed first and can continue independently. Unsupported regions fail validation rather than silently expanding scope.

- **Consequence:** Adding a region requires coordinated allowlist, read-IAM and test changes, an available Resource Explorer index/view, and a configuration update. Additional regions must not gain mutation permissions automatically.

### Decision: Resource Explorer discovery with explicit coverage limits

- **Chosen:** Use paginated Resource Explorer inventory and target only supported resource types. Treat incomplete discovery as unsafe for enforcement. Use targeted service reads when action eligibility or interface endpoint classification needs confirmation.

- **Rationale:** Discovery should not require a separate full-service inventory framework. Resource Explorer cannot guarantee coverage of every AWS resource, and tag visibility is distinct from inventory completeness.

- **Consequence:** Unknown tags are reported as unknown, not confirmed missing expiry. Age is time since first seen by RLM, not a verified creation timestamp. Finding a resource does not prove it is running, idle or billed.

### Decision: Separate catalog configuration from runtime state

- **Chosen:** `rlm-catalog` holds `GLOBAL` settings and type-specific EC2/ECS policies. `rlm-state` holds first-seen timestamps, finding notification receipts, grace/action progress and the conditional run lease. Use on-demand capacity for both tables.

- **Rationale:** Policy changes remain separate from execution history. Persisted receipts support duplicate suppression and warning-before-action behavior across Lambda invocations. On-demand capacity avoids fixed provisioned throughput for a small daily job.

- **Consequence:** DynamoDB is retained infrastructure and may consume credits. Notification state is not disposable while the monitor is active; deleting it can cause repeat warnings and reset first-seen age.

---

## 2. Lifecycle Rules & Enforcement Safety

### Decision: Explicit expiry and finite keep exceptions

- **Chosen:** Accept `expiry` dates or date-times explicitly using Mumbai's `+05:30` offset. A date-only expiry remains valid through that Mumbai calendar date. Evaluate configured age limits independently. A `keep=true` exception requires `keep-reason` and a future `keep-until`.

- **Rationale:** Time-zone rules must be predictable, and permanent undocumented exemptions undermine lifecycle governance.

- **Consequence:** A valid keep exception suppresses expiry evaluation but not the independent age rule. Invalid tags or unknown visibility do not qualify for automatic stopping.

### Decision: Layered enforcement gates, default audit mode

- **Chosen:** Default to `AUDIT_ONLY`, with EC2/ECS action switches disabled. Optional Mumbai enforcement requires enabled catalog actions, valid protection configuration, complete discovery, a prior warning accepted by SNS, elapsed grace, live eligibility checks and the per-run action limit.

- **Rationale:** Discovery or a missing tag alone is insufficient justification to stop a workload. Findings require review before enforcement.

- **Consequence:** Protected resource ARNs and the manager's project tag prevent self-interference. The Terraform backend bucket is included in protection configuration. Live protection checks and fail-closed conditions remain necessary even after a warning. Singapore never enforces.

### Decision: Bounded, code-defined EC2/ECS actions

- **Chosen:** Only eligible EC2 stops and ECS service scale-to-zero have action handlers. No automatic deletion. Non-stoppable Spot instances and unsafe or unknown eligibility remain report-only. ECS autoscaling configuration prevents an unsafe scale-to-zero decision rather than being edited automatically.

- **Rationale:** A reversible intent needs explicit service semantics. Stopping a standalone Fargate task does not resume that same task, and broad service mutation substantially increases risk.

- **Consequence:** EC2 checks include root-device and Spot eligibility. ECS records the original desired count and verifies task counts; desired count zero alone is not completion. Restoring the previous count is a manual operation, not an automatic restart promise.

### Decision: Conditional lease, persisted progress and bounded retries

- **Chosen:** Use a DynamoDB conditional run lease to prevent overlapping work. Persist action attempts and progress, distinguish pending transitions from completion, and retry only recognized transient errors with bounded attempts.

- **Rationale:** Scheduled and manual invocations can overlap; service transitions can outlast a request. Blind retries or repeated stop calls can cause unnecessary mutations and misleading success reports.

- **Consequence:** A lease is released only by its owner. Expiry allows recovery after a crashed invocation. Retrying or reconciling an action must retain its original warning and restore metadata.

---

## 3. Notifications & Delivery

### Decision: Deterministic, concise SNS reports and operational logs

- **Chosen:** Build report text in code without an AI dependency. Use short resource labels, redact full ARNs/account IDs from email, split messages safely by UTF-8 size, and track successful finding notifications. Log run summaries and findings without full resource ARNs.

- **Rationale:** Alerts must remain understandable without another paid model or an untrusted summarization layer. New issues should be visible without resending unchanged findings daily.

- **Consequence:** New findings, configuration warnings, failures and action outcomes can notify. Clean or unchanged runs log without routine inventory emails. Duplicate-finding suppression does not promise suppression of recurring operational failures.

### Decision: Local Terraform delivery and AWS-owned encryption

- **Chosen:** Build a Lambda ZIP locally, deploy with Terraform, and retain an S3 backend with native state locking. No GitHub Actions pipeline is required. Keep table deletion protection and AWS-owned encryption configuration (`server_side_encryption.enabled = false`; encryption at rest remains enabled).

- **Rationale:** The project uses a local deployment workflow. A customer-managed KMS key and deployment pipeline are unnecessary dependencies. State, shared discovery resources and unrelated workloads must survive routine updates.

- **Consequence:** Terraform refreshes managed DynamoDB items with `GetItem`; local tfstate does not remove that need. Historical KMS invalid-token errors also blocked reads and in-place encryption updates. An explicitly approved RLM-only rebuild restored operation, but did not establish the authentication root cause. That destructive recovery is not a normal deployment procedure.

---

## 4. Implementation & Operating Decisions

### Decision: Local AWS CLI and Terraform workflow
- **Chosen:** Run AWS CLI and Terraform from a local development machine. Do not use GitHub Actions. A GitHub repository is optional for version control.
- **Rejected:** A CI/CD pipeline or a GitHub repository as a deployment requirement.
- **Rationale:** The project uses a local deployment workflow. Terraform deploys a local Lambda package and does not need GitHub to locate the source.

### Decision: One Python Lambda with multiple modules
- **Chosen:** Use one scheduled Lambda function with a Python package containing an entry point, rule logic, and AWS adapters.
- **Rejected:** Creating one Lambda function for every Python file.
- **Rationale:** A Python module is not a Lambda function. One handler can import the other modules in the same deployment package. Separate functions can be introduced later if security isolation or scaling requires them.

### Decision: Build the Lambda package locally
- **Chosen:** Test the Python package locally, build a Lambda-compatible ZIP, and have Terraform deploy that local artifact.
- **Rejected:** Requiring GitHub or GitHub Actions to package or deploy the code.
- **Rationale:** This keeps the code and deployment workflow under local control and allows unit tests before any AWS resources are deployed.

### Decision: Project resource naming standard
- **Chosen:** Name project resources `rlm-{component}` using lowercase letters, digits, and hyphens.
- **Rejected:** Including a person's name or AWS account ID in resource names.
- **Rationale:** The prefix consistently identifies the project without personal or account information. A globally unique S3 bucket may require a generated suffix as part of its component.

### Decision: Manager resource tags and protection
- **Chosen:** Tag manager-owned resources with `project=resource-lifecycle-manager` and `expiry=never`, and maintain an explicit protected-resource mechanism.
- **Rejected:** Relying on tags alone to prevent the manager or its state bucket from being acted on.
- **Rationale:** The manager and state bucket are intended to remain in place and must never be treated as cleanup targets.

### Decision: Tags for resources belonging to other projects

- **Chosen:** Use `project` to identify the owning project and `expiry` to express the intended lifetime. Apply these tags to supported resources where tagging is available.

| Tag | Example key | Meaning |
| :--- | :--- | :--- |
| `project` | `football-life-simulation` | Identifies the project that owns the resource. |
| `expiry` | `2027-01-10` | Remains valid through that calendar date in Mumbai time. |
| `expiry` (exact-time alternative) | `2027-01-10T18:00:00+05:30` | Expires at the specified instant; replaces the date-only value. |

For a temporary keep exception, add all three tags:

```text
keep        = true
keep-reason = Required for demonstration
keep-until  = 2027-01-15
```

- **Behavior:** A valid keep exception suppresses expiry findings until its deadline; configured age checks remain independent. EC2 instances and ECS services receive expiry evaluation. The `project` tag identifies ownership, but missing project tags are not currently reported. Selected networking resources receive presence warnings regardless of expiry or keep tags.
- **Protection boundary:** Reserve `project=resource-lifecycle-manager` and `expiry=never` for the manager's own protected resources. Applying the manager's project tag to another workload would exclude it from normal evaluation.
- **Rationale:** Consistent ownership and lifetime tags make resources understandable without claiming that every documented tag is an enforced rule.

### Decision: One expiry tag supports dates and date-times
- **Chosen:** Use a single `expiry` tag. Accept `YYYY-MM-DD` or an ISO 8601 date-time with the Mumbai offset, such as `2026-12-10T18:00:00+05:30`. A date-only value remains valid through that date in Mumbai; a date-time expires at the supplied instant. Reserve `expiry=never` for protected manager resources.
- **Rejected:** Separate date and time tags, or an unlimited `expiry=never` exemption for other resources.
- **Rationale:** Date-only values are easy to set for ordinary resources; a date-time supports precise short-lived tests. One tag keeps the tagging schema simple, while finite expiries ensure other resources are reviewed.

### Decision: Invalid expiry values are report-only
- **Chosen:** Flag malformed expiry values as invalid and do not act on them. The email may explain the accepted format; tag correction remains manual.
- **Rejected:** Guessing the intended date or automatically updating the resource tag.
- **Rationale:** The manager cannot reliably infer the intended lifetime. An incorrect guess or automatic edit could cause an unwanted stop.

### Decision: Local workflow and sanitized proof
- **Chosen:** Do not add personal owner tags or multi-user approval steps. Crop or redact account IDs, ARNs, resource IDs, email addresses, and other identifying details from repository screenshots. Keep credentials, raw Terraform state/plans, and unredacted logs out of the repository.
- **Rejected:** Adding personal identity fields or exposing AWS-generated identifiers in proof artifacts.
- **Rationale:** The account uses a local administration workflow. AWS-generated identifiers can still appear in the console and state, so screenshot handling is separate from resource naming.

### Decision: Use service APIs only for specific resource details
- **Chosen:** Read ECS service tags through `ecs:ListTagsForResource` when Resource Explorer omits them. Call other service APIs only for authoritative age or a specifically supported action handler's pre-action and post-action checks.
- **Rejected:** Adding broad per-service discovery fallbacks for every unsupported type.
- **Rationale:** ECS tag visibility is required to evaluate expiry rules; an unknown tag state must not be mistaken for an absent expiry. The targeted ECS lookup fills that gap without expanding initial discovery into a large set of service integrations.

### Decision: Keep IAM resources outside cleanup discovery
- **Chosen:** Do not inventory or act on IAM resources. Manage the manager Lambda's own least-privilege execution role with Terraform after its required API permissions are known.
- **Rejected:** Inspecting or modifying arbitrary IAM resources, or omitting the Lambda execution role entirely.
- **Rationale:** Arbitrary IAM changes are high risk, while the Lambda still needs its own role to operate.

### Decision: Create the Terraform state bucket manually
- **Chosen:** Create the S3 state bucket manually, with public access blocked, encryption, and versioning; keep it outside the Terraform state that uses it.
- **Rejected:** Managing the backend bucket in the project state stored in that same bucket.
- **Rationale:** The state backend must exist before Terraform can use it, and separating it avoids the bootstrap cycle.

### Decision: Limit DynamoDB to two application tables
- **Chosen:** Use `rlm-catalog` for global settings and per-type catalog/configuration items, and `rlm-state` for per-resource first-seen timestamps, warning/grace state, pending-action state, and a conditional single-run lease item. Use S3-native Terraform backend locking; do not create a DynamoDB lock table.
- **Rejected:** Separate tables for each configuration or state concern, or a third DynamoDB table for Terraform locking.
- **Rationale:** The two access patterns are distinct and easier to maintain in separate tables, while the S3 backend lock file avoids exceeding the project's two-table limit. Use CloudWatch Logs, not DynamoDB, for debugging records.

### Decision: Start the one-hour grace period only after SNS accepts the warning
- **Chosen:** Use a one-hour grace period. On first detection, the Lambda publishes the warning to SNS. Only if the SNS `Publish` call succeeds does it store the run timestamp as `notified_at`; that stored timestamp is the grace-period start used by the code. This confirms SNS accepted the message; it does not confirm that an email reached or was read from the recipient's inbox. Never stop in the warning run. A later scheduled run may consider the stop only when at least one hour has elapsed since the stored timestamp and every other action gate passes.
- **Rejected:** Treating SNS `Publish` success as proof of email delivery, backdating grace to the tag's expiry instant, starting grace when SNS rejects the publish request, or stopping in the warning run.
- **Rationale:** The grace clock has a precise, code-observable start time. If publishing fails, the finding is not marked notified and cannot pass the action gate. Before enabling enforcement, the SNS email subscription and report delivery must be confirmed. With the rolling 24-hour schedule, the next opportunity is the next scheduled invocation, not a timer firing exactly one hour after the warning. High cost does not bypass this gate.

### Decision: No delete actions
- **Chosen:** The manager may read/check resources and perform explicitly enabled reversible stop actions. It must not issue delete actions against target resources.
- **Rejected:** Automatically deleting resources, including stateless resources.
- **Rationale:** Stop actions are intended to be reversible; deletion is outside the approved scope. Manual Terraform cleanup of test stacks is separate from cleanup actions performed by the manager.

### Decision: EC2 and ECS are tested stop-handler candidates
- **Chosen:** Test EC2 instance stop and ECS service scale-to-zero as separate handlers. Do not scale Auto Scaling groups to zero. They are outside current resource alerts and actions.
- **Rejected:** Scaling an Auto Scaling group to zero under the no-delete policy.
- **Rationale:** Disposable-resource tests confirmed that EC2 stop preserves the instance and ECS scale-to-zero preserves the service for later recovery. Scaling an Auto Scaling group down to zero terminates its member instances, so it is not a stop operation under this policy. 

### Decision: Bound the number of stops per run
- **Chosen:** Set the initial maximum to five stop actions per run. If eligible actions exceed the cap, perform no stops in that run, report-only, and alert. Revisit the value after audit-mode results.
- **Rejected:** Treating "no deletes" as the only safety limit.
- **Rationale:** A cap of five is the selected initial bound; reviewing audit results can justify changing it before enforcement. A numeric cap limits the impact of a bad rule or unexpectedly large finding set.

### Decision: Limit retries and escalate unresolved failures
- **Chosen:** Allow two retries after an initial retryable action API failure (three attempts total) with bounded backoff, then log and send an alert. Non-retryable failures stop immediately. Persist each attempt before the call and reconcile interrupted operations from live service state. Distinguish invocation/run failures from action API failures.
- **Rejected:** Unlimited retries or silently abandoning a failed action.
- **Rationale:** Bounded retries can recover from temporary failures while ensuring unresolved failures appear in notifications. Read-only prechecks reconcile an interrupted attempt before retrying; transient AWS throttling, timeout, and service errors are retried, while authorization and validation failures stop immediately.

### Decision: Use expiring keep exceptions
- **Chosen:** Require `keep=true`, a non-empty `keep-reason`, and finite `keep-until`. List an active exception as kept and suppress expiry warnings/actions until it ends. If expiry has passed when the exception ends, create a new finding and start a full grace period.
- **Rejected:** Permanent or reason-free keep exceptions.
- **Rationale:** Exceptions remain visible, explainable, and temporary without overwriting the original expiry.

### Decision: Terraform creates the SNS topic; subscription is manual
- **Chosen:** Create the SNS topic and AWS-side configuration with Terraform. Subscribe and confirm the email manually in SNS.
- **Rejected:** Creating the whole topic manually or storing the email address in Terraform configuration/state.
- **Rationale:** The topic remains reproducible while the email address stays out of source and Terraform state.

### Decision: Do not include Amazon Bedrock
- **Considered:** Model-generated finding summaries or suggested failure diagnoses.
- **Chosen:** Keep findings, decisions, and notifications deterministic and generated by the Python application and SNS.
- **Rejected:** Adding model-generated summaries or diagnoses.
- **Rationale:** This capability was considered during design but not selected because the project has no need for generated text; deterministic rules, structured logs, and SNS reports meet the requirements.

---

## 5. Scope Reduction & Cost Discipline

### Decision: Drop the expanded monitoring and billing version

- **Chosen:** Tried broad generic expiry reporting, daily service costs, resource-level billing, Compute Optimizer idle evidence, default-resource filters and a weekly reporting layer. Drop those layers and retain EC2/ECS lifecycle checks plus selected chargeable-networking presence warnings.

- **Rationale:** AWS defaults and missing tag visibility generated noisy findings. Name/ID filters were brittle. Service totals could not establish individual resource cost, while billing APIs and extra monitoring could consume credits and added operational dependencies. The resulting scope exceeded the project's purpose and maintenance budget.

- **Current Boundary:** Warn about discovered NAT gateways, allocated Elastic IP addresses, load balancers and confirmed interface VPC endpoints. Ignore presence of free VPCs, subnets, route tables, security groups and gateway endpoints. No Cost Explorer, dollar amounts, broad idle detection, weekly digest, AI summary or invented savings. Allocated Elastic IP discovery is not comprehensive accounting for every public IPv4 address attached to workloads.

- **Trade-off:** Retain one daily run, on-demand tables and the standard Lambda error alarm. Reduce log retention to seven days; remove the custom completion metric and missed-run alarm. A missing scheduled run consequently has no dedicated alarm. This reduces overhead, but the deployed monitor is not guaranteed to cost zero.

- **Validation Boundary:** Disposable-resource tests demonstrated EC2 stop and ECS scale-to-zero. Local tests, Terraform validation and ZIP/source agreement do not revalidate those actions after later changes or establish savings. Keep current actions disabled unless separately approved and revalidated.
