data "aws_caller_identity" "me" {}
data "aws_region" "here" {}
data "aws_s3_bucket" "runs" {
  bucket = var.bucket
}

# ---- state -------------------------------------------------------------------------------------------------

resource "aws_dynamodb_table" "state" {
  name                        = "rkgw-state"
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "pk"
  range_key                   = "sk"
  deletion_protection_enabled = true
  attribute {
    name = "pk"
    type = "S"
  }
  attribute {
    name = "sk"
    type = "S"
  }
  point_in_time_recovery {
    enabled = true
  }
}

# ---- functions ---------------------------------------------------------------------------------------------

locals {
  # 110 s: shorter than the 120 s lock of a tick, so a lock never expires under a living owner
  fn = {
    api  = { handler = "rk.apps.api.lambda_handler.handler", memory = 1024, reserved = 5 } # public URL: caps cost and what a flood takes from the other projects
    tick = { handler = "rk.apps.tick.lambda_handler.handler", memory = 256, reserved = -1 }
    flow = { handler = "rk.apps.flow.lambda_handler.handler", memory = 512, reserved = -1 }
  }
}

resource "aws_cloudwatch_log_group" "fn" {
  for_each          = local.fn
  name              = "/aws/lambda/rkgw-${each.key}"
  retention_in_days = 14
}

resource "aws_lambda_function" "fn" {
  for_each                       = local.fn
  function_name                  = "rkgw-${each.key}"
  role                           = aws_iam_role.fn[each.key].arn
  runtime                        = "python3.12"
  architectures                  = ["arm64"]
  handler                        = each.value.handler
  filename                       = var.zip
  source_code_hash               = filebase64sha256(var.zip)
  timeout                        = 110
  memory_size                    = each.value.memory
  reserved_concurrent_executions = each.value.reserved
  environment {
    variables = merge(local.flow_env, {
      RK_BUCKET = var.bucket
      RK_TABLE          = coalesce(var.table, aws_dynamodb_table.state.name)
      RK_CONFIG_PARAM   = var.config_param
      RK_WEB_URL        = var.domain == "" ? "" : "https://${var.domain}"
      RK_OWNER          = "rkgw-state" # the mark on our sandboxes: stays the same when the table is restored under another name
      HOME              = "/tmp"       # the Modal client looks for its files under $HOME
    })
  }
  depends_on = [aws_cloudwatch_log_group.fn, aws_iam_role_policy.fn]
}

# The handler checks the key itself. A URL without AWS auth needs both permissions below (since October 2025);
# the second is limited to calls that come through the URL.
resource "aws_lambda_function_url" "api" {
  function_name      = aws_lambda_function.fn["api"].function_name
  authorization_type = "NONE"
  invoke_mode        = "BUFFERED"
}

resource "aws_lambda_permission" "url" {
  statement_id           = "PublicUrl"
  function_name          = aws_lambda_function.fn["api"].function_name
  action                 = "lambda:InvokeFunctionUrl"
  principal              = "*"
  function_url_auth_type = "NONE"
}

resource "aws_lambda_permission" "url_invoke" {
  statement_id             = "PublicUrlInvoke"
  function_name            = aws_lambda_function.fn["api"].function_name
  action                   = "lambda:InvokeFunction"
  principal                = "*"
  invoked_via_function_url = true
}

# ---- what starts a tick ------------------------------------------------------------------------------------

resource "aws_cloudwatch_event_rule" "minute" {
  name                = "rkgw-tick-every-minute"
  schedule_expression = "rate(1 minute)"
}

resource "aws_cloudwatch_event_target" "minute" {
  rule = aws_cloudwatch_event_rule.minute.name
  arn  = aws_lambda_function.fn["tick"].arn
}

resource "aws_lambda_permission" "minute" {
  statement_id  = "AllowEventBridge"
  function_name = aws_lambda_function.fn["tick"].function_name
  action        = "lambda:InvokeFunction"
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.minute.arn
}

# A failed tick is not repeated: the next minute does it
resource "aws_lambda_function_event_invoke_config" "tick" {
  function_name                = aws_lambda_function.fn["tick"].function_name
  maximum_retry_attempts       = 0
  maximum_event_age_in_seconds = 60
}

resource "aws_lambda_permission" "s3" {
  count          = var.s3_events ? 1 : 0
  statement_id   = "AllowS3"
  function_name  = aws_lambda_function.fn["tick"].function_name
  action         = "lambda:InvokeFunction"
  principal      = "s3.amazonaws.com"
  source_arn     = data.aws_s3_bucket.runs.arn
  source_account = data.aws_caller_identity.me.account_id
}

# The bucket had no notification configuration (checked 2026-12-31). This resource replaces all of it.
resource "aws_s3_bucket_notification" "results" {
  count  = var.s3_events ? 1 : 0
  bucket = data.aws_s3_bucket.runs.id
  lambda_function {
    id                  = "rkgw-result"
    lambda_function_arn = aws_lambda_function.fn["tick"].arn
    events              = ["s3:ObjectCreated:*"]
    filter_prefix       = "pool/jobs/"
    filter_suffix       = "/result.json"
  }
  lambda_function {
    id                  = "rkgw-flow-result"
    lambda_function_arn = aws_lambda_function.fn["tick"].arn
    events              = ["s3:ObjectCreated:*"]
    filter_prefix       = "pool/flows/"
    filter_suffix       = "/result.json"
  }
  depends_on = [aws_lambda_permission.s3]
}
