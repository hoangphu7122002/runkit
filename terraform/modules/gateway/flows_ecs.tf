# Option: function steps that are too long or too big for a Lambda. Costs nothing while no task runs.
locals {
  ecs_env = var.enable_ecs ? jsonencode({
    cluster        = "rkgw-workers"
    task           = "rkgw-light"
    subnets        = data.aws_subnets.default[0].ids
    security_group = aws_security_group.workers[0].id
    code_key       = aws_s3_object.code[0].key
  }) : "null"
}

data "aws_vpc" "default" {
  count   = var.enable_ecs ? 1 : 0
  default = true
}

data "aws_subnets" "default" {
  count = var.enable_ecs ? 1 : 0
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default[0].id]
  }
  filter {
    name   = "default-for-az"
    values = ["true"]
  }
}

resource "aws_security_group" "workers" { # no way in; out: image, pip, S3
  count       = var.enable_ecs ? 1 : 0
  name        = "rkgw-workers"
  description = "rk flow workers: outgoing only"
  vpc_id      = data.aws_vpc.default[0].id
  egress {
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_ecs_cluster" "workers" {
  count = var.enable_ecs ? 1 : 0
  name  = "rkgw-workers"
}

resource "aws_ecs_cluster_capacity_providers" "workers" {
  count              = var.enable_ecs ? 1 : 0
  cluster_name       = aws_ecs_cluster.workers[0].name
  capacity_providers = ["FARGATE_SPOT"]
}

resource "aws_s3_object" "code" { # the same zip as the Lambdas
  count       = var.enable_ecs ? 1 : 0
  bucket      = data.aws_s3_bucket.runs.id
  key         = "pool/flows-code/rkgw.zip"
  source      = var.zip
  source_hash = filebase64sha256(var.zip)
}

resource "aws_cloudwatch_log_group" "ecs" {
  count             = var.enable_ecs ? 1 : 0
  name              = "/ecs/rkgw-light"
  retention_in_days = 14
}

resource "aws_iam_role" "ecs_start" { # ECS itself: writes the log
  count = var.enable_ecs ? 1 : 0
  name  = "rkgw-ecs-start"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "ecs-tasks.amazonaws.com" } }]
  })
}

resource "aws_iam_role_policy" "ecs_start" {
  count = var.enable_ecs ? 1 : 0
  name  = "log"
  role  = aws_iam_role.ecs_start[0].id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents"], Resource = "${aws_cloudwatch_log_group.ecs[0].arn}:*" }]
  })
}

resource "aws_ecs_task_definition" "light" {
  count                    = var.enable_ecs ? 1 : 0
  family                   = "rkgw-light"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 1024
  memory                   = 2048
  task_role_arn            = aws_iam_role.light.arn
  execution_role_arn       = aws_iam_role.ecs_start[0].arn
  runtime_platform {
    cpu_architecture        = "ARM64"
    operating_system_family = "LINUX"
  }
  container_definitions = jsonencode([{
    name      = "light"
    image     = "public.ecr.aws/docker/library/python:3.12-slim"
    essential = true
    command   = ["python", "-c", "print('started without a step')"]
    logConfiguration = {
      logDriver = "awslogs"
      options   = { "awslogs-group" = aws_cloudwatch_log_group.ecs[0].name, "awslogs-region" = local.region, "awslogs-stream-prefix" = "light" }
    }
  }])
}
