# Development & Deployment Journey — Resource Lifecycle Manager

This document records the deployment and verification history of the Resource Lifecycle Manager in Mumbai (`ap-south-1`) using AWS CLI and Terraform commands. The audit-mode application stack has been applied successfully. Scheduled-run verification and end-to-end tests of reversible actions remain outstanding.

---

## 1. Cloud Deployment Phases

The audit-mode stack is deployed, and its initial manual inventory and notification checks are complete. The system remains in audit-only mode while scheduled execution and reversible-action tests are verified.

```text
+------------------------------------------------------------+
| Phase 1: AWS Access and Remote State                        |
| • AWS CLI login                                             |
| • Manually create and secure the S3 state bucket            |
+-----------------------------+------------------------------+
                              |
+-----------------------------v------------------------------+
| Phase 2: Local Terraform Configuration                      |
| • Configure backend.hcl and terraform.tfvars                |
| • Keep deployment in AUDIT_ONLY                             |
+-----------------------------+------------------------------+
                              |
+-----------------------------v------------------------------+
| Phase 3: Initialize, Validate, and Plan                     |
| • Initialize the S3 backend                                  |
| • Run formatting and validation                             |
| • Review the Terraform plan                                 |
+-----------------------------+------------------------------+
                              |
+-----------------------------v------------------------------+
| Phase 4: Apply the Audit-Mode Stack (complete)              |
| • Apply the reviewed plan with actions disabled             |
+-----------------------------+------------------------------+
                              |
+-----------------------------v------------------------------+
| Phase 5: Verify the Audit Deployment (initial checks done)   |
| • Check inventory, notifications, logs, metrics, and alarms |
+-----------------------------+------------------------------+
                              |
+-----------------------------v------------------------------+
| Phase 6: Reversible-Action Tests and Enforcement            |
| • Test EC2 and ECS actions separately                       |
| • Enable only the action type that passed testing           |
+------------------------------------------------------------+
```

---

## 2. Phase 1: AWS Access and Terraform State Bucket

**Goal:** Prepare persistent remote state before creating the application stack.

1. **AWS CLI authentication:** Browser-based login is configured for CLI. Account identifiers are intentionally omitted from this document.
2. **Manual state bucket:** Created outside Terraform so the bucket is not managed by the state it stores.
   - Name: `rlm-tfstate-bucket`
   - Default encryption: SSE-S3 is enabled.
   - SSE-C encryption is blocked.
   - S3 Bucket Key is disabled; this is expected with SSE-S3.
   - Versioning is enabled
   - All four S3 Block Public Access settings are enabled
3. **Bucket tags:** 

   | Key | Value |
   |---|---|
   | `project` | `resource-lifecycle-manager` |
   | `expiry` | `never` |

---

## 3. Phase 2: Local Terraform Configuration

**Goal:** Configure Terraform to use the manually created backend bucket and retain the audit-only deployment defaults.

1. The ignored local file `terraform/backend.hcl` selects `rlm-tfstate-bucket`.
2. The ignored local file `terraform/terraform.tfvars` sets the same bucket name for the manager's protection configuration.
3. The initial deployment configuration was:

   | Setting | Initial value |
   |---|---|
   | Region | `ap-south-1` |
   | Schedule | `rate(1 day)` |
   | Manager mode | `AUDIT_ONLY` |
   | Grace period | 12 hours |
   | Maximum stop actions per run | 5 |
   | EC2 stop actions | Disabled |
   | ECS stop actions | Disabled |
4. The Terraform S3 backend uses encryption and S3-native lock files. The state bucket itself and a separate DynamoDB lock table are not created by Terraform.
5. Keep local Terraform files, credentials, state, plans, and unredacted AWS command output out of source control and screenshots.

---

## 4. Phase 3: Terraform Initialization and Review

**Outcome:** Initialization, formatting, validation, and planning completed locally before the audit-mode stack was applied.

The initial `terraform plan -out=rlm.tfplan` invocation returned “Too many command line arguments”; a plain `terraform plan` was used instead. The first plain plan could not resolve the AWS CLI browser-login credentials because the provider version was too old. Updating the AWS provider constraint in `terraform/versions.tf` to `~> 6.23` and selecting the correct local profile resolved credential recognition. Keep credentials out of Terraform source, variables, and screenshots.

```powershell
terraform init -upgrade -backend-config="backend.hcl"
terraform fmt -check -recursive
terraform validate
terraform plan
```

The reviewed plan was applied manually. The initial apply errors and their resolutions are recorded in the current status at the end of this document. Review the current plan before any future apply; do not use `-auto-approve`.

---

## 5. Phase 4: Audit-Mode AWS Resources

**Goal:** Record the resources provisioned for the audit-mode stack while target-resource stop actions remain disabled.

The applied audit-mode stack includes the following named resources:

| Component | AWS resource name |
|---|---|
| Lambda function | `rlm-manager` |
| Lambda execution role | `rlm-lambda-execution` |
| Lambda IAM policy | `rlm-lambda-permissions` |
| Resource Explorer view | `rlm-mumbai-view` |
| DynamoDB catalog table | `rlm-catalog` |
| DynamoDB state table | `rlm-state` |
| SNS topic | `rlm-notifications` |
| EventBridge scheduled rule | `rlm-schedule` |
| Lambda log group | `/aws/lambda/rlm-manager` |

