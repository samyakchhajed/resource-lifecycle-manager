# Development & Deployment Journey — Resource Lifecycle Manager

This document chronicles how Resource Lifecycle Manager is built, configured, deployed, and verified in AWS Mumbai (`ap-south-1`). AWS CLI and Terraform are run from the operator's laptop; GitHub Actions are not used.

---

## Project Evolution & Deployment Phases

```text
┌─────────────────────────────────────────────────────────────┐
│  Phase 1: AWS Access & S3-Native Terraform State            │
│  • Browser-based AWS CLI login with local profile           │
│  • Manual S3 state bucket with versioning & S3-native locks │
└──────────────────────────────┬──────────────────────────────┘
                               │
┌──────────────────────────────▼──────────────────────────────┐
│  Phase 2: Lambda Packaging & Unit Testing                   │
│  • Clean PowerShell build of rlm-lambda.zip                 │
│  • 36 local Python unit tests passing                       │
└──────────────────────────────┬──────────────────────────────┘
                               │
┌──────────────────────────────▼──────────────────────────────┐
│  Phase 3: Terraform Configuration & Enforcement Deployment │
│  • AWS provider ~> 6.23, saved plan review (no auto-approve)│
│  • Enforcement defaults for EC2 and ECS, with runtime gates │
└──────────────────────────────┬──────────────────────────────┘
                               │
┌──────────────────────────────▼──────────────────────────────┐
│  Phase 4: Audit & Enforcement-Mode Verification            │
│  • Inventory, EC2/ECS findings, and ECS tag fallback       │
│  • One-hour grace and both EC2/ECS actions tested          │
└─────────────────────────────────────────────────────────────┘
```

---

## 1. Phase 1: Prepare AWS Access and Terraform State

**Goal:** Establish secure local AWS CLI access and an isolated S3 state backend with S3-native locking before running Terraform.

1. **Browser-Based AWS CLI Login:** Sign in to AWS CLI locally with browser-based login and select the intended profile. Check the identity locally before running Terraform; do not copy the command output into repository files or screenshots.
2. **Manual State Bucket Setup:** Create the S3 state bucket manually before initializing Terraform. Enable versioning, encryption, and all S3 Block Public Access settings. Keep the bucket outside the application Terraform state.
3. **S3-Native State Locking:** Configure the Terraform backend to use the bucket and the project's dedicated state key. The backend uses S3-native lock files, so a separate DynamoDB lock table is not required.
4. **Protected-Resource Configuration:** Add the state bucket to the manager's protected-resource configuration. Keep backend settings and deployment-specific values in ignored local files.
5. **Secret & State Hygiene:** Keep credentials, `backend.hcl`, `terraform.tfvars`, state files, plan files, and unredacted command output out of source control.

**Result:** The state bucket was created manually and used by Terraform's S3 backend. The backend uses S3-native lock files; no DynamoDB lock table was created. See the [state bucket screenshot](./screenshots/terraform-state-bucket.png).

---

## 2. Phase 2: Build and Test the Lambda Package

**Goal:** Produce a clean, reproducible Lambda deployment archive and verify business logic with local unit tests.

From the project root in PowerShell, create a clean package directory before building. This prevents files removed from the source from surviving in an older deployment package.

```powershell
if (Test-Path .\terraform\build\package) { Remove-Item -Recurse -Force .\terraform\build\package }
New-Item -ItemType Directory -Force .\terraform\build\package | Out-Null
py -m pip install --no-compile --target .\terraform\build\package .\python
Compress-Archive -Path .\terraform\build\package\* -DestinationPath .\terraform\build\rlm-lambda.zip -Force
```

Run the unit tests from `python\`:

```powershell
py -m unittest discover -s tests -v
```

**Result:** The latest recorded local unit-test run passed all 36 tests. The Lambda package is built locally at `terraform\build\rlm-lambda.zip` and deployed by Terraform.

---

## 3. Phase 3: Configure and Review Terraform

**Goal:** Configure backend and deployment variables, validate the Terraform configuration, and apply only a reviewed saved plan.

1. **Backend Configuration:** Copy `terraform\backend.hcl.example` to `terraform\backend.hcl` and set the manually created bucket name.
2. **Deployment Variables:** Copy `terraform\terraform.tfvars.example` to `terraform\terraform.tfvars`. Set the same state bucket name and review the schedule, one-hour grace period, action cap, alarm period, and action switches. The defaults are `ENFORCE` with both supported actions enabled.
3. **Provider Compatibility:** Confirm that the AWS provider constraint in `versions.tf` supports the browser-based AWS CLI login. The project constraint is `~> 6.23`.
4. **Initialize, Validate & Plan:** From `terraform\`, initialize, format, validate, and create a saved plan:

```powershell
terraform init -upgrade -backend-config=backend.hcl
terraform fmt -check -recursive
terraform validate
terraform plan
```

5. **Plan Review:** Review the saved plan for the Mumbai region, expected resource changes and names, IAM scope, and the configured mode/action switches. The current defaults are `ENFORCE` with both EC2 and ECS actions enabled.
6. **Controlled Apply:** Apply only the reviewed saved plan:

```powershell
terraform apply rlm.tfplan
```

Do not use `-auto-approve`. Terraform plans and state contain infrastructure details; keep them local and protected. Commit `.terraform.lock.hcl` so provider selections remain reproducible.

**Result:** Terraform formatting, validation, planning, and apply completed successfully. The AWS provider was upgraded to the `~> 6.23` line so it could use the local browser-login credentials.

---

## 4. Stack Applied During Initial Audit Deployment

The initial stack was applied in audit mode in Mumbai (`ap-south-1`). It includes:

| Component | Resource name |
|---|---|
| Lambda function | `rlm-manager` |
| Lambda execution role and policy | `rlm-lambda-execution`, `rlm-lambda-permissions` |
| Resource Explorer view | `rlm-mumbai-view` |
| DynamoDB tables | `rlm-catalog`, `rlm-state` |
| SNS topic | `rlm-notifications` |
| Daily EventBridge rule | `rlm-schedule` |
| Lambda log group | `/aws/lambda/rlm-manager` |
| CloudWatch alarms | `rlm-lambda-errors`, `rlm-missed-run` |

The schedule is `rate(1 day)`. The SNS topic is created by Terraform; subscribe and confirm the email address directly in SNS.

The existing Mumbai Resource Explorer `LOCAL` index was imported into Terraform state rather than recreated. Lambda reserved concurrency was omitted after AWS rejected the requested setting because it would have reduced unreserved account concurrency below 10; the DynamoDB conditional lease remains the run-overlap safeguard.

Deployment evidence: [Lambda overview](./screenshots/lambda-manager-overview.png), [DynamoDB tables](./screenshots/dynamodb-manager-tables.png), [daily EventBridge trigger](./screenshots/eventbridge-daily-trigger.png), and [CloudWatch alarms](./screenshots/cloudwatch-alarms-ok.png).

The updated Terraform configuration has been applied with `ENFORCE`, both EC2/ECS actions enabled, and a one-hour grace period. The ECS tag fallback was also deployed. The recent action-test results are recorded below.

---

## 5. Phase 4: Audit-Mode Verification Results

**Goal:** Preserve the original audit-mode results for discovery, `missing_expiry` reporting, SNS email delivery, and CloudWatch alarm visibility. These are historical; the deployed Lambda now reports `ENFORCE`.

1. **SNS Subscription:** In SNS, subscribe to `rlm-notifications` and confirm the email subscription.
2. **Audit-Mode Check:** For the original runs, the deployed Lambda was in `AUDIT_ONLY` and the stop actions were not enabled.
3. **Manual Invocation:** In the Mumbai region, open **Lambda > Functions > `rlm-manager` > Test**. Create a test event with `{}` as its JSON payload, save it, and select **Test** to invoke the handler manually.
4. **Log Inspection:** Review the invocation result and the `/aws/lambda/rlm-manager` CloudWatch log group. Check the run summary, inventory completeness, checked count, findings, and action count.
5. **Alarm Verification:** Open **CloudWatch > Alarms > All alarms** in Mumbai and confirm `rlm-lambda-errors` and `rlm-missed-run` are present. Check the completed-run metric after invocation.
6. **Missing-Expiry Test:** To test missing-expiry reporting, launch a disposable untagged EC2 instance in Mumbai. Confirm it appears in the Resource Explorer view, invoke the Lambda again with `{}`, and check that tag visibility is known before interpreting a missing expiry tag as `missing_expiry`. If tag data is unavailable, the result should indicate unknown visibility instead.
7. **Cleanup & No-Action Check:** Confirm that the report email arrives and that audit mode attempts no actions. Remove the disposable test resource after verification.
8. **Scheduled-Run Verification:** For scheduled-run verification, check the EventBridge rule's enabled state and target, then confirm a scheduled invocation and completed-run metric in CloudWatch.

### Results from the Manual Runs

- **Initial inventory run:** `complete=true`; 72 resources discovered in one page; all 72 were disabled types; `checked_count=0`; `findings_count=0`; `actions_attempted=0`. This verified discovery, not detailed rule evaluation. See the [initial inventory run](./screenshots/audit-initial-inventory-run.png).
- **Untagged EC2 run:** `complete=true`; 75 resources discovered; one detailed check; one `ec2:instance` `missing_expiry` finding; `actions_attempted=0`. The SNS email arrived, and the disposable test instance was removed afterward. See the [finding](./screenshots/audit-missing-expiry-finding.png), [completed run](./screenshots/audit-missing-expiry-run-complete.png), and [email report](./screenshots/sns-email-missing-expiry-report.png).

Both CloudWatch alarms were visible after deployment; see the [alarm screenshot](./screenshots/cloudwatch-alarms-ok.png). The runs are both retained because they verify different paths: inventory completeness and a detailed missing-expiry report.

### Enforcement-Mode Runs (December 11, 2026)

- **First run (about 4:47 PM Mumbai time):** `mode=ENFORCE`; inventory complete; 81 resources discovered and two detailed checks. The EC2 instance had `missing_expiry`; the ECS service had `tag_visibility_unknown`. No action was attempted.
- **After deploying ECS tag lookup (about 5:03 PM):** Inventory was again complete with 81 resources and two detailed checks. Both the EC2 instance and ECS service reported `missing_expiry`; ECS tag data was now available for evaluation. No action was attempted because the findings had not passed the configured grace period.

### One-Hour Grace and Lifecycle Action Tests

- **Run at about 5:44 PM:** `mode=ENFORCE`; inventory complete; 81 resources discovered and two detailed checks. EC2 reported `missing_expiry` with `grace_elapsed=true`; the action result was `pending` while the instance was transitioning. The console later confirmed that the EC2 instance was stopped.
- **ECS result in that run:** The service reported `expired` with `grace_elapsed=false`, so it was not acted on in that run.
- **Subsequent ECS test:** After the one-hour warning grace elapsed, the operator confirmed that the ECS service successfully scaled to zero. No additional screenshot was taken.

The EC2 instance had the expired `expiry` tag in AWS. Resource Explorer's discovery data did not include that tag, but the live pre-action EC2 check confirmed the expiry and allowed the stop. Evidence: [enforcement run CloudWatch log](./screenshots/enforcement-run-cloudwatch-log.png) and [enforcement action-result email](./screenshots/enforcement-run-email-report.png).

The one-hour timer starts only after SNS accepts the finding notification. A finding first seen in a run cannot be acted on in that same run. In the run summary, `actions_enabled=false` means no action completed or remained pending in that run; it does not by itself establish the catalog action-switch values.

---

## 6. Default Enforcement Test Results

The one-hour grace configuration is deployed. Disposable-resource testing confirmed the EC2 stop and ECS scale-to-zero actions. The operator also observed EventBridge trigger metrics. Both actions occur only after a successfully published warning, the grace period, a later complete run, and the remaining protection and action-limit checks.

The ECS action does not restore desired count automatically; record its original count and restore it manually after testing. The manager must not delete resources.

---

## 7. Deployment Issues and Resolutions

- **Existing Resource Explorer index:** Creating an index in Mumbai returned a conflict because an index already existed. The existing `LOCAL` index was imported into Terraform state and the plan was reviewed before applying.
- **Lambda reserved concurrency:** AWS rejected the requested reservation because it would reduce account unreserved concurrency below the minimum of 10. The reservation was removed. A conditional DynamoDB lease prevents overlapping manager runs without reserving account concurrency.
- **AWS CLI browser login:** The initial provider version did not resolve browser-login credentials. Updating the provider constraint to `~> 6.23` and selecting the correct local profile allowed `terraform plan` to authenticate.
- **Terraform plan output:** An early `terraform plan -out=rlm.tfplan` invocation was malformed and returned “Too many command line arguments.” Use the saved-plan command shown above, then apply that plan with `terraform apply rlm.tfplan`.

---

## Current Result

The project is complete for its current Mumbai-only scope. The deployed Lambda reports `ENFORCE` with a one-hour grace period. Disposable-resource tests confirmed that EC2 stopped and the ECS service scaled to zero; EventBridge trigger metrics were observed. The manager performs no delete actions.
