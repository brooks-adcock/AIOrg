#!/bin/sh
set -e

endpoint="${S3_ENDPOINT_URL:-http://minio:9000}"
bucket="${S3_BUCKET:-aiorg-blobs}"
region="${S3_REGION:-us-east-1}"

export AWS_ACCESS_KEY_ID="${MINIO_ROOT_USER:-minioadmin}"
export AWS_SECRET_ACCESS_KEY="${MINIO_ROOT_PASSWORD:-minioadmin}"
export AWS_DEFAULT_REGION="${region}"

echo "Waiting for S3 endpoint at ${endpoint}..."
i=0
until aws --endpoint-url "${endpoint}" s3 ls >/dev/null 2>&1; do
  i=$((i + 1))
  if [ "${i}" -ge 60 ]; then
    echo "S3 endpoint did not become ready in time" >&2
    exit 1
  fi
  sleep 1
done

if aws --endpoint-url "${endpoint}" s3 ls "s3://${bucket}" >/dev/null 2>&1; then
  echo "Bucket already exists: ${bucket}"
else
  aws --endpoint-url "${endpoint}" s3 mb "s3://${bucket}"
  echo "Created bucket: ${bucket}"
fi
