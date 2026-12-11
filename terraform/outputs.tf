output "lambda_function_name" {
  description = "Name of the deployed Lambda function."
  value       = aws_lambda_function.manager.function_name
}

output "catalog_table_name" {
  description = "Name of the catalog DynamoDB table."
  value       = aws_dynamodb_table.catalog.name
}

output "state_table_name" {
  description = "Name of the state DynamoDB table."
  value       = aws_dynamodb_table.state.name
}

output "notification_topic_name" {
  description = "Name of the SNS notification topic. Add and confirm an email subscription manually."
  value       = aws_sns_topic.notifications.name
}
