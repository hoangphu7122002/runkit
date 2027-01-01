# Alarms go to Telegram through a function of its own: it shares no code with the gateway, so it still speaks when
# a broken package stops both other functions.

data "archive_file" "alarm" {
  type        = "zip"
  source_file = "${path.module}/alarm.py"
  output_path = "${path.module}/.alarm.zip"
}

resource "aws_cloudwatch_log_group" "alarm" {
  name              = "/aws/lambda/rkgw-alarm"
  retention_in_days = 14
}

resource "aws_iam_role" "alarm" {
  name               = "rkgw-alarm"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

data "aws_iam_policy_document" "alarm" {
  statement {
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.alarm.arn}:*"]
  }
  statement {
    actions   = ["ssm:GetParameter"]
    resources = ["arn:aws:ssm:${data.aws_region.here.region}:${data.aws_caller_identity.me.account_id}:parameter${var.config_param}"]
  }
}

resource "aws_iam_role_policy" "alarm" {
  name   = "rkgw-alarm"
  role   = aws_iam_role.alarm.id
  policy = data.aws_iam_policy_document.alarm.json
}

resource "aws_lambda_function" "alarm" {
  function_name    = "rkgw-alarm"
  role             = aws_iam_role.alarm.arn
  runtime          = "python3.12"
  architectures    = ["arm64"]
  handler          = "alarm.handler"
  filename         = data.archive_file.alarm.output_path
  source_code_hash = data.archive_file.alarm.output_base64sha256
  timeout          = 30
  environment {
    variables = { RK_CONFIG_PARAM = var.config_param }
  }
  depends_on = [aws_cloudwatch_log_group.alarm, aws_iam_role_policy.alarm]
}

resource "aws_sns_topic" "alerts" {
  name = "rkgw-alerts"
}

data "aws_iam_policy_document" "alerts" {
  statement {
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alerts.arn]
    principals {
      type        = "Service"
      identifiers = ["cloudwatch.amazonaws.com", "budgets.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.me.account_id]
    }
  }
}

resource "aws_sns_topic_policy" "alerts" {
  arn    = aws_sns_topic.alerts.arn
  policy = data.aws_iam_policy_document.alerts.json
}

resource "aws_sns_topic_subscription" "alarm" {
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "lambda"
  endpoint  = aws_lambda_function.alarm.arn
}

resource "aws_lambda_permission" "alarm" {
  statement_id  = "AllowSNS"
  function_name = aws_lambda_function.alarm.function_name
  action        = "lambda:InvokeFunction"
  principal     = "sns.amazonaws.com"
  source_arn    = aws_sns_topic.alerts.arn
}

resource "aws_cloudwatch_metric_alarm" "tick" {
  alarm_name          = "rkgw-tick-errors"
  alarm_description   = "The scheduler fails: jobs may stand still. Log group /aws/lambda/rkgw-tick, runbook operate.md."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = aws_lambda_function.fn["tick"].function_name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 3 # one bad answer of Modal is no news
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "silent" {
  alarm_name          = "rkgw-tick-silent"
  alarm_description   = "The scheduler has not run for 10 minutes: no job starts or ends."
  namespace           = "AWS/Lambda"
  metric_name         = "Invocations"
  dimensions          = { FunctionName = aws_lambda_function.fn["tick"].function_name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 2
  threshold           = 1
  comparison_operator = "LessThanThreshold"
  treat_missing_data  = "breaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "flood" {
  alarm_name          = "rkgw-api-flood"
  alarm_description   = "Over 20,000 calls of the public address in an hour. To close it: runbook operate.md."
  namespace           = "AWS/Lambda"
  metric_name         = "Invocations"
  dimensions          = { FunctionName = aws_lambda_function.fn["api"].function_name }
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 1
  threshold           = 20000
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

# Counts only what carries the tag, and only once `project` is activated as a cost allocation tag in Billing.
resource "aws_budgets_budget" "month" {
  name         = "rkgw-monthly"
  budget_type  = "COST"
  limit_amount = "3"
  limit_unit   = "USD"
  time_unit    = "MONTHLY"
  cost_filter {
    name   = "TagKeyValue"
    values = ["user:project$rkgw"]
  }
  notification {
    comparison_operator       = "GREATER_THAN"
    threshold                 = 80
    threshold_type            = "PERCENTAGE"
    notification_type         = "ACTUAL"
    subscriber_sns_topic_arns = [aws_sns_topic.alerts.arn]
  }
  depends_on = [aws_sns_topic_policy.alerts]
}
