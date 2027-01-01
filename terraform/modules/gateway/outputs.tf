output "api_url" {
  value = trimsuffix(aws_lambda_function_url.api.function_url, "/")
}

output "web_url" {
  value = var.domain == "" ? null : "https://${var.domain}"
}

output "front_url" {
  value = trimsuffix(aws_lambda_function_url.front.function_url, "/")
}
