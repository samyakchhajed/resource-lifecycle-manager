# Development & Deployment Runbook - resource-lifecycle-manager

This guide covers local development, Lambda packaging, Terraform deployment, regional configuration and operational troubleshooting.

---

## 1. Infrastructure & Configuration

| Setting | Current value or role |
| :--- | :--- |
| Lambda | `rlm-manager`, Python 3.12, x86_64, 512 MB, 900-second timeout; no VPC attachment. |
| Schedule | One daily EventBridge invocation. |
| `rlm-catalog` | `GLOBAL`, `TYPE#ec2:instance` and `TYPE#ecs:service`; key `config_key`. |
| `rlm-state` | Resource state and conditional lease; key `resource_arn`. |
| Mode and action switches | `AUDIT_ONLY`; EC2/ECS actions `false`. |
| Grace and cap | One-hour grace and maximum five actions per run, effective only if enforcement is deliberately enabled. |
| Tables | On-demand billing, deletion protection, AWS-owned encryption. |
| Logs | Seven-day retention . |
| Notifications | SNS topic; subscribe and confirm the recipient email separately. |
| State backend | Manually bootstrapped S3 backend with native locking; preserve backend configuration and state. |

IAM separates two-region discovery/read access from optional Mumbai-only mutation permissions. Audit deployment does not grant stop permissions through the disabled action switches. Resource Explorer indexing and a usable view must be available in each configured region. Do not grant global write access to resolve discovery failures.

---

## 2. Local Development & Tests

From the project root:

```powershell
cd python
py -B -m unittest discover -s tests -v
cd ..
```

The recorded suite contains 54 passing tests covering rules, orchestration, supported-resource selection, notifications, actions and regional isolation.

---

## 3. Build the Lambda Package

Use Python 3.12-compatible dependencies. From the project root, build into an empty staging directory:

```powershell
py -m pip install --no-compile --target terraform/build/package-new ./python
Compress-Archive -Path terraform/build/package-new/* -DestinationPath terraform/build/rlm-lambda.zip -Force
```

If `package-new` already exists, clear that staging directory after checking its path or choose a new empty directory. Reusing old staging contents can retain deleted modules. The ZIP root must contain `resource_lifecycle_manager/` and match the source being deployed.

---

## 4. Authentication & Terraform Deployment

Use the existing AWS CLI profile and backend configuration. Verify the intended identity locally:

```powershell
aws sts get-caller-identity
```

For a fresh working directory, initialize from `terraform/` using the new or existing backend:

```powershell
terraform init
```

For routine updates, from `terraform/`:

```powershell
terraform fmt -check
terraform validate
terraform plan
terraform apply
```

Keep `manager_mode = "AUDIT_ONLY"`, `enable_ec2_stop_actions = false` and `enable_ecs_stop_actions = false`. Review each plan rather than expecting a fixed resource count. Routine code updates should not recreate the tables or backend. Do not remove Terraform state entries to bypass a refresh error.

If using a saved plan, use the matching commands instead:

```powershell
terraform plan -out=rlm.tfplan
terraform apply rlm.tfplan
```

Keep credentials, backend values, state, plans and unredacted output out of source control. The backend bucket is manually managed with versioning, encryption, public access blocking and S3-native locking. Preserve it during application updates. Terraform creates the SNS topic; subscribe and confirm the recipient email manually.

---

## 5. Post-Deployment Checks

| Check | Expected behavior |
| :--- | :--- |
| Regional sweep | Configured regions finish; a failed regional check is reported rather than shown as empty inventory. |
| Audit mode | Zero stop or scale actions. |
| Resource selection | EC2/ECS lifecycle checks and selected networking warnings; unrelated resources and free networking do not create presence-only alerts. |
| Notification | New findings notify; unchanged findings do not repeat solely because another day passed. |
| Logs | Run summaries and findings remain available in CloudWatch even without a finding email. |
| Endpoint classification | Only confirmed interface endpoints receive presence warnings; lookup failures indicate a coverage problem. |

To inspect a run manually, open Lambda in Mumbai, select `rlm-manager`, and invoke it with `{}`. Review the result, CloudWatch logs and any SNS email. An invocation uses the configured mode; it is not a separate dry-run flag.

EC2 stop and ECS scale-to-zero were demonstrated using disposable resources. The active deployment remains audit-only. A test result from an earlier build does not automatically verify later handler changes. If enforcement is separately requested, repeat disposable-resource warning, grace and action checks before enabling it.

---

## 6. Add a Region

Adding a region requires code and IAM changes as well as the DynamoDB entry. Editing the table alone is insufficient because `app.py` accepts only Mumbai and Singapore today. The control plane stays in Mumbai; the new region should be report-only.

