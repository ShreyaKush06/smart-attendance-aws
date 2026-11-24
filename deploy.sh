
#!/usr/bin/env bash
# Deploy Smart Attendance & Notice Board
set -euo pipefail

STACK=${STACK:-attendance-system}

if [ -z "${TEACHER_EMAIL:-}" ]; then
  read -rp "Teacher login email: " TEACHER_EMAIL
fi

if [ -z "${TEACHER_PASSWORD:-}" ]; then
  read -rsp "Teacher password (min 8 chars, include a number): " TEACHER_PASSWORD
  echo
fi

NOTIFY_EMAIL=${NOTIFY_EMAIL:-}

# Verify AWS credentials
aws sts get-caller-identity >/dev/null

# Build and deploy. CloudFormation changes require confirmation.
sam build

sam deploy \
  --stack-name "$STACK" \
  --resolve-s3 \
  --capabilities CAPABILITY_IAM \
  --no-fail-on-empty-changeset \
  --parameter-overrides "NotifyEmail=$NOTIFY_EMAIL"

# Read stack outputs
out() {
  aws cloudformation describe-stacks \
    --stack-name "$STACK" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue | [0]" \
    --output text
}

API=$(out ApiUrl)
CLIENT=$(out UserPoolClientId)
REGION=$(out Region)
POOL=$(out UserPoolId)
BUCKET=$(out FrontendBucketName)
SITE=$(out WebsiteUrl)

# Create teacher only if the account does not already exist
if aws cognito-idp admin-get-user \
  --user-pool-id "$POOL" \
  --username "$TEACHER_EMAIL" >/dev/null 2>&1; then
  echo "Existing teacher account found. Keeping its password."
else
  echo "Creating teacher account..."

  aws cognito-idp admin-create-user \
    --user-pool-id "$POOL" \
    --username "$TEACHER_EMAIL" \
    --user-attributes Name=email,Value="$TEACHER_EMAIL" Name=email_verified,Value=true \
    --message-action SUPPRESS >/dev/null

  aws cognito-idp admin-set-user-password \
    --user-pool-id "$POOL" \
    --username "$TEACHER_EMAIL" \
    --password "$TEACHER_PASSWORD" \
    --permanent
fi

# Generate frontend configuration
cat > frontend/config.js << CFG
window.APP_CONFIG = { API_URL: "$API", CLIENT_ID: "$CLIENT", REGION: "$REGION" };
CFG

# Upload only the two frontend files; do not delete other S3 objects
aws s3 cp frontend/index.html "s3://$BUCKET/index.html" \
  --content-type "text/html"

aws s3 cp frontend/config.js "s3://$BUCKET/config.js" \
  --content-type "application/javascript"

echo
echo "Deployment complete. Website: $SITE"
echo "Teacher login: $TEACHER_EMAIL"

if [ -n "$NOTIFY_EMAIL" ]; then
  echo "Check $NOTIFY_EMAIL for the AWS SNS confirmation email."
fi
