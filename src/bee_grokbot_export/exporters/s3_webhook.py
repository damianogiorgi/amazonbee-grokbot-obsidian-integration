"""S3 upload (SSE-S3) plus a bearer-authenticated webhook. The body is metadata and a presigned URL."""
import hashlib
import json
import logging
import time
from typing import Any, Callable

import requests

from ..models import Category, Item
from .paths import ExportError, ExportResult, s3_object_key, vault_relative_path

log = logging.getLogger(__name__)
SCHEMA_VERSION = 1


class S3WebhookExporter:
    def __init__(self, *, bucket: str, prefix: str, vault_folder: str, webhook_url: str,
                 webhook_secret: str, s3_client: Any, expires: int = 1800,
                 http_post: Callable[..., Any] = requests.post, clock: Callable[[], float] = time.time):
        self.bucket, self.prefix, self.vault_folder = bucket, prefix, vault_folder
        self.webhook_url, self.webhook_secret = webhook_url, webhook_secret
        self.s3, self.expires, self.http_post, self.clock = s3_client, expires, http_post, clock

    def export(self, *, item: Item, category: Category, short_summary: str, markdown: bytes,
               date: str) -> ExportResult:
        key = s3_object_key(self.prefix, item, date)
        target = vault_relative_path(self.vault_folder, item, date)
        try:
            self.s3.put_object(Bucket=self.bucket, Key=key, Body=markdown,
                               ContentType="text/markdown; charset=utf-8", ServerSideEncryption="AES256")
            url = self.s3.generate_presigned_url(
                "get_object", Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=self.expires,
            )
        except ExportError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ExportError(f"S3 upload/presign failed: {type(exc).__name__}") from exc
        now = int(self.clock())
        payload = {
            "schema_version": SCHEMA_VERSION,
            "date": date,
            "item_type": item.item_type.value,
            "item_id": item.item_id,
            "conversation_id": item.item_id if item.item_type.value == "conversation" else None,
            "category": category.value,
            "short_summary": short_summary,
            "target_path": target,
            "presigned_url": url,
            "expires_at": now + self.expires,
            "content_sha256": hashlib.sha256(markdown).hexdigest(),
        }
        body = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        token = self.webhook_secret.strip()
        if token.lower().startswith("bearer "):
            token = token[7:].strip()
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "X-Webhook-Id": f"{item.item_type.value}-{item.item_id}",
        }
        try:
            resp = self.http_post(self.webhook_url, data=body, headers=headers, timeout=30)
        except Exception as exc:  # noqa: BLE001
            raise ExportError(f"webhook POST failed: {type(exc).__name__}") from exc
        if not 200 <= int(getattr(resp, "status_code", 0)) < 300:
            raise ExportError(f"webhook returned HTTP {getattr(resp, 'status_code', '?')}")
        log.info("exported %s as %s -> %s", item.key, category.value, target)
        return ExportResult(s3_key=key, target_path=target, payload=payload)