1. **Prepare discovery in the new region.** Enable the region in the account if required. Ensure Resource Explorer has an index, a view including tags, and a default view the Lambda can use. The regional factory supplies the explicit view ARN only for Mumbai; other regions rely on their default view. Do not create a second Lambda, scheduler or pair of tables.
2. **Extend application validation.** In `python/src/resource_lifecycle_manager/app.py`, add the region code to the accepted set in `_run_regions` and update its validation error text. Preserve the rule forcing every non-Mumbai region to `AUDIT_ONLY`, and the removal of action runners/inspectors outside Mumbai. Review the sorted iteration if region ordering matters; do not assume Mumbai will sort first for every possible new region.
3. **Extend read IAM only.** In `terraform/iam.tf`, add the region to the `aws:RequestedRegion` values for `SearchResourceExplorerView` and `InspectInterfaceEndpoints`. Keep mutation and Mumbai action-safety statements restricted to `ap-south-1`. No additional-region stop permissions are needed.
4. **Add regional tests.** Extend `python/tests/test_expansion.py` to cover accepted configuration, report-only behavior, discovery failure isolation, interface endpoint reads and continued rejection of unconfigured region codes. Confirm the new region cannot execute actions even when Mumbai enforcement is configured in a test.
5. **Deploy support before activation.** Run tests, rebuild the ZIP and apply the code/read-IAM changes while `GLOBAL.regions` remains unchanged. This prevents the running Lambda from reading a region entry it does not yet support.
6. **Update the catalog through Terraform.** In `terraform/main.tf`, find `aws_dynamodb_table_item.global_configuration` and append `{ S = "NEW_REGION_CODE" }` to the `regions.L` list, replacing the placeholder with the real code. Preserve the existing entries. Review and apply this second change. Avoid an untracked manual table edit that a later Terraform apply could overwrite.
7. **Verify coverage.** Invoke the Lambda with `{}` and check that the new region appears, remains audit-only and reports discovery/endpoint failures explicitly. Fix missing views or read permissions before treating a clean report as meaningful.

---

## 7. Troubleshooting & Engineering Lessons

| Symptom | Meaning or likely cause | Resolution |
| :--- | :--- | :--- |
| Unknown tags | Discovery did not provide a usable tag collection; this differs from confirmed empty tags. | Check tag visibility and the supported ECS tag fallback. Do not interpret it as confirmed missing expiry or permission to stop. |
| Complete inventory but missing resources | Resource Explorer only covers indexed resource types/results. | Check the regional index and default view. Complete pagination is not full AWS coverage. |
| New region rejected | The application allowlist was not extended or the list contains duplicates. | Follow the region procedure, including code, IAM, tests and Terraform catalog changes. |
| Interface endpoint lookup fails | Regional EC2 read permissions, credentials or the target resource may be unavailable. | Inspect the regional failure and `ec2:DescribeVpcEndpoints` permissions; do not label the endpoint free based on a failed lookup. |
| No email | There may be no new findings, or the subscription/publish may have failed. | Check logs, SNS subscription confirmation and publish errors. Silence alone does not prove a successful run. |
| No action occurs | Audit mode, disabled switches, protection, unknown tags, incomplete inventory, grace or the action cap can block it. | Inspect configuration and action notes. Current audit-only behavior is intentional. |
| Action remains pending | EC2/ECS transitions are asynchronous. | Verify live state. ECS desired count zero alone does not establish zero running/pending tasks. |
| DynamoDB `GetItem` during plan | Terraform refreshes managed catalog items even when local state exists. | Check actual table data access; local state does not bypass refresh. |
| KMS invalid-token error despite successful STS | Identity lookup succeeded, but downstream DynamoDB/KMS access failed. Root cause was not established in the observed incident. | Check profile/session and actual table access. A separately approved rebuild restored operation; do not replay destructive recovery for an ordinary update. |
| Resource Explorer index already exists | A regional LOCAL index predates this state. | Reconcile/import the existing index rather than creating another one. |
| Reserved concurrency rejected | The attempted reservation would leave fewer than the account's required unreserved slots. | Keep reserved concurrency omitted; the DynamoDB conditional lease guards overlap. |
| Browser-login credentials not resolved | Provider/profile compatibility can differ from AWS CLI behavior. | Verify the intended profile and the project's AWS provider constraint; provider `~> 6.23` resolved the observed setup issue. |
| Provider does not respond during validation | The local execution environment may prevent provider startup. | Resolve provider/environment startup and retry validation; this is not by itself an AWS failure. |
| Removed code remains deployed | A stale staging folder or ZIP retained old modules. | Build from an empty staging directory and compare ZIP contents with source. |
| Saved-plan file not found | A plain `terraform plan` does not create a saved plan file. | Use `plan -out=rlm.tfplan` with `apply rlm.tfplan`, or use ordinary interactive apply. |

Keep Terraform state and backups secure. [CLEANUP_AND_DESTROY.txt](CLEANUP_AND_DESTROY.txt) is a separate recovery reference, not part of routine deployment.
