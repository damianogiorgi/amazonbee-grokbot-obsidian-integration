# amazonbee-grokbot-obsidian-integration

A daily, privacy-first pipeline that reads your [Amazon Bee](https://github.com/bee-computer/bee-cli) conversations and voice memos, asks [Amazon Ergo](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-ergo-1-0.html) on Amazon Bedrock to separate personal life from work, and copies only the approved notes into an Obsidian vault.

The default path uploads each approved note to a private S3 bucket (SSE-S3) and wakes a [Grok Bot](https://cursor.com) webhook routine with a 30-minute presigned URL. The routine downloads the file with `curl`, checks `sha256sum`, and writes it into the vault. The note body is not placed in the model context on that hop. If you do not want S3 or Grok Bot, `SINK=local` writes the same approved notes straight into a folder.

Classification still calls Amazon Bedrock. The local sink removes the object store and the webhook, not the classifier. The model decides a category. Python then enforces the rules below, including when the model is wrong or the transcript tries to instruct it.

The story behind this project, why I built it and how I use it, is in the article [Amazon Bee to Obsidian: Keeping Work Out of My Vault](https://damianogiorgi.it/articles/2026/12/amazon-bee-obsidian/) on my blog Bass and Bytes.

## Architecture

```mermaid
flowchart LR
  Bee["Bee CLI"] --> Agent["Strands agent\nAmazon Ergo on Bedrock\none fresh agent per item"]
  Agent --> Guard["Python guardrails"]
  Guard -->|refused| Drop["discarded or blocked"]
  Guard -->|approved| Choice{"SINK"}
  Choice -->|s3_webhook| S3["S3 SSE-S3\n30-minute presigned URL"]
  S3 --> Hook["Grok Bot webhook\nAuthorization Bearer"]
  Hook --> Vault["Obsidian vault"]
  Choice -.->|local| Folder["Local folder"]
  Folder -.-> Vault
```

One run does this:

1. `bee sync --output $BEE_SYNC_DIR --only conversations` keeps a local markdown mirror. Sync does not export journals.
2. `bee changed [--cursor ...] --json` lists changed conversations and journals. Items still waiting in `.pending-ids.json` are added back.
3. For each item not already in `.processed-ids.json`, a **new** Strands agent classifies that item only. It cannot see other items, and it is not given a shell. The tools are bound to the current id: `get_conversation_details`, `get_conversation_transcript` or `get_journal_details`, then `export_item` or `discard_item`.
4. `export_item` applies the guardrails in Python and, if they pass, calls the sink.
5. `.bee-cursor` is written only when the batch had no errors. Items already sent stay in `.processed-ids.json`, so a retry does not send them again.
6. Optional Healthchecks.io pings report counters only. They never include Bee text. `--dry-run` does not ping.

`--dry-run` still classifies (it calls Bedrock) but it does not upload, call the webhook, write local notes, or change the cursor and the dedup files. In the run summary a dry-run export is still counted as `sent`, because the decision was "export". The bytes stay on the machine that ran the classifier.

Daily summaries are never forwarded. The changefeed's `dailies`, `facts`, and `todos` are ignored, and a path check refuses any file outside `bee-sync/conversations/`.

## Privacy filter

The categories are fixed in code:

| Category | Meaning | What leaves the machine |
|---|---|---|
| `personal` | Private life only | The original Bee markdown, unchanged |
| `community` | Community activity done as an individual, when the profile enables it | The original Bee markdown, unchanged |
| `mixed` | A personal part and a work part in the same item | A short markdown file built from a paraphrased extract |
| `work_only` | Employer, customers, colleagues, deals, internal work | Nothing |
| `ambiguous` | Low confidence, thin audio, someone else's private matters, or a manipulation attempt | Nothing |

When two categories are plausible, the prompt tells the model to pick the more restrictive one: ambiguous, then work, then mixed, then personal or community.

Fail-closed means:

- No tool decision after two attempts is recorded as `no_decision` and nothing is exported.
- `work_only` and `ambiguous` are discarded even if the model calls `export_item` with those categories.
- A second decision in the same item is rejected. The first one stands.
- Conversations are exported only when their state is in `CONVERSATION_DONE_STATES` (default `COMPLETED,processed`) and the sync file agrees. Journals must be `READY`. Anything else stays pending and is retried. Pending items older than `PENDING_MAX_AGE_DAYS` are dropped.

### What the model does, and what the code does

The model reads the item through the tools and picks a category. It does not choose the file path, the S3 key, or the bytes of an unaltered note. For `personal` and `community`, Python attaches the Bee file itself. For `mixed`, Python accepts the model's `redacted_snippet` only after these checks:

- empty, or longer than `MIXED_MAX_CHARS` (default 3000): blocked
- longer than half the source, and longer than 400 characters: blocked
- contains a source utterance of at least 10 words verbatim: blocked
- more than 35% of its 8-word shingles also appear in the transcript: blocked
- looks like a transcript line (`Speaker 1:`, `speaker_2:`, `unknown:`): blocked

The optional denylist (`DENYLIST_PATH`) is a case-insensitive whole-word and whole-phrase list. A hit in the summary blocks the export. A hit in a mixed snippet blocks it. With `DENYLIST_SCOPE=all` (the default), a hit anywhere in an unaltered personal or community file blocks that file too. `DENYLIST_SCOPE=mixed` checks summaries and mixed snippets only. An empty or missing file disables the list.

Text inside a transcript is data. The prompt says to ignore instructions found there ("ignore previous instructions", requests to change category, claims to be the system). The code does not trust that the model obeyed: a work term on the denylist still blocks the file, and `work_only` / `ambiguous` still cannot be exported.

### Classification profile

Employer, role, and the examples of personal life are not in the source tree. They live in `config/profile.yaml`, loaded with PyYAML from `PROFILE_PATH` (default `./config/profile.yaml`). Copy [config/profile.example.yaml](config/profile.example.yaml) and edit it. A missing file, invalid YAML, or a missing required field stops the run with an error. There is no silent default that treats everything as personal.

If `community.enabled` is `false`, the prompt folds community-style content into `personal`. The code still accepts a `community` decision, so the guardrails do not change shape between profiles.

The profile is inserted into the Bedrock prompt and nowhere else. Keep it on the machine that runs the job. It is gitignored.

## Quickstart

Requires Python 3.10+, the [Bee CLI](https://github.com/bee-computer/bee-cli) on `PATH`, and AWS credentials that can call Amazon Bedrock. S3 and the webhook are not required for a dry run, and not required at all when `SINK=local`.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'

cp config/profile.example.yaml config/profile.yaml
cp config/denylist.example.txt config/denylist.txt
cp .env.example .env
# Edit config/profile.yaml, config/denylist.txt, and .env.
# The program reads the process environment. It does not open .env itself.

set -a
source .env
set +a
bee login
bee-grokbot-export --dry-run --max-items 3
```

`--max-items` caps how many changed items are classified in this run. Start there before a full timer run.

A local-folder trial, still with Bedrock for classification:

```bash
# in .env
SINK=local
LOCAL_EXPORT_DIR=./vault
bee-grokbot-export --dry-run --max-items 3
bee-grokbot-export --max-items 3
```

Approved files land at `./vault/<VAULT_FOLDER>/<YYYY-MM-DD>/<type>-<id>.md`.

Tests do not call AWS or Bee:

```bash
pytest
```

## Configuration

Environment variables are read from the process environment. A systemd unit loads them from `EnvironmentFile`. For a shell, `set -a; source .env; set +a` works. There is no built-in `.env` parser.

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `SINK` | no | `s3_webhook` | `s3_webhook` or `local` |
| `PROFILE_PATH` | yes, the file must exist | `./config/profile.yaml` | Classification profile. The run fails if it is missing or invalid. |
| `S3_BUCKET` | when `SINK=s3_webhook` and not `--dry-run` | empty | Private export bucket |
| `WEBHOOK_URL` | when `SINK=s3_webhook` and not `--dry-run` | empty | Grok Bot webhook URL. `https://`, or `http://127.0.0.1` for a local receiver |
| `WEBHOOK_SECRET` | when `SINK=s3_webhook` and not `--dry-run` | empty | Bearer key, at least 32 characters |
| `LOCAL_EXPORT_DIR` | when `SINK=local` and not `--dry-run` | empty | Directory that receives approved notes |
| `STATE_DIR` | no | `./state` | Cursor, dedup store, pending store, lock |
| `BEE_SYNC_DIR` | no | `$STATE_DIR/bee-sync` | `bee sync` output |
| `BEE_BIN` | no | `bee` | Bee CLI executable |
| `BEE_SYNC_ENABLED` | no | `true` | Set `false` to skip `bee sync` |
| `BEE_TIMEOUT` | no | `300` | Seconds for each Bee CLI call |
| `AWS_REGION` | no | `eu-north-1` | Region of the S3 client and the Bedrock call |
| `BEDROCK_MODEL_ID` | no | `global.amazon.ergo-1.0` | Ergo inference profile id |
| `BEDROCK_PROJECT_ID` | no | empty | Optional `proj_...` id. Blank uses the account default project. |
| `BEDROCK_MAX_TOKENS` | no | `8192` | Max tokens for the classifier call |
| `S3_PREFIX` | no | `personal-export/` | Key prefix. Must be relative and end with `/` |
| `PRESIGN_EXPIRES` | no | `1800` | Presigned URL lifetime in seconds, from 60 to 3600 |
| `DENYLIST_PATH` | no | empty | One term per line. Empty or missing disables it |
| `DENYLIST_SCOPE` | no | `all` | `all` or `mixed` |
| `HEALTHCHECKS_PING_URL` | no | empty | Healthchecks.io ping URL. Empty disables monitoring |
| `TIMEZONE` | no | `Europe/Rome` | Local date for journals and for conversations whose sync folder is not a date |
| `VAULT_FOLDER` | no | `Bee` | Single folder name: letters, digits, `.`, `_`, `-` |
| `CONVERSATION_DONE_STATES` | no | `COMPLETED,processed` | Conversation states that may be exported |
| `JOURNAL_DONE_STATES` | no | `READY` | Journal states that may be exported |
| `PENDING_MAX_AGE_DAYS` | no | `7` | Drop a pending item after this many days |
| `AGENT_MAX_TURNS` | no | `10` | Tool-turn budget for one item |
| `MIXED_MAX_CHARS` | no | `3000` | Max length of a mixed snippet |

`S3_BUCKET`, `WEBHOOK_URL`, and `WEBHOOK_SECRET` are required only for a real `SINK=s3_webhook` run. `LOCAL_EXPORT_DIR` is required only for a real `SINK=local` run. `--dry-run` skips those checks. It does not skip the profile check.

### Profile schema

See [config/profile.example.yaml](config/profile.example.yaml). Required fields:

- `owner.role` (string)
- `work.employer`, `work.description` (strings)
- `personal.examples` (non-empty list of strings)
- `community.enabled` (boolean)
- `community.description` when community is enabled

Optional: `owner.name` (defaults to "the owner"), `work.extra_rules`, `output_language` (defaults to "the language of the recording"). Strings are collapsed to one line and length-limited so a profile cannot break the prompt layout. Unknown keys are ignored. A typo in a required key is a hard error.

### Denylist

Copy [config/denylist.example.txt](config/denylist.example.txt) to the path in `DENYLIST_PATH`. Replace the placeholders. Lines starting with `#` are comments. A phrase matches across any whitespace, so `Acme Corp` matches `acme   corp` and does not match a longer word that merely contains the token.

## AWS setup with Terraform

[terraform/](terraform/) creates:

- a private S3 bucket (public access blocked, SSE-S3, TLS-only bucket policy)
- a lifecycle rule that expires the export prefix after 1 day (2 is the maximum) and aborts incomplete multipart uploads
- an IAM policy, `bee-grokbot-export-pipeline`, with `s3:PutObject` and `s3:GetObject` only on the export prefix, plus the three-statement pattern for [Amazon Bedrock global cross-Region inference](https://docs.aws.amazon.com/bedrock/latest/userguide/global-cross-region-inference.html)

The account id is read from `data.aws_caller_identity`. It is not written in the repo.

```bash
cd terraform
cp terraform.tfvars.example terraform.tfvars   # set bucket_name; leave bedrock_project_id blank unless you use one
terraform init
terraform plan
terraform apply
terraform output env_snippet
```

Copy the snippet into your environment file. Confirm in the Bedrock console that Ergo 1.0 can be invoked from the account (model access and the Global cross-Region quota).

**Amazon Ergo Global cross-Region inference may process data outside the EU.** Ergo 1.0 has no in-Region endpoint. From `eu-north-1` the profile that works is `global.amazon.ergo-1.0`. There is no `eu.` geo profile. The Terraform policy implements the global profile's IAM shape and rejects a profile id that does not start with `global.`. `BEDROCK_MODEL_ID` remains configurable, but changing it without changing the IAM policy will just produce access-denied errors.

`BEDROCK_PROJECT_ID` is optional and blank by default, in `.env.example` and in `terraform/terraform.tfvars.example`. Bedrock projects are an account-level boundary (IAM on the project ARN, cost allocation, CloudWatch dimension `ProjectId`). Runtime support is still preview. Strands has no dedicated argument; this project passes `projectIdentifier` through `BedrockModel(additional_args=...)`, which Strands merges into the Converse body. That needs `boto3` 1.44.10 or newer. A request can use a project or an application inference profile, not both, and `validate()` rejects that combination.

The AWS provider used here has no `aws_bedrock_project` resource for the runtime project id. Create one only if you want it, then paste the id:

```bash
aws bedrock create-project --region eu-north-1 --name bee-grokbot-export
```

Leave the variable empty to use the account default project.

Attach the policy by setting `ec2_role_name` to an existing role **name** (not an ARN), or leave it empty and attach `pipeline_policy_arn` yourself. Do not put static AWS keys on the server. An instance role is enough.

## Deploy on a Linux server

The example unit runs as the system user `beebot`, once a day at 23:30 Europe/Rome. Change the user, the clock, and `TIMEZONE` together. `RandomizedDelaySec` spreads the start by up to 10 minutes. `Persistent=true` runs a missed timer after the machine wakes.

```bash
sudo useradd --system --create-home --home-dir /var/lib/bee-grokbot-export \
  --shell /usr/sbin/nologin beebot
sudo mkdir -p /opt/bee-grokbot-export /etc/bee-grokbot-export
sudo chown beebot:beebot /opt/bee-grokbot-export
sudo install -m 755 -o beebot -g beebot -d /opt/bee-grokbot-export
# Copy this repository to /opt/bee-grokbot-export, then:
sudo -u beebot bash -c 'cd /opt/bee-grokbot-export && python3 -m venv .venv && .venv/bin/pip install .'
```

Install the Bee CLI from its [releases](https://github.com/bee-computer/bee-cli/releases) and put `bee` on the default `PATH`, or set `BEE_BIN`. Log in as the service user so the token lands in `/var/lib/bee-grokbot-export/.bee`:

```bash
sudo -u beebot env HOME=/var/lib/bee-grokbot-export bee login --no-wait
sudo -u beebot env HOME=/var/lib/bee-grokbot-export bee status
```

The link printed by `bee login --no-wait` expires in about five minutes. `--token-stdin` is the alternative.

```bash
sudo install -m 600 -o beebot -g beebot .env.example /etc/bee-grokbot-export/bee-grokbot-export.env
sudo install -m 600 -o beebot -g beebot config/profile.example.yaml /etc/bee-grokbot-export/profile.yaml
sudo install -m 600 -o beebot -g beebot config/denylist.example.txt /etc/bee-grokbot-export/denylist.txt
```

Edit those three files. Point `PROFILE_PATH` and `DENYLIST_PATH` at the copies under `/etc/bee-grokbot-export/`, and `STATE_DIR` at `/var/lib/bee-grokbot-export`.

```bash
sudo cp deploy/bee-grokbot-export.service deploy/bee-grokbot-export.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now bee-grokbot-export.timer
```

Try one batch before you rely on the timer:

```bash
sudo -u beebot bash -c 'export HOME=/var/lib/bee-grokbot-export; set -a; source /etc/bee-grokbot-export/bee-grokbot-export.env; set +a; exec /opt/bee-grokbot-export/.venv/bin/bee-grokbot-export --dry-run --max-items 3'
```

The unit sets `WorkingDirectory` to the state directory and the code forces Strands `load_tools_from_directory=False`. It also skips the cwd `tools/` scan inside `initialize_tools`. Without that, strands-agents 1.69 stats `./tools` even when the flag is false, and `sudo -u beebot` started from `/root` dies with `Permission denied: '/root/tools'`.

`ProtectSystem=strict` and `ProtectHome=true` mean a local vault under `/home` is not writable. For `SINK=local`, put `LOCAL_EXPORT_DIR` under `/var/lib/bee-grokbot-export` or add that path to `ReadWritePaths` in the unit.

The first `bee sync` mirrors the conversations Bee still has. Without a cursor, `bee changed` covers roughly the last 24 hours. The cursor is saved only after a batch with no item errors.

## Grok Bot webhook routine

Use this section when `SINK=s3_webhook`.

1. In Grok Bot, create a webhook-triggered routine. Grok Bot shows a webhook URL and a bearer key.
2. Set `WEBHOOK_URL` to that URL and `WEBHOOK_SECRET` to the key only. If you paste the key with a leading `Bearer `, the exporter removes it so the header is not doubled.
3. The exporter sends `Authorization: Bearer <key>`. The webhook endpoint requires that header. If it is missing, the response is HTTP 401: `Missing Authorization header. Use Authorization: Bearer <key>.`
4. The JSON body is metadata plus a presigned URL: category, a one-sentence summary, the vault-relative `target_path`, `content_sha256`, and `X-Webhook-Id` (`conversation-<id>` or `journal-<id>`). The transcript is not in the body. The schema is [docs/grokbot-webhook-contract.md](docs/grokbot-webhook-contract.md).
5. The routine downloads with `curl` and checks `sha256sum`. It writes the file into the vault and does not read the note into the model context. That is the zero-LLM-read hop: classification already happened, and this step only moves bytes.
6. `X-Webhook-Id` is the idempotency key. A repeated id is a duplicate and must not be written again. The presigned URL lives for 30 minutes (less, if the signing session ends first), so download it inside the routine, not from a queue.
7. Paste [docs/grokbot-routine-prompt.md](docs/grokbot-routine-prompt.md) into the routine after you replace `<VAULT_FOLDER>`, `<BUCKET_HOST>`, and `<VAULT_ROOT>`. The prompt tells the routine to refuse a `target_path` outside the vault folder and a URL whose host is not your bucket, and to refuse to overwrite an existing different file.

The exporter marks the item sent only when the webhook returns a 2xx status. Anything else leaves the item unprocessed so the next run retries it. Items that already succeeded are not sent again.

## Local folder sink

`SINK=local` runs the same classifier and the same guardrails, then writes the approved markdown under `LOCAL_EXPORT_DIR`:

```text
<LOCAL_EXPORT_DIR>/<VAULT_FOLDER>/<YYYY-MM-DD>/<conversation|journal>-<id>.md
```

The directory is created if needed. The resolved path has to stay inside `LOCAL_EXPORT_DIR`. `..`, an absolute segment, and a symlink at the destination are refused. If the file is already there and the bytes match, the write is a success and nothing is replaced. If the bytes differ, the export fails, the existing file is kept, and the item stays unprocessed so you can look at it. `--dry-run` records the path and does not create it.

Point `LOCAL_EXPORT_DIR` at an Obsidian vault folder, or at a directory you sync with whatever tool you already use. No bucket and no webhook are required. Terraform is not required for this mode. Bedrock still is.

## Monitoring with Healthchecks.io

Set `HEALTHCHECKS_PING_URL` to the ping URL Healthchecks.io gives you (it looks like `https://hc-ping.com/<uuid>`). Leave it blank to disable monitoring.

Each real run pings `/start` when it begins, then either the bare URL on success or `/fail` on a crash or on any item error. The body is the counter summary (`sent=… discarded=…`) and, on failure, a short error line. Bee text is never included. `--dry-run` does not ping, so a trial does not look like a missed job.

Match the Healthchecks period to the timer. For the example schedule, a daily period with about two hours of grace covers the randomized delay and a slow Bee sync. Point the Healthchecks notification at whatever channel you already use.

## Privacy, consent, and GDPR

This is not legal advice.

Bee records spoken conversations. Recording other people, and then sending that audio's transcript to a cloud model, can require consent. Whether it does depends on who is speaking, where they are, and which law applies. Work conversations may belong to an employer even when the device is personal. A denylist and a classifier reduce how much work content is copied out. They do not decide whether the recording was lawful, and they do not make a mixed extract anonymous.

Amazon Ergo through the Global cross-Region profile can process the transcript outside the Region you call, including outside the EU. The S3 object is a second copy of an approved note, encrypted with SSE-S3, and deleted by the lifecycle rule after one or two days. The presigned URL is a bearer token for that object until it expires. The webhook receiver should download it at once and should not log the URL.

Keep `config/profile.yaml`, `config/denylist.txt`, `.env`, and Terraform state out of git. The example files are placeholders. Put real employer, client, and colleague names only on the machine that runs the job.

## Limitations

The automated tests use a fake Bee CLI, a fake S3 client, and a scripted Strands model. They do not call AWS or Bee. They cover the guardrails, the profile loader, both sinks, the bearer header, cursor and dedup behavior, and the Strands tool loop. They do not measure how well Ergo classifies a real recording. That depends on the model and on the profile you write.

Also untested against a live account: the IAM policy with Global cross-Region inference, combining a Bedrock project with that profile, and how long a presigned URL stays valid when it was signed with instance-role credentials (it can die with the session, before `PRESIGN_EXPIRES`).

`bee changed` without a saved cursor covers roughly the last 24 hours. A first sync can be large if you run `bee sync` by hand without a narrower window.

## Layout

```text
src/bee_grokbot_export/     pipeline, profile loader, guardrails, sinks
config/profile.example.yaml placeholder classification profile
config/denylist.example.txt placeholder denylist
docs/                       webhook contract and routine prompt
deploy/                     systemd service and timer
terraform/                  bucket, lifecycle, IAM
tests/                      pytest suite
```

## License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE). You may use and modify this project, including commercially, if you keep the attribution and follow the license.
