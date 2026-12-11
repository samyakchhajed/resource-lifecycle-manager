resource "aws_resourceexplorer2_index" "manager" {
  type = "LOCAL"
}

resource "aws_resourceexplorer2_view" "manager" {
  name = "rlm-mumbai-view"

  included_property {
    name = "tags"
  }
}

resource "aws_dynamodb_table" "catalog" {
  name                        = "rlm-catalog"
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "config_key"
  deletion_protection_enabled = true

  attribute {
    name = "config_key"
    type = "S"
  }

  server_side_encryption {
    enabled = true
  }
}

resource "aws_dynamodb_table" "state" {
  name                        = "rlm-state"
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "resource_arn"
  deletion_protection_enabled = true

  attribute {
    name = "resource_arn"
    type = "S"
  }

  server_side_encryption {
    enabled = true
  }
}

resource "aws_sns_topic" "notifications" {
  name = "rlm-notifications"
}

resource "aws_cloudwatch_log_group" "manager" {
  name              = "/aws/lambda/rlm-manager"
  retention_in_days = var.log_retention_days
}

resource "aws_iam_role" "manager" {
  name               = "rlm-lambda-execution"
  assume_role_policy = data.aws_iam_policy_document.lambda_trust.json
}

data "aws_iam_policy_document" "lambda_trust" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_lambda_function" "manager" {
  function_name    = "rlm-manager"
  description      = "Mumbai-only resource lifecycle inventory and audit manager."
  role             = aws_iam_role.manager.arn
  runtime          = "python3.12"
  handler          = "resource_lifecycle_manager.app.lambda_handler"
  filename         = var.lambda_package_path
  source_code_hash = filebase64sha256(var.lambda_package_path)
  timeout          = 900
  memory_size      = 512
  architectures    = ["x86_64"]

  environment {
    variables = {
      RESOURCE_EXPLORER_VIEW_ARN = aws_resourceexplorer2_view.manager.arn
      CATALOG_TABLE_NAME         = aws_dynamodb_table.catalog.name
      STATE_TABLE_NAME           = aws_dynamodb_table.state.name
      NOTIFICATION_TOPIC_ARN     = aws_sns_topic.notifications.arn
    }
  }

  depends_on = [
    aws_cloudwatch_log_group.manager,
    aws_iam_role_policy.manager,
  ]
}

resource "aws_cloudwatch_event_rule" "schedule" {
  name                = "rlm-schedule"
  description         = "Runs the resource lifecycle manager in Mumbai."
  schedule_expression = var.schedule_expression
}

resource "aws_cloudwatch_event_target" "manager" {
  rule      = aws_cloudwatch_event_rule.schedule.name
  target_id = "rlm-manager"
  arn       = aws_lambda_function.manager.arn

  retry_policy {
    maximum_event_age_in_seconds = 3600
    maximum_retry_attempts       = 2
  }
}

resource "aws_lambda_permission" "eventbridge" {
  statement_id  = "AllowEventBridgeInvoke"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.manager.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.schedule.arn
}

resource "aws_dynamodb_table_item" "global_configuration" {
  table_name = aws_dynamodb_table.catalog.name
  hash_key   = aws_dynamodb_table.catalog.hash_key

  item = jsonencode({
    config_key = { S = "GLOBAL" }
    mode       = { S = var.manager_mode }
    grace_period_hours = {
      N = tostring(var.grace_period_hours)
    }
    max_actions_per_run = {
      N = tostring(var.max_actions_per_run)
    }
    protected_resource_arns = {
      L = [for arn in local.protected_resource_arns : { S = arn }]
    }
  })
}

resource "aws_dynamodb_table_item" "ec2_instance_catalog" {
  table_name = aws_dynamodb_table.catalog.name
  hash_key   = aws_dynamodb_table.catalog.hash_key

  item = jsonencode({
    config_key      = { S = "TYPE#ec2:instance" }
    enabled         = { BOOL = true }
    action_handler  = { S = "ec2-stop" }
    actions_enabled = { BOOL = var.enable_ec2_stop_actions }
  })
}

resource "aws_dynamodb_table_item" "ecs_service_catalog" {
  table_name = aws_dynamodb_table.catalog.name
  hash_key   = aws_dynamodb_table.catalog.hash_key

  item = jsonencode({
    config_key      = { S = "TYPE#ecs:service" }
    enabled         = { BOOL = true }
    action_handler  = { S = "ecs-scale-to-zero" }
    actions_enabled = { BOOL = var.enable_ecs_stop_actions }
  })
}

resource "aws_cloudwatch_log_metric_filter" "completed_run" {
  name           = "rlm-completed-run"
  log_group_name = aws_cloudwatch_log_group.manager.name
  pattern        = "{ $.event = \"run finished\" }"

  metric_transformation {
    name      = "CompletedRuns"
    namespace = "ResourceLifecycleManager"
    value     = "1"
  }
}

resource "aws_cloudwatch_metric_alarm" "lambda_errors" {
  alarm_name          = "rlm-lambda-errors"
  alarm_description   = "The resource lifecycle manager Lambda reported an invocation error."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.notifications.arn]

  dimensions = {
    FunctionName = aws_lambda_function.manager.function_name
  }
}

resource "aws_cloudwatch_metric_alarm" "missed_run" {
  alarm_name          = "rlm-missed-run"
  alarm_description   = "No completed resource lifecycle manager run was recorded during the alarm period."
  namespace           = "ResourceLifecycleManager"
  metric_name         = "CompletedRuns"
  statistic           = "Sum"
  period              = var.missed_run_alarm_period_seconds
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "LessThanThreshold"
  treat_missing_data  = "breaching"
  alarm_actions       = [aws_sns_topic.notifications.arn]
}

locals {
  protected_resource_arns = concat(
    [
      aws_resourceexplorer2_index.manager.arn,
      aws_resourceexplorer2_view.manager.arn,
      aws_dynamodb_table.catalog.arn,
      aws_dynamodb_table.state.arn,
      aws_sns_topic.notifications.arn,
      aws_lambda_function.manager.arn,
      aws_iam_role.manager.arn,
      aws_cloudwatch_log_group.manager.arn,
      aws_cloudwatch_event_rule.schedule.arn,
    ],
    var.terraform_state_bucket_name == "" ? [] : [
      "arn:aws:s3:::${var.terraform_state_bucket_name}",
    ]
  )
}
