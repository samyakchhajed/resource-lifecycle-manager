# Architectural Design Decisions - Resource Lifecycle Manager

This document records the confirmed architectural, safety, and engineering decisions for the Resource Lifecycle Manager. Age thresholds remain per-type and are set after audit evidence. See the development journey for current implementation and deployment status.

---

## 1. Scope and Deployment Workflow

### Decision: Mumbai-only initial deployment
- **Chosen:** Deploy and discover resources in Mumbai (`ap-south-1`) only.
- **Rejected:** Multi-region support in the initial version.
- **Rationale:** The operator currently works in one region. Limiting the first release to Mumbai reduces configuration and permission scope; additional regions can be considered later.

### Decision: Local AWS CLI and Terraform workflow
- **Chosen:** Run AWS CLI and Terraform from the operator's laptop. Do not use GitHub Actions. A GitHub repository is optional for version control.
- **Rejected:** A CI/CD pipeline or a GitHub repository as a deployment requirement.
- **Rationale:** This is a single-operator project. Terraform deploys a local Lambda package and does not need GitHub to locate the source.

### Decision: One Python Lambda with multiple modules
- **Chosen:** Use one scheduled Lambda function with a Python package containing an entry point, rule logic, and AWS adapters.
- **Rejected:** Creating one Lambda function for every Python file.
- **Rationale:** A Python module is not a Lambda function. One handler can import the other modules in the same deployment package. Separate functions can be introduced later if security isolation or scaling requires them.

### Decision: Build the Lambda package locally
- **Chosen:** Test the Python package locally, build a Lambda-compatible ZIP, and have Terraform deploy that local artifact.
- **Rejected:** Requiring GitHub or GitHub Actions to package or deploy the code.
- **Rationale:** This keeps the code and deployment workflow under the operator's control and allows unit tests before any AWS resources are deployed.

### Decision: Run on a rolling daily schedule
- **Chosen:** Use the EventBridge `rate(1 day)` rule, which recurs every 24 hours. Do not pin the initial schedule to a particular local wall-clock time. Match the missed-run alarm period to 24 hours.
- **Rejected:** Treating the selected 08:00 value as a fixed daily run time.
- **Rationale:** The selected schedule is a rolling 24-hour cadence. A fixed-time schedule can be considered later if the operator requests it; scheduled EventBridge rule cron expressions use UTC.

---

## 2. Naming, Tags, and Privacy

### Decision: Project resource naming standard
- **Chosen:** Name project resources `rlm-{component}` using lowercase letters, digits, and hyphens.
- **Rejected:** Including a person's name or AWS account ID in resource names.
- **Rationale:** The prefix consistently identifies the project without personal or account information. A globally unique S3 bucket may require a generated suffix as part of its component.

### Decision: Manager resource tags and protection
- **Chosen:** Tag manager-owned resources with `project=resource-lifecycle-manager` and `expiry=never`, and maintain an explicit protected-resource mechanism.
- **Rejected:** Relying on tags alone to prevent the manager or its state bucket from being acted on.
- **Rationale:** The manager and state bucket are intended to remain in place and must never be treated as cleanup targets.

### Decision: One expiry tag supports dates and date-times
- **Chosen:** Use a single `expiry` tag. Accept `YYYY-MM-DD` or an ISO 8601 date-time with the Mumbai offset, such as `2026-12-10T18:00:00+05:30`. A date-only value remains valid through that date in Mumbai; a date-time expires at the supplied instant. Reserve `expiry=never` for protected manager resources.
- **Rejected:** Separate date and time tags, or an unlimited `expiry=never` exemption for other resources.
- **Rationale:** Date-only values are easy to set for ordinary resources; a date-time supports precise short-lived tests. One tag keeps the tagging schema simple, while finite expiries ensure other resources are reviewed.

### Decision: Invalid expiry values are report-only
- **Chosen:** Flag malformed expiry values as invalid and do not act on them. The email may explain the accepted format; the operator corrects the tag.
- **Rejected:** Guessing the intended date or automatically updating the resource tag.
- **Rationale:** The manager cannot reliably infer the intended lifetime. An incorrect guess or automatic edit could cause an unwanted stop.

