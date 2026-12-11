# Resource Lifecycle Manager

A serverless resource lifecycle inventory and audit manager deployed in AWS Mumbai (`ap-south-1`). The system uses a Python Lambda for orchestration, Resource Explorer for broad metadata discovery, a DynamoDB catalog to select resource types for detailed checks, and SNS for notifications. Resource actions are limited to explicitly enabled, reversible EC2/ECS stop handlers; deletion is not supported.

> **Project Status (December 11, 2026):** The audit-mode stack has been applied. Two manual runs are documented in [DEVELOPMENT_AND_DEPLOYMENT.md](./DEVELOPMENT_AND_DEPLOYMENT.md): the initial run inventoried 72 resources without detailed checks; the follow-up discovered 75 resources, checked an untagged EC2 instance, and reported `missing_expiry`. Both runs made zero action attempts. SNS delivery and both CloudWatch alarms were verified. Scheduled-run verification and end-to-end action-handler tests remain outstanding, and enforcement remains disabled.

## Safety and Deployment Scope

- Deployment region: Mumbai (`ap-south-1`).
- Initial mode: `AUDIT_ONLY`.
- The catalog seeds EC2 instances and ECS services for detailed checks, with their action switches disabled.
- EC2/ECS stop permissions are granted only when their per-type action variables are enabled after testing and the global mode is `ENFORCE`.
- The project state bucket is created manually and added to the protected-resource list.
- Project resources use `project=resource-lifecycle-manager` and `expiry=never`.
- Do not commit credentials, Terraform state/plans, local variable files, or unredacted AWS identifiers.

## Scheduled Execution

The Terraform default is EventBridge `rate(1 day)`, which runs every 24 hours rather than at a selected local time. The missed-run alarm defaults to a matching 24-hour period. To use a fixed local execution time, set `schedule_expression` to a cron expression and convert the desired Mumbai time to UTC; scheduled EventBridge rules use UTC.

## Repository Structure

- `python/` — Lambda package source and local unit tests.
- `terraform/` — AWS infrastructure configuration.
- `DEVELOPMENT_AND_DEPLOYMENT.md` — deployment history, verification, and current status.
- `DESIGN_DECISIONS.md` — confirmed architecture and safety decisions.

## Build the Lambda Deployment Package

From the project root in PowerShell:

```powershell
if (Test-Path .\terraform\build\package) { Remove-Item -Recurse -Force .\terraform\build\package }
New-Item -ItemType Directory -Force .\terraform\build\package | Out-Null
py -m pip install --no-compile --target .\terraform\build\package .\python
Compress-Archive -Path .\terraform\build\package\* -DestinationPath .\terraform\build\rlm-lambda.zip -Force
```

The package directory is cleaned before each build so removed modules cannot remain in the ZIP. The ZIP is a local deployment artifact and is ignored by Git.

## Configure and Validate Terraform

First create the S3 state bucket manually, with public access blocked, encryption, and versioning enabled. Then, from `terraform\`:

1. Copy `backend.hcl.example` to `backend.hcl` and set the real bucket name.
2. Copy `terraform.tfvars.example` to `terraform.tfvars`. Set `terraform_state_bucket_name` to the same bucket and review the schedule, grace period, action cap, and alarm period.
3. Run:

```powershell
terraform fmt -recursive
terraform init -backend-config=backend.hcl
terraform validate
terraform plan -out=rlm.tfplan
```

Review the plan before applying. `backend.hcl` supplies the manually created bucket because Terraform backend settings cannot use ordinary Terraform variables. `terraform.tfvars` supplies this deployment's inputs. Their `.example` files are safe templates; the real local files are ignored by Git.

The committed `.terraform.lock.hcl` pins the AWS provider version and checksums so future initializations use a consistent provider build. The `.terraform\` directory is generated locally by `terraform init`; it contains the downloaded provider executable and its license, is ignored by Git, and is not project source.

Terraform uses S3-native lock files. It does not create a DynamoDB lock table or the backend bucket. The SNS topic is created by Terraform, but the email subscription and confirmation are manual.

## Outstanding Verification and Operational Steps

1. Keep the manager in `AUDIT_ONLY` while confirming a scheduled run, its completed-run metric, logs, and alarms. The SNS subscription and manual notification path are already confirmed.
2. Verify the seeded EC2/ECS detailed checks and add only other reviewed types to `rlm-catalog`.
3. Test supported types and stop handlers using disposable resources before enabling enforcement.
4. After the corresponding disposable-resource action test passes, set `manager_mode="ENFORCE"` and enable the tested type with `enable_ec2_stop_actions=true` or `enable_ecs_stop_actions=true`. This enables the matching catalog action and IAM permissions; eligible stops then run automatically on scheduled invocations.

If the EventBridge schedule changes, adjust `missed_run_alarm_period_seconds` to match. Keep screenshots and repository evidence free of account IDs, ARNs, resource IDs, and personal identifiers.