# Flows: one state machine per file of flows/ (`rk flow build` writes ./flows/*.json). A new flow needs no line here.
locals {
  machines     = { for f in fileset("${path.module}/flows", "*.json") : trimsuffix(f, ".json") => f }
  account      = data.aws_caller_identity.me.account_id
  region       = data.aws_region.here.region
  flow_prefix  = "arn:aws:states:${local.region}:${local.account}:stateMachine:rkgw-flow-"
  flow_runs    = "arn:aws:states:${local.region}:${local.account}:execution:rkgw-flow-"
  light_name   = "rkgw-light"
  light_arn    = "arn:aws:lambda:${local.region}:${local.account}:function:rkgw-light"
  flow_env     = { RK_FLOW_PREFIX = local.flow_prefix, RK_LIGHT = local.light_name, RK_ECS = local.ecs_env }
  flow_actions = ["states:SendTaskSuccess", "states:SendTaskFailure"]
}

data "aws_iam_policy_document" "sfn_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["states.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account]
    }
  }
}

# A state machine can call one function, nothing else
resource "aws_iam_role" "sfn" {
  name               = "rkgw-sfn"
  assume_role_policy = data.aws_iam_policy_document.sfn_assume.json
}

resource "aws_iam_role_policy" "sfn" {
  name = "rkgw-sfn"
  role = aws_iam_role.sfn.id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "lambda:InvokeFunction", Resource = aws_lambda_function.fn["flow"].arn }]
  })
}

resource "aws_sfn_state_machine" "flow" {
  for_each   = local.machines
  name       = "rkgw-flow-${each.key}"
  role_arn   = aws_iam_role.sfn.arn
  type       = "STANDARD"
  publish    = true # every change is a new version; a run stays on the one it started with
  definition = templatefile("${path.module}/flows/${each.value}", { flow_lambda = aws_lambda_function.fn["flow"].arn })
  depends_on = [aws_iam_role_policy.sfn]
}

# What api, tick and flow may do with flows
data "aws_iam_policy_document" "flows" {
  for_each = local.fn
  statement {
    actions   = concat(local.flow_actions, each.key == "api" ? ["states:StartExecution", "states:ListStateMachineVersions"] : [])
    resources = ["${local.flow_prefix}*"]
  }
  statement {
    actions   = ["states:DescribeExecution", "states:StopExecution"]
    resources = ["${local.flow_runs}*"]
  }
  statement {
    actions   = ["s3:GetObject"]
    resources = each.key == "flow" ? ["${data.aws_s3_bucket.runs.arn}/pool/jobs/*", "${data.aws_s3_bucket.runs.arn}/pool/flows/*"] : ["${data.aws_s3_bucket.runs.arn}/pool/flows/*"]
  }
  statement { # a file that is not there yet must answer 404, not 403
    actions   = ["s3:ListBucket"]
    resources = [data.aws_s3_bucket.runs.arn]
    condition {
      test     = "StringLikeIfExists"
      variable = "s3:prefix"
      values   = ["pool/*"]
    }
  }
  dynamic "statement" {
    for_each = each.key == "flow" ? [1] : []
    content {
      actions   = ["lambda:InvokeFunction"]
      resources = [local.light_arn]
    }
  }
  dynamic "statement" {
    for_each = each.key == "flow" && var.enable_ecs ? [1] : []
    content {
      actions   = ["ecs:RunTask"]
      resources = ["arn:aws:ecs:${local.region}:${local.account}:task-definition/rkgw-light:*"]
      condition {
        test     = "ArnEquals"
        variable = "ecs:cluster"
        values   = [aws_ecs_cluster.workers[0].arn]
      }
    }
  }
  dynamic "statement" {
    for_each = each.key == "flow" && var.enable_ecs ? [1] : []
    content {
      actions   = ["iam:PassRole"]
      resources = [aws_iam_role.light.arn, aws_iam_role.ecs_start[0].arn]
    }
  }
}

resource "aws_iam_role_policy" "flows" {
  for_each = local.fn
  name     = "rkgw-${each.key}-flows"
  role     = aws_iam_role.fn[each.key].id
  policy   = data.aws_iam_policy_document.flows[each.key].json
}

# ---- light: small CPU steps. It reads and writes files below pool/, knows no state and no token ------------------

data "aws_iam_policy_document" "light_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = concat(["lambda.amazonaws.com"], var.enable_ecs ? ["ecs-tasks.amazonaws.com"] : [])
    }
  }
}

resource "aws_iam_role" "light" {
  name               = "rkgw-light"
  assume_role_policy = data.aws_iam_policy_document.light_assume.json
}

resource "aws_cloudwatch_log_group" "light" {
  name              = "/aws/lambda/rkgw-light"
  retention_in_days = 14
}

resource "aws_iam_role_policy" "light" {
  name = "rkgw-light"
  role = aws_iam_role.light.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents"], Resource = "${aws_cloudwatch_log_group.light.arn}:*" },
      { Effect = "Allow", Action = ["s3:GetObject"], Resource = ["${data.aws_s3_bucket.runs.arn}/pool/jobs/*", "${data.aws_s3_bucket.runs.arn}/pool/flows/*", "${data.aws_s3_bucket.runs.arn}/pool/flows-code/*"] },
      { Effect = "Allow", Action = ["s3:PutObject", "s3:AbortMultipartUpload"], Resource = "${data.aws_s3_bucket.runs.arn}/pool/flows/*" },
      { Effect = "Allow", Action = ["s3:ListBucket"], Resource = data.aws_s3_bucket.runs.arn, Condition = { StringLikeIfExists = { "s3:prefix" = ["pool/*"] } } },
    ]
  })
}

resource "aws_lambda_function" "light" {
  function_name    = local.light_name
  role             = aws_iam_role.light.arn
  runtime          = "python3.12"
  architectures    = ["arm64"]
  handler          = "rk.apps.light.main.handler"
  filename         = var.zip
  source_code_hash = filebase64sha256(var.zip)
  timeout          = 1800
  memory_size      = 2048
  environment {
    variables = { RK_BUCKET = var.bucket }
  }
  depends_on = [aws_cloudwatch_log_group.light, aws_iam_role_policy.light]
}

resource "aws_lambda_function_event_invoke_config" "light" {
  function_name          = aws_lambda_function.light.function_name
  maximum_retry_attempts = 0 # the flow decides what runs again
}
