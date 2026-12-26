data "aws_iam_policy_document" "manager" {
  statement {
    sid       = "InspectInterfaceEndpoints"
    actions   = ["ec2:DescribeVpcEndpoints"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = ["ap-south-1", "ap-southeast-1"]
    }
  }

  statement {
    sid       = "SearchResourceExplorerView"
    actions   = ["resource-explorer-2:Search"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = ["ap-south-1", "ap-southeast-1"]
    }
  }

  statement {
    sid       = "ReadEcsScalingConfiguration"
    actions   = ["application-autoscaling:DescribeScalableTargets"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = ["ap-south-1"]
    }
  }

  statement {
    sid       = "ReadCatalog"
    actions   = ["dynamodb:Scan"]
    resources = [aws_dynamodb_table.catalog.arn]
  }

  statement {
    sid       = "ManageRunState"
    actions   = ["dynamodb:GetItem", "dynamodb:UpdateItem"]
    resources = [aws_dynamodb_table.state.arn]
  }

  statement {
    sid       = "PublishNotifications"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.notifications.arn]
  }

  statement {
    sid       = "WriteLambdaLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.manager.arn}:*"]
  }

  dynamic "statement" {
    for_each = var.enable_ec2_stop_actions ? [true] : []

    content {
      sid       = "DescribeEc2InstancesInMumbai"
      actions   = ["ec2:DescribeInstances", "ec2:DescribeSpotInstanceRequests"]
      resources = ["*"]

      condition {
        test     = "StringEquals"
        variable = "aws:RequestedRegion"
        values   = ["ap-south-1"]
      }
    }
  }

  dynamic "statement" {
    for_each = var.enable_ec2_stop_actions ? [true] : []

    content {
      sid       = "StopEc2InstancesInMumbai"
      actions   = ["ec2:StopInstances"]
      resources = ["arn:aws:ec2:ap-south-1:*:instance/*"]
    }
  }

  dynamic "statement" {
    for_each = var.enable_ecs_stop_actions ? [true] : []

    content {
      sid       = "DescribeEcsServicesInMumbai"
      actions   = ["ecs:DescribeServices"]
      resources = ["*"]

      condition {
        test     = "StringEquals"
        variable = "aws:RequestedRegion"
        values   = ["ap-south-1"]
      }
    }
  }

  statement {
    sid       = "ReadEcsServiceTagsInMumbai"
    actions   = ["ecs:ListTagsForResource"]
    resources = ["arn:aws:ecs:ap-south-1:*:service/*/*"]
  }

  dynamic "statement" {
    for_each = var.enable_ecs_stop_actions ? [true] : []

    content {
      sid       = "ScaleEcsServicesInMumbai"
      actions   = ["ecs:UpdateService"]
      resources = ["arn:aws:ecs:ap-south-1:*:service/*/*"]
    }
  }

}

resource "aws_iam_role_policy" "manager" {
  name   = "rlm-lambda-permissions"
  role   = aws_iam_role.manager.id
  policy = data.aws_iam_policy_document.manager.json
}
