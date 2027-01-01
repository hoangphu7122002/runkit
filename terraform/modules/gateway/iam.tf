data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "fn" {
  for_each           = local.fn
  name               = "rkgw-${each.key}"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

data "aws_iam_policy_document" "fn" {
  for_each = local.fn

  statement {
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.fn[each.key].arn}:*"]
  }
  statement {
    actions   = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:DeleteItem", "dynamodb:Query"]
    resources = concat([aws_dynamodb_table.state.arn], var.table == "" ? [] : ["arn:aws:dynamodb:${data.aws_region.here.region}:${data.aws_caller_identity.me.account_id}:table/${var.table}"])
  }
  statement { # the key alias/aws/ssm lets every caller of SSM in the account decrypt: no kms statement needed
    actions   = ["ssm:GetParameter"]
    resources = ["arn:aws:ssm:${data.aws_region.here.region}:${data.aws_caller_identity.me.account_id}:parameter${var.config_param}"]
  }

  # The tick deletes the checkpoints of a job when it moves to the archive; nothing else in the bucket.
  dynamic "statement" {
    for_each = each.key == "tick" ? [1] : []
    content {
      actions   = ["s3:DeleteObject"]
      resources = ["${data.aws_s3_bucket.runs.arn}/pool/jobs/*/ckpt/*"]
    }
  }
  dynamic "statement" {
    for_each = each.key == "tick" ? [1] : []
    content {
      actions   = ["s3:ListBucket"]
      resources = [data.aws_s3_bucket.runs.arn]
      condition {
        test     = "StringLike"
        variable = "s3:prefix"
        values   = ["pool/jobs/*"]
      }
    }
  }

  # Only the API reads run files (logs, progress, outputs).
  dynamic "statement" {
    for_each = each.key == "api" ? [1] : []
    content {
      actions   = ["s3:GetObject"]
      resources = ["${data.aws_s3_bucket.runs.arn}/pool/*"]
    }
  }
  # IfExists: reading a key that is not there yet (no heartbeat so far) answers 404 only with ListBucket, and that
  # check carries no prefix; with a plain StringLike it would be 403 and break GET /jobs.
  dynamic "statement" {
    for_each = each.key == "api" ? [1] : []
    content {
      actions   = ["s3:ListBucket"]
      resources = [data.aws_s3_bucket.runs.arn]
      condition {
        test     = "StringLikeIfExists"
        variable = "s3:prefix"
        values   = ["pool/*"]
      }
    }
  }
}

resource "aws_iam_role_policy" "fn" {
  for_each = local.fn
  name     = "rkgw-${each.key}"
  role     = aws_iam_role.fn[each.key].id
  policy   = data.aws_iam_policy_document.fn[each.key].json
}
