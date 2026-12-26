# resource-lifecycle-manager

A serverless AWS lifecycle audit platform built with **Python**, **Terraform**, **Resource Explorer**, **DynamoDB**, and **SNS**. One scheduled Lambda in Mumbai checks supported resources in Mumbai and Singapore, tracks lifecycle findings, and sends concise notifications. Enforcement remains disabled.

> **Related Documentation:** [README.md](README.md) | [DEVELOPMENT_AND_DEPLOYMENT.md](DEVELOPMENT_AND_DEPLOYMENT.md) | [DESIGN_DECISIONS.md](DESIGN_DECISIONS.md) 

> **Project Status:** *DEPLOYED IN AUDIT MODE*  
> Terraform apply succeeded. Mumbai actions are disabled; Singapore is report-only. The recorded local suite has 54 passing tests.

---

## 1. Current scope

One daily Lambda in Mumbai checks Mumbai (`ap-south-1`) and Singapore (`ap-southeast-1`). Both currently run in audit mode; Singapore is always report-only. No resources are stopped or deleted in this configuration.

- EC2 instances and ECS services: missing, invalid or expired expiry tags and configured age limits. Running-state checks used for enforcement do not turn discovery into proof that every listed workload is running.
- Chargeable networking: NAT gateways, allocated Elastic IP addresses, load balancers, and confirmed interface VPC endpoints. Presence is a potential-charge warning, not proof of a bill or idle usage.
- VPCs, subnets, route tables, security groups, gateway endpoints and unrelated resource types do not generate presence-only findings.
- Cost Explorer is not called. No dollar amounts, daily cost reports, resource-level billing, Compute Optimizer or weekly digest.
- New findings and failures generate concise SNS notifications. Finding receipts suppress duplicates. Run summaries and findings go to CloudWatch; full resource ARNs are not written to logs.

---

## 2. Regions

`GLOBAL.regions` defaults to `["ap-south-1", "ap-southeast-1"]`; only these region names are currently accepted. Adding another requires discovery setup, application validation, regional read IAM, tests and a Terraform-managed catalog update. Follow [Add a Region](DEVELOPMENT_AND_DEPLOYMENT.md#6-add-a-region) for the ordered steps. Every non-Mumbai region remains report-only.

---

## 3. Architecture and project structure

```text
EventBridge daily schedule [Mumbai]
  -> Lambda rlm-manager [Mumbai]
      -> DynamoDB rlm-catalog + rlm-state [Mumbai]
      -> Resource Explorer [Mumbai and Singapore]
      -> targeted safety and interface-endpoint reads
      -> SNS + CloudWatch [Mumbai]
```

| Source | Responsibility |
| :--- | :--- |
| `app.py` | Run lease, regional orchestration, supported-type selection and action gates. |
| `aws.py` | Resource Explorer and DynamoDB adapters. |
| `rules.py` | Expiry, finite keep exceptions and first-seen age rules. |
| `actions.py` | EC2/ECS eligibility, bounded attempts and transition verification. |
| `notifications.py` | Deterministic, redacted SNS email formatting and message splitting. |
| `terraform/` | Mumbai infrastructure, catalog entries, regional read IAM and optional Mumbai action IAM. |

---

## 4. Safety and operating limits

Warning delivery, grace period, protected resources, complete inventory, live eligibility and the action cap guard optional enforcement. A conditional DynamoDB lease prevents overlapping runs. Non-stoppable Spot instances remain report-only. ECS completion requires task verification, not only desired count zero. No automatic deletion or scheduled restoration is provided.

A valid finite keep exception requires `keep=true`, `keep-reason` and future `keep-until`; it does not suppress the independent configured age check. See [Design Decisions](DESIGN_DECISIONS.md) for the retained rationale and one consolidated decision explaining the removed expansion.

---

## 5. Validation

The project has demonstrated discovery, expiry findings, ECS tag fallback, SNS reporting, warning/grace behavior and disposable EC2 stop/ECS scale-to-zero actions. Terraform deployment succeeded. The current deployment intentionally keeps actions disabled; fresh output from the latest deployed package has not been independently reviewed. No savings or exact resource costs are claimed.