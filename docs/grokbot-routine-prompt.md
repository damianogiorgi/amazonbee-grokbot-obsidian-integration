# Grok Bot routine prompt

Paste the block below into a webhook-triggered Grok Bot routine. Replace the three placeholders before you save it:

- `<VAULT_FOLDER>` — the same value as `VAULT_FOLDER` (default `Bee`)
- `<BUCKET_HOST>` — the virtual-hosted S3 host, for example `<bucket>.s3.eu-north-1.amazonaws.com`
- `<VAULT_ROOT>` — absolute path of the Obsidian vault on the machine that runs the routine

Grok Bot generates the webhook URL and the bearer key. Put that URL in `WEBHOOK_URL` and the key alone in `WEBHOOK_SECRET`. The webhook endpoint checks `Authorization: Bearer <key>` before this routine runs. This prompt does not repeat the key.

The full JSON contract is [grokbot-webhook-contract.md](grokbot-webhook-contract.md).

~~~text
When this webhook fires:

1. Parse the JSON body and validate it against docs/grokbot-webhook-contract.md (schema_version 1).
   Reject a target_path that does not match
   ^<VAULT_FOLDER>/\d{4}-\d{2}-\d{2}/(conversation|journal)-[A-Za-z0-9_-]+\.md$
   Reject a presigned_url whose host is not <BUCKET_HOST>.
2. Read the X-Webhook-Id header. If that id was already imported, stop and reply with exactly:
   duplicate <X-Webhook-Id>
3. Do not open, print, quote, or summarize the note. Download it and check the hash:

   curl -fsS --max-time 60 --proto '=https' --proto-redir '=https' "<presigned_url>" -o /tmp/<item>.md
   echo "<content_sha256>  /tmp/<item>.md" | sha256sum -c --quiet

4. Write that file to <VAULT_ROOT>/<target_path>.
   Create missing folders.
   If a file is already at that path and the bytes are identical, leave it and continue.
   If a file is already there and the bytes differ, stop and report the error. Do not overwrite it.
5. Remember this X-Webhook-Id so a retry is treated as a duplicate.
6. Reply with one line and nothing else:
   imported <target_path> (<category>)
   or, on failure, one line that starts with "error:" and does not include the note text.
~~~

The routine's only job is to move bytes into the vault. Classification already happened before the webhook was sent. Reading the note back into the model would undo the zero-LLM-read transfer.