### Decision: Single-operator workflow and sanitized proof
- **Chosen:** Do not add personal owner tags or multi-user approval steps. Crop or redact account IDs, ARNs, resource IDs, email addresses, and other identifying details from repository screenshots. Keep credentials, raw Terraform state/plans, and unredacted logs out of the repository.
- **Rejected:** Adding personal identity fields or exposing AWS-generated identifiers in proof artifacts.
- **Rationale:** One operator manages the account. AWS-generated identifiers can still appear in the console and state, so screenshot handling is separate from resource naming.

---

## 3. Discovery, Age, and State

### Decision: Resource Explorer is the initial broad discovery source
- **Chosen:** Use Resource Explorer for broad metadata discovery in Mumbai. Keep one DynamoDB catalog entry per canonical Resource Explorer resource type; run detailed expiry/age checks and generate per-resource alerts only for enabled types. Summarize disabled and unconfigured types by type and count.
- **Rejected:** Running detailed checks on every discovered resource, maintaining the type list as hard-coded Python logic, or building service-specific discovery APIs for every Resource Explorer gap in the initial release.
- **Rationale:** Broad metadata discovery makes newly appearing types visible while the catalog avoids irrelevant detailed checks and alert noise. DynamoDB entries can be updated without rebuilding the Lambda when generic tag/rule support is sufficient. Resource Explorer does not cover every possible AWS resource type, so the project will document coverage honestly.

### Decision: Start detailed checks with EC2 instances and ECS services
- **Chosen:** Enable detailed catalog checks and their code-defined reversible handlers for `ec2:instance` and `ecs:service` by default. Keep other discovered types metadata-only unless deliberately configured.
- **Rejected:** Leaving the two supported handlers disabled by default after selecting them as the project's initial lifecycle actions.
- **Rationale:** The manager is intended to perform lifecycle actions, not remain a reporting-only tool. The handlers are limited to EC2 stop and ECS scale-to-zero; runtime checks still require valid tags and configuration, SNS-accepted warning, the one-hour grace period, a later run, complete inventory, protection checks, and the action cap.

### Decision: Catalog entries fail closed and cannot execute code
- **Chosen:** Treat missing or invalid catalog entries as disabled. Catalog values may select only code-defined, tested action handler identifiers; unknown types and disabled types receive no per-resource checks, alerts, or actions.
- **Rejected:** Automatically enabling newly discovered types or allowing catalog data to name/import arbitrary handlers.
- **Rationale:** New types require deliberate opt-in, and configuration data must not expand the executable code or action surface.

### Decision: Use service APIs only for specific resource details
- **Chosen:** Read ECS service tags through `ecs:ListTagsForResource` when Resource Explorer omits them. Call other service APIs only for authoritative age or a specifically supported action handler's pre-action and post-action checks.
- **Rejected:** Adding broad per-service discovery fallbacks for every unsupported type.
- **Rationale:** ECS tag visibility is required to evaluate expiry rules; an unknown tag state must not be mistaken for an absent expiry. The targeted ECS lookup fills that gap without expanding initial discovery into a large set of service integrations.

### Decision: Age is independent of expiry
- **Chosen:** For catalog-enabled types, use a reliable service creation time only when supported; otherwise use first-seen time and label it as an estimate. Apply age-based findings only when a threshold is configured for that type. Disabled and unconfigured types receive metadata summaries only.
- **Rejected:** Treating first-seen as actual creation time or applying one arbitrary age threshold to every resource type.
- **Rationale:** AWS resource types expose different age data, and a single age limit would not make sense for all of them. Set per-type thresholds as evidence is gathered.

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

---

## 4. Safety, Actions, and Failure Handling

