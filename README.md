# Resource Lifecycle Manager

A serverless AWS resource governance and lifecycle platform built in Mumbai (`ap-south-1`). It uses **Resource Explorer discovery**, **DynamoDB-driven catalog and run state**, **SNS email reporting**, and reversible EC2/ECS lifecycle actions without deleting resources. For ECS services, it retrieves service tags through the ECS API when Resource Explorer omits them.

> **Project Status (December 11, 2026):** The planned project scope is complete. The deployed Lambda reports `ENFORCE` with a one-hour grace period. Disposable-resource tests confirmed that EC2 stopped and the ECS service scaled to zero. EventBridge trigger metrics were also observed.

---

## Architecture Overview

```text
TRIGGER:
  Amazon EventBridge (rlm-schedule, rate(1 day))
         │
         ▼
CONTROL-PLANE (DISCOVERY, EVALUATION & STATE):
  AWS Lambda (rlm-manager, Python)
         │
         ├──► AWS Resource Explorer (rlm-mumbai-view) ──► Discovers Mumbai resources
         │
         ├──► Amazon DynamoDB (rlm-catalog & rlm-state) ──► Catalog rules & run lease
         │
         └──► Amazon SNS (rlm-notifications) ──► Email findings & run reports

OBSERVABILITY:
  CloudWatch Logs (/aws/lambda/rlm-manager) & Alarms (rlm-lambda-errors, rlm-missed-run)
```

The scheduled EventBridge rule invokes a single Python Lambda (`rlm-manager`), which reads its resource-type catalog and run state from DynamoDB, discovers resources through Resource Explorer, and publishes reports through SNS. Terraform manages the application infrastructure; the S3 state bucket is created separately and uses S3-native state locking.

---

## Core Capabilities & Engineering Highlights

- **Resource Explorer Discovery:** Discovers supported AWS resources in Mumbai (`ap-south-1`) through the `rlm-mumbai-view` Resource Explorer view.
- **Catalog-Driven Evaluation:** Summarizes all discovered resource types and performs detailed expiry and age checks only for catalog-enabled types in `rlm-catalog`.
- **ECS Tag Fallback:** Reads ECS service tags through `ecs:ListTagsForResource` when Resource Explorer does not return them.
- **Structured Reporting & Observability:** Reports findings and run failures through structured CloudWatch Logs (`/aws/lambda/rlm-manager`) and SNS email notifications (`rlm-notifications`), monitored by `rlm-lambda-errors` and `rlm-missed-run` alarms.
- **Default Enforcement for Supported Types:** Terraform defaults to `ENFORCE` and enables the EC2 stop and ECS scale-to-zero handlers. `AUDIT_ONLY` remains available as an explicit override.
- **Runtime Safety Gates:** Actions require a confirmed actionable finding, a successful SNS warning publish, the one-hour grace period, a later run, a complete inventory, protection checks, and an available per-run action-limit allowance.
- **Reversible Actions Only:** EC2 instances can be stopped and ECS services scaled to zero. No delete actions are implemented.

---

## Verified Results & Current Scope

| Run | Result |
|---|---|
| **Initial manual run** | Discovered 72 resources; no configured types were checked and no findings were produced. |
| **Untagged EC2 test** | Discovered 75 resources, checked one EC2 instance, and reported `missing_expiry`. The email arrived; no action was attempted. |
| **Enforcement-mode checks** | Discovered 81 resources and checked the EC2 instance and ECS service. The first run reported ECS tag visibility as unknown; after the ECS tag-lookup update, both resources reported `missing_expiry`. Both runs attempted zero actions because the grace period had not elapsed. |
| **One-hour enforcement test** | EC2 stopped after the warning grace. In a subsequent test, the ECS service successfully scaled to zero. |

- **Verified:** Inventory discovery, EC2 and ECS expiry checks, ECS tag fallback, the one-hour grace period, both live lifecycle actions, EventBridge trigger metrics, SNS email delivery, and both CloudWatch alarms.
- **Completion:** Both supported action handlers have been tested with disposable resources. The project is complete for its current Mumbai-only scope.

Evidence: [enforcement run CloudWatch log](./screenshots/enforcement-run-cloudwatch-log.png) and [enforcement action-result email](./screenshots/enforcement-run-email-report.png). The ECS action was confirmed by the operator; no additional screenshot was taken.

---

## Project Files

- `python/` — Lambda source and unit tests.
- `terraform/` — AWS infrastructure configuration.
- [DEVELOPMENT_AND_DEPLOYMENT.md](./DEVELOPMENT_AND_DEPLOYMENT.md) — build, deployment, and verification record.
- [DESIGN_DECISIONS.md](./DESIGN_DECISIONS.md) — selected and rejected design choices.
