# Option: a queue in front of the job queue, for another program that sends thousands of jobs at once. Off: the empty queue
# alone takes about two thirds of the free SQS requests of the whole account (docs/adr/0010).
resource "aws_sqs_queue" "intake_dead" {
  count                     = var.enable_sqs ? 1 : 0
  name                      = "rkgw-intake-dead"
  message_retention_seconds = 1209600
}

resource "aws_sqs_queue" "intake" {
  count                      = var.enable_sqs ? 1 : 0
  name                       = "rkgw-intake"
  visibility_timeout_seconds = 660
  receive_wait_time_seconds  = 20
  redrive_policy             = jsonencode({ deadLetterTargetArn = aws_sqs_queue.intake_dead[0].arn, maxReceiveCount = 5 })
}

resource "aws_iam_role_policy" "intake" {
  count = var.enable_sqs ? 1 : 0
  name  = "rkgw-intake"
  role  = aws_iam_role.fn["flow"].id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"], Resource = aws_sqs_queue.intake[0].arn }]
  })
}

resource "aws_lambda_function" "intake" {
  count            = var.enable_sqs ? 1 : 0
  function_name    = "rkgw-intake"
  role             = aws_iam_role.fn["flow"].arn
  runtime          = "python3.12"
  architectures    = ["arm64"]
  handler          = "rk.apps.intake.lambda_handler.handler"
  filename         = var.zip
  source_code_hash = filebase64sha256(var.zip)
  timeout          = 110
  memory_size      = 256
  logging_config { # the role may write to this group
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.fn["flow"].name
  }
  environment {
    variables = aws_lambda_function.fn["flow"].environment[0].variables
  }
  depends_on = [aws_iam_role_policy.intake]
}

resource "aws_lambda_event_source_mapping" "intake" {
  count                              = var.enable_sqs ? 1 : 0
  event_source_arn                   = aws_sqs_queue.intake[0].arn
  function_name                      = aws_lambda_function.intake[0].arn
  batch_size                         = 50
  maximum_batching_window_in_seconds = 5
  function_response_types            = ["ReportBatchItemFailures"]
  scaling_config {
    maximum_concurrency = 2
  }
}