### Decision: Default to enforcement for the supported action types
- **Chosen:** Default `manager_mode` to `ENFORCE` and enable the EC2 and ECS catalog actions and IAM permissions. An operator can explicitly set `AUDIT_ONLY` to suppress actions.
- **Rejected:** Making audit-only mode and disabled action switches the default deployment configuration.
- **Rationale:** The project is intended to perform useful lifecycle actions automatically. Enforcement is still gated per resource by valid configuration, protected-resource checks, actionable findings, a complete inventory, successful SNS warning publication, the full one-hour grace period, a later run, and the per-run action limit. The deployed Lambda reports `ENFORCE`; the earlier audit runs remain historical evidence.

### Decision: Run enabled stops automatically after all gates pass
- **Chosen:** The scheduled Lambda automatically executes eligible EC2/ECS stop handlers when the default or explicitly selected mode is `ENFORCE`, the matching action is enabled, and all warning, grace, later-run, complete-inventory, protection, and per-run-limit checks pass.
- **Rejected:** Requiring an operator to trigger each eligible stop manually or making the supported actions opt-in by default.
- **Rationale:** Automatic lifecycle enforcement is the project's purpose. An operator may use `AUDIT_ONLY` when reviewing findings or testing the deployment.

### Decision: Start the one-hour grace period only after SNS accepts the warning
- **Chosen:** Use a one-hour grace period. On first detection, the Lambda publishes the warning to SNS. Only if the SNS `Publish` call succeeds does it store the run timestamp as `notified_at`; that stored timestamp is the grace-period start used by the code. This confirms SNS accepted the message; it does not confirm that an email reached or was read from the recipient's inbox. Never stop in the warning run. A later scheduled run may consider the stop only when at least one hour has elapsed since the stored timestamp and every other action gate passes.
- **Rejected:** Treating SNS `Publish` success as proof of email delivery, backdating grace to the tag's expiry instant, starting grace when SNS rejects the publish request, or stopping in the warning run.
- **Rationale:** The grace clock has a precise, code-observable start time. If publishing fails, the finding is not marked notified and cannot pass the action gate. Before enabling enforcement, the operator must confirm the SNS email subscription and test that reports arrive. With the rolling 24-hour schedule, the next opportunity is the next scheduled invocation, not a timer firing exactly one hour after the warning. High cost does not bypass this gate.

### Decision: No delete actions
- **Chosen:** The manager may read/check resources and perform explicitly enabled reversible stop actions. It must not issue delete actions against target resources.
- **Rejected:** Automatically deleting resources, including stateless resources.
- **Rationale:** Stop actions are intended to be reversible; deletion is outside the approved scope. Manual Terraform cleanup of test stacks is separate from cleanup actions performed by the manager.

