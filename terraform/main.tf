data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition

  # Global cross-Region inference: 3-part IAM pattern from the Bedrock user guide
  # (regional profile ARN, regional FM ARN, region-less global FM ARN).
  inference_profile_arn = "arn:${local.partition}:bedrock:${var.region}:${local.account_id}:inference-profile/${var.bedrock_inference_profile_id}"
  regional_fm_arn       = "arn:${local.partition}:bedrock:${var.region}::foundation-model/${var.bedrock_model_id}"
  global_fm_arn         = "arn:${local.partition}:bedrock:::foundation-model/${var.bedrock_model_id}"
  project_arn           = var.bedrock_project_id == "" ? null : "arn:${local.partition}:bedrock:${var.region}:${local.account_id}:project/${var.bedrock_project_id}"

  bedrock_actions = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
}

# ---------------------------------------------------------------- S3 bucket
resource "aws_s3_bucket" "export" {
  bucket = var.bucket_name
}

resource "aws_s3_bucket_ownership_controls" "export" {
  bucket = aws_s3_bucket.export.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_public_access_block" "export" {
  bucket                  = aws_s3_bucket.export.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "export" {
  bucket = aws_s3_bucket.export.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_versioning" "export" {
  count  = var.enable_versioning ? 1 : 0
  bucket = aws_s3_bucket.export.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "export" {
  bucket = aws_s3_bucket.export.id

  rule {
    id     = "expire-personal-export"
    status = "Enabled"

    filter {
      prefix = var.export_prefix
    }

    expiration {
      days = var.expiration_days
    }

    noncurrent_version_expiration {
      noncurrent_days = 1
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }

  rule {
    id     = "abort-incomplete-mpu-everywhere"
    status = "Enabled"

    filter {}

    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }

  depends_on = [aws_s3_bucket_versioning.export]
}

data "aws_iam_policy_document" "bucket" {
  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.export.arn, "${aws_s3_bucket.export.arn}/*"]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "export" {
  bucket     = aws_s3_bucket.export.id
  policy     = data.aws_iam_policy_document.bucket.json
  depends_on = [aws_s3_bucket_public_access_block.export]
}

# ---------------------------------------------------------------- IAM (least privilege)
data "aws_iam_policy_document" "pipeline" {
  statement {
    sid       = "ExportPrefixOnly"
    effect    = "Allow"
    actions   = ["s3:PutObject", "s3:GetObject"]
    resources = ["${aws_s3_bucket.export.arn}/${var.export_prefix}*"]
  }

  statement {
    sid       = "GlobalCrisInferenceProfileInSourceRegion"
    effect    = "Allow"
    actions   = local.bedrock_actions
    resources = [local.inference_profile_arn]

    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = [var.region]
    }
  }

  statement {
    sid       = "GlobalCrisRegionalFoundationModel"
    effect    = "Allow"
    actions   = local.bedrock_actions
    resources = [local.regional_fm_arn]

    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = [var.region]
    }

    condition {
      test     = "StringEquals"
      variable = "bedrock:InferenceProfileArn"
      values   = [local.inference_profile_arn]
    }
  }

  statement {
    sid       = "GlobalCrisGlobalFoundationModel"
    effect    = "Allow"
    actions   = local.bedrock_actions
    resources = [local.global_fm_arn]

    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = ["unspecified"]
    }

    condition {
      test     = "StringEquals"
      variable = "bedrock:InferenceProfileArn"
      values   = [local.inference_profile_arn]
    }
  }

  dynamic "statement" {
    for_each = local.project_arn == null ? [] : [local.project_arn]
    content {
      sid       = "BedrockProject"
      effect    = "Allow"
      actions   = local.bedrock_actions
      resources = [statement.value]
    }
  }
}

resource "aws_iam_policy" "pipeline" {
  name        = "bee-grokbot-export-pipeline"
  description = "bee-grokbot-export: S3 export prefix and Bedrock Ergo 1.0 via global cross-Region inference (optional Bedrock project)"
  policy      = data.aws_iam_policy_document.pipeline.json
}

resource "aws_iam_role_policy_attachment" "ec2" {
  count      = var.ec2_role_name == "" ? 0 : 1
  role       = var.ec2_role_name
  policy_arn = aws_iam_policy.pipeline.arn
}
