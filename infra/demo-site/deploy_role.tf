# GitHub Actions trades its short-lived OIDC token for this role, so no AWS key is stored anywhere.

resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

data "aws_iam_policy_document" "deploy_trust" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }

    # StringEquals, never StringLike: a wildcard here could let another branch or repo in.
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = [var.github_subject]
    }
  }
}

resource "aws_iam_role" "deploy" {
  name                 = "gated-crm-agent-demo-deploy"
  assume_role_policy   = data.aws_iam_policy_document.deploy_trust.json
  max_session_duration = 3600
}

data "aws_iam_policy_document" "deploy" {
  statement {
    sid     = "UploadSiteFiles"
    actions = ["s3:PutObject"]
    resources = [
      "${aws_s3_bucket.site.arn}/index.html",
      "${aws_s3_bucket.site.arn}/assets/*",
    ]
  }
}

resource "aws_iam_role_policy" "deploy" {
  name   = "upload-site-files"
  role   = aws_iam_role.deploy.id
  policy = data.aws_iam_policy_document.deploy.json
}