All project resource names follow `rlm-{component}` and contain no personal name or account ID. AWS-generated identifiers and ARNs may still be visible in the console, state, or output; redact them from evidence.

---

## 6. Phase 5: Audit Deployment Verification

**Status:** Initial manual inventory and notification checks are complete. The steps below are retained for repeat verification and to complete the remaining scheduled-run checks.

After applying the reviewed audit-mode plan:

1. Subscribe to `rlm-notifications` and manually confirm the email subscription.
2. Before testing, confirm the deployed configuration is `AUDIT_ONLY` and both stop-action switches are disabled.
3. In the AWS Console, select Mumbai (`ap-south-1`), open **Lambda > Functions > `rlm-manager` > Test**, create and save a test event with `{}` as its payload, then select **Test** to invoke the function manually. The handler ignores the event payload, so an EventBridge-specific event is not required.
4. Review the invocation result and the `/aws/lambda/rlm-manager` CloudWatch log group. Confirm the run completes and the notification arrives when the run has a report to send. A manual run also writes run state to DynamoDB and may publish SNS notifications.
5. In the Mumbai region, open **CloudWatch > Alarms > All alarms** and verify `rlm-lambda-errors` and `rlm-missed-run`. The completed-run metric may take a short time to appear after a run.
6. To test missing-expiry detection, launch a disposable EC2 instance in Mumbai with no tags. Confirm it appears in the `rlm-mumbai-view` Resource Explorer results, then invoke the Lambda manually again with `{}`. Expect the EC2 instance to be checked and a `missing_expiry` finding if Resource Explorer reports its tags as an empty set; if tag details are absent, the safer expected finding is `tag_visibility_unknown`. In either case, verify `AUDIT_ONLY` and the disabled EC2 action switch result in zero action attempts. Clean up the test instance manually to avoid ongoing charges.
7. Verify the daily scheduled invocation completes in Mumbai; check Resource Explorer inventory completeness, DynamoDB catalog/state access, logs, completed-run monitoring, and notifications.
8. If an invocation reports that another run holds the lock, allow that run to finish and try again. Resolve permission, inventory, or notification issues while keeping both stop-action variables disabled.

The first manual audit invocation completed with `complete=true`, 72 resources discovered in one page, `protection_config_valid=true`, and `actions_attempted=0`. All 72 discovered resources were disabled types; no EC2 instances or ECS services appeared in the inventory, so no configured resource types were checked (`checked_count=0`) and no findings were produced. This verifies a successful inventory pass, but not detailed checks for EC2 instances or ECS services. If either resource type is expected in Mumbai, investigate its Resource Explorer visibility before treating the audit as complete.

The follow-up manual run after launching an untagged EC2 test instance discovered 75 resources, completed one detailed check, and reported one `ec2:instance` `missing_expiry` finding. The inventory was complete, the report email arrived, and the run summary showed zero action attempts in `AUDIT_ONLY`. This verifies the missing-expiry notification path without stopping the instance. The disposable test instance was removed afterward.

The schedule is a rolling daily rate. The 12-hour grace period starts only after SNS accepts the warning; SNS acceptance does not prove delivery to an inbox. A resource cannot be stopped in the warning run. With a daily schedule, the earliest normal action check is the next scheduled invocation.

---

## 7. Phase 6: Reversible-Action Tests and Enforcement

**Goal:** Validate each reversible action and its safety gates before enabling it in the scheduled deployment.

1. Use disposable EC2 and ECS test resources; validate each action handler separately.
2. Verify notification and grace behavior, live prechecks, recovery details, retries, incomplete-inventory blocking, action-cap behavior, and failure handling.
3. Keep enforcement disabled until the audit and relevant disposable-resource tests pass.
4. Deliberately set `manager_mode` to `ENFORCE` and enable only the action switch for a resource type whose test has passed.
5. Review the Terraform plan before applying this configuration change.

Eligible EC2 stops and ECS scale-to-zero actions then run automatically on scheduled invocations when all deterministic safety checks pass. The manager must not delete target resources.

---

## 8. Current Deployment Status

| Milestone | Status |
|---|---|
| AWS CLI login | Complete |
| State bucket creation | Complete; `rlm-tfstate-bucket` |
| SSE-S3 default encryption | Reported enabled |
| State-bucket tags | Apply or confirm |
| Bucket region, versioning, and public-access-block verification | Pending |
| Local backend and variables | Prepared and ignored by Git |
| Terraform init, formatting, and validation | Successful |
| AWS provider credential support | Resolved; plain `terraform plan` succeeds |
| Application stack apply | Successful |
| Resource Explorer regional index | Existing Mumbai `LOCAL` index imported; apply succeeded |
| Lambda reserved concurrency | Omitted; Lambda deployed successfully |
| Manual audit invocation | Complete; tagless EC2 produced `missing_expiry`, with 0 actions |
| SNS subscription and notification delivery | Confirmed; missing-expiry report received |
| Scheduled invocation | Pending |
| CloudWatch alarms | Both `rlm-lambda-errors` and `rlm-missed-run` visible |
| Audit-mode untagged EC2 test | Complete; `missing_expiry` reported with 0 actions |
| Reversible-action tests and enforcement | Pending |

The initial apply errors were resolved by importing the existing Mumbai `LOCAL` Resource Explorer index into this Terraform state and removing the Lambda reserved-concurrency setting. The subsequent apply succeeded. The Lambda's conditional DynamoDB run lock serializes manager runs without reserving account concurrency.