### Decision: EC2 and ECS are tested stop-handler candidates
- **Chosen:** Test EC2 instance stop and ECS service scale-to-zero as separate handlers. Keep Auto Scaling groups at desired capacity zero report-only.
- **Rejected:** Scaling an Auto Scaling group to zero under the no-delete policy.
- **Rationale:** Disposable-resource tests confirmed that EC2 stop preserves the instance and ECS scale-to-zero preserves the service for later recovery. Scaling an Auto Scaling group down to zero terminates its member instances, so it is not a stop operation under this policy. See [AWS manual scaling documentation](https://docs.aws.amazon.com/autoscaling/ec2/userguide/ec2-auto-scaling-scaling-manually.html).

### Decision: Bound the number of stops per run
- **Chosen:** Set the initial maximum to five stop actions per run. If eligible actions exceed the cap, perform no stops in that run, report-only, and alert. Revisit the value after audit-mode results.
- **Rejected:** Treating "no deletes" as the only safety limit.
- **Rationale:** A cap of five is the selected initial bound; reviewing audit results can justify changing it before enforcement. A numeric cap limits the impact of a bad rule or unexpectedly large finding set.

### Decision: Limit retries and escalate unresolved failures
- **Chosen:** Allow two retries after an initial retryable action API failure (three attempts total) with bounded backoff, then log and send an alert. Non-retryable failures stop immediately. Persist each attempt before the call and reconcile interrupted operations from live service state. Distinguish invocation/run failures from action API failures.
- **Rejected:** Unlimited retries or silently abandoning a failed action.
- **Rationale:** Bounded retries can recover from temporary failures while ensuring unresolved failures reach the operator. Read-only prechecks reconcile an interrupted attempt before retrying; transient AWS throttling, timeout, and service errors are retried, while authorization and validation failures stop immediately.


### Decision: Use expiring keep exceptions
- **Chosen:** Require `keep=true`, a non-empty `keep-reason`, and finite `keep-until`. List an active exception as kept and suppress expiry warnings/actions until it ends. If expiry has passed when the exception ends, create a new finding and start a full grace period.
- **Rejected:** Permanent or reason-free keep exceptions.
- **Rationale:** Exceptions remain visible, explainable, and temporary without overwriting the original expiry.

---

## 5. Notifications and Observability

### Decision: Structured logs are the operational record
- **Chosen:** Give each run a run ID; write structured decision/error records and a final `run finished` record, including when there are no findings. Write the report to logs before sending notifications.
- **Rejected:** Treating silence or an email as proof that the run succeeded.
- **Rationale:** Logs remain available when email delivery fails, and the final record supports missing-run monitoring and investigation.

### Decision: Isolate check failures and alert on missed/failed runs
- **Chosen:** Isolate failures by resource type, report failed checks as failures rather than empty results, and alert through SNS for function errors and missing completed runs.
- **Rejected:** Letting one failed check hide all other results or appear as “nothing found.”
- **Rationale:** The manager must make its own failures visible and continue safe checks where possible.

### Decision: Do not calculate cost or savings in the manager
- **Chosen:** Keep cost and savings calculations out of the application. Use the AWS Console for cost information.
- **Rejected:** Maintaining per-type hourly rates and presenting application-calculated cost or savings estimates.
- **Rationale:** AWS Console already provides cost information, so duplicating it in the manager adds unnecessary data and maintenance.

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

## 6. Explicitly Rejected Alternatives Summary

| Alternative | Reason rejected | Selected approach |
|---|---|---|
| Multi-region discovery in the initial release | Adds scope without a current need. | Mumbai-only (`ap-south-1`). |
| GitHub Actions or GitHub as a deployment requirement | Not needed for the local single-operator workflow. | Build locally and deploy the ZIP with Terraform. |
| One Lambda function per Python file | Adds deployment and IAM complexity. | One scheduled Lambda importing a compact Python package. |
| Account IDs or personal names in resource names | Not part of the project naming standard. | `rlm-{component}`; redact generated IDs in screenshots. |
| Treating a malformed expiry as an automatically correctable date | The intended date cannot be inferred safely. | Flag/report-only; the operator corrects the tag. |
| Running detailed checks on every discovered resource | Creates unnecessary findings and follow-up work for resource types the operator does not manage. | Broad metadata summaries plus detailed checks only for DynamoDB catalog-enabled types. |
| Hard-coding the resource-type list in Python | Updating the managed types would require code changes and deployment. | Store canonical resource-type entries in DynamoDB; new/invalid entries default to disabled. |
| API-based discovery integrations for every Resource Explorer gap | Too broad for the initial project. | Document coverage gaps; add targeted integrations only as extensions. |
| A universal age threshold for every resource | Resource age semantics and useful limits vary by type. | Configure thresholds per type; otherwise use expiry checks only. |
| Same-run stop, expiry-backdated grace, or high-cost bypass | Could cause action before the operator receives the agreed grace period. | Notify at first detection and consider stopping only on a later run after grace. |
| Delete actions or scaling an Auto Scaling group to zero | Deletes/terminates target instances and conflicts with the no-delete rule. | Reversible, explicitly enabled stop handlers; ASGs remain report-only. |
| Unlimited retries or no per-run stop cap | Can repeat failures or cause an unexpectedly large impact. | Two retries after the initial attempt and a numeric per-run cap. |
| Application-calculated cost/savings estimates | Duplicates cost information available in AWS Console and requires maintaining price data. | Keep cost calculation out of the manager; use AWS Console. |
| Requiring a manual approval for every stop | Would defeat the scheduled lifecycle-enforcement goal. | After testing, the scheduled Lambda automatically performs eligible stops when deterministic safety gates pass. |
