# ECR (spec 6c, FR-6c-5): immutable tags (a tag can never be re-pointed), scan on push, KMS encryption, and a
# bounded history. Deployments reference digests anyway; immutability makes the sha-<commit> tags trustworthy.
resource "aws_ecr_repository" "this" {
  for_each = toset(var.repositories)

  name                 = each.key
  image_tag_mutability = "IMMUTABLE"

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "KMS"
  }

  tags = var.tags
}

resource "aws_ecr_lifecycle_policy" "this" {
  for_each   = aws_ecr_repository.this
  repository = each.value.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      # Generous, and only release images: the promoted digest and its rollback targets stay (review R6c-11).
      description = "Keep the last 200 release images"
      selection   = { tagStatus = "tagged", tagPrefixList = ["sha-"], countType = "imageCountMoreThan", countNumber = 200 }
      action      = { type = "expire" }
    }]
  })
}
