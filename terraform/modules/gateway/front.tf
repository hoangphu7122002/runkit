# The model endpoints: https://<domain>/v1/... A function of its own, because it streams and may stay open for minutes.
# It can read endpoints and keys, count, and open nothing else.
locals {
  front_param = "/rkgw/front"
  lwa         = "arn:aws:lambda:${data.aws_region.here.region}:753240598075:layer:LambdaAdapterLayerArm64:30" # AWS Lambda Web Adapter 1.1.0
}

resource "aws_cloudwatch_log_group" "front" {
  name              = "/aws/lambda/rkgw-front"
  retention_in_days = 14
}

resource "aws_iam_role" "front" {
  name               = "rkgw-front"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

data "aws_iam_policy_document" "front" {
  statement {
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.front.arn}:*"]
  }
  statement {
    actions   = ["dynamodb:GetItem", "dynamodb:Query"]
    resources = [aws_dynamodb_table.state.arn]
    condition {
      test     = "ForAllValues:StringEquals"
      variable = "dynamodb:LeadingKeys"
      values   = ["endpoints", "keys", "usage", "calls"]
    }
  }
  statement {
    actions   = ["dynamodb:PutItem"]
    resources = [aws_dynamodb_table.state.arn]
    condition {
      test     = "ForAllValues:StringEquals"
      variable = "dynamodb:LeadingKeys"
      values   = ["usage", "calls"]
    }
  }
  statement {
    actions   = ["ssm:GetParameter"]
    resources = ["arn:aws:ssm:${data.aws_region.here.region}:${data.aws_caller_identity.me.account_id}:parameter${local.front_param}"]
  }
}

resource "aws_iam_role_policy" "front" {
  name   = "rkgw-front"
  role   = aws_iam_role.front.id
  policy = data.aws_iam_policy_document.front.json
}

resource "aws_lambda_function" "front" {
  function_name                  = "rkgw-front"
  role                           = aws_iam_role.front.arn
  runtime                        = "python3.12"
  architectures                  = ["arm64"]
  handler                        = "rk/apps/front/run.sh"
  layers                         = [local.lwa]
  filename                       = var.zip
  source_code_hash               = filebase64sha256(var.zip)
  timeout                        = 900
  memory_size                    = 256
  reserved_concurrent_executions = 5
  environment {
    variables = {
      AWS_LAMBDA_EXEC_WRAPPER      = "/opt/bootstrap"
      AWS_LWA_INVOKE_MODE          = "response_stream"
      AWS_LWA_READINESS_CHECK_PATH = "/health"
      PORT                         = "8080"
      RK_TABLE                     = coalesce(var.table, aws_dynamodb_table.state.name)
      RK_FRONT_PARAM               = local.front_param
    }
  }
  depends_on = [aws_cloudwatch_log_group.front, aws_iam_role_policy.front]
}

resource "aws_lambda_function_url" "front" {
  function_name      = aws_lambda_function.front.function_name
  authorization_type = "NONE" # it checks the key of the app itself
  invoke_mode        = "RESPONSE_STREAM"
}

resource "aws_lambda_permission" "front_url" {
  statement_id           = "PublicUrl"
  function_name          = aws_lambda_function.front.function_name
  action                 = "lambda:InvokeFunctionUrl"
  principal              = "*"
  function_url_auth_type = "NONE"
}

resource "aws_lambda_permission" "front_url_invoke" {
  statement_id             = "PublicUrlInvoke"
  function_name            = aws_lambda_function.front.function_name
  action                   = "lambda:InvokeFunction"
  principal                = "*"
  invoked_via_function_url = true
}
