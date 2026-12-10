"""One-shot storage seeding with the *admin* identity: create the bucket and upload the synthetic assets.

The application identity is read-only and cannot do this (ADR-0008). Run: python -m promoops.ops.storage_seed
"""

import base64
import os
import sys
import time

import boto3
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError

from promoops.catalog import asset_registry


def seed(endpoint: str, access_key: str, secret_key: str, *, retries: int = 30) -> int:
    s3 = boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="us-east-1",
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )
    for attempt in range(retries):  # the store may still be starting
        try:
            existing = {b["Name"] for b in s3.list_buckets().get("Buckets", [])}
            if asset_registry.BUCKET not in existing:
                s3.create_bucket(Bucket=asset_registry.BUCKET)
            break
        except (BotoCoreError, ClientError):
            if attempt == retries - 1:
                raise
            time.sleep(1)
    for definition in asset_registry.ASSETS:
        content = asset_registry.read(definition)
        s3.put_object(
            Bucket=asset_registry.BUCKET,
            Key=definition.object_key,
            Body=content,
            ContentType=definition.content_type,
            # The store verifies the body against this digest; the resulting ETag is the registered MD5.
            ContentMD5=base64.b64encode(bytes.fromhex(asset_registry.md5_hex(content))).decode(),
        )
    return len(asset_registry.ASSETS)


def main() -> None:
    def required(name: str) -> str:
        value = os.environ.get(name)
        if not value:
            sys.exit(f"{name} is required")
        return value

    count = seed(
        required("PROMOOPS_STORAGE_INTERNAL_ENDPOINT"),
        required("STORAGE_ADMIN_ACCESS_KEY"),
        required("STORAGE_ADMIN_SECRET_KEY"),
    )
    print(f"Object storage seeded: {count} assets in {asset_registry.BUCKET}.")


if __name__ == "__main__":
    main()
