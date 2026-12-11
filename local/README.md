# ShopHelper local services

`local/docker-compose.yml` runs everything Phase 1 needs on this machine. No AWS account is needed.
See docs/SPEC.md section 14.

| Service | Profile | Endpoint | Used for |
|---|---|---|---|
| `dynamodb-local` + `seed` | (default) | `http://localhost:8000` | the default data store (Step 9) |
| `aws-emulator` | `emulator` | `https://127.0.0.1:9297` | the same integration tests on AWS's own emulator (Step 10) |
| `ui`, `jaeger` | (default) | `:8081`, `:16686` | chat mockups, traces |
| `ollama` | `model` | `:11434` | local model (Step 12) |
| `localstack` | `localstack` | `:4566` | optional comparison |

Copy `local/.env.example` to `local/.env` first. Nothing in it is a secret.

## DynamoDB Local (Step 9)

```powershell
docker compose --env-file local/.env -f local/docker-compose.yml up -d dynamodb-local seed
```

It speaks plain HTTP and accepts any keys, so the repo signs with the dummies `local`/`local`.

## AWS Emulator (Step 10)

AWS Emulator is AWS's own local emulator (released 11 Nov 2026, open source, CC0). It keeps state in
memory, returns HTTP 501 `NotImplemented` for any operation it doesn't implement yet, and doesn't
evaluate IAM policies. Use real AWS for security tests.

### Build and start it

AWS publishes **no prebuilt image**. `local/aws-emulator/Dockerfile` is the one from the user guide
(*Getting started with Docker*). It downloads the emulator's Linux package (about 250 MB) from
`downloads.aws.com` onto Amazon Linux 2023. Compose builds it the first time and tags it
`AWS_EMULATOR_IMAGE` (`aws-emulator`).

```powershell
New-Item -ItemType Directory -Force "$env:USERPROFILE\.aws\emulator"
```
```powershell
docker compose --env-file local/.env -f local/docker-compose.yml --profile emulator up -d --build aws-emulator
```
```powershell
curl.exe --cacert "$env:USERPROFILE\.aws\emulator\9297\ca.pem" https://127.0.0.1:9297/__admin/health
```

The last command prints `ok`. To pick up a newer emulator release, rebuild without the cache
(`docker compose ... --profile emulator build --no-cache aws-emulator`).

Notes on the setup:

- **HTTPS, with keys that change.** Each start writes a new key pair and a new self-signed CA to
  `%USERPROFILE%\.aws\emulator\9297\` (`emulator_credentials`, `ca.pem`, `config`). Compose mounts
  that folder into the container. Unlike DynamoDB Local, the emulator checks signatures: the dummy
  keys `local`/`local` get **403 `UnrecognizedClientException`**. So for an `https://` endpoint,
  `DynamoRepo.from_env()` uses `emulator_client()`, which reads that run's keys and CA for the
  endpoint's port. It never uses a profile or keys from the shell. `AWS_EMULATOR_HOME` moves the folder.
- **127.0.0.1 only.** The port is published on 127.0.0.1, as the guide says. Inside the container the
  emulator listens on 0.0.0.0 and logs a warning about it; that's expected in a container.
- **Memory.** The container is limited to 2 GiB with no swap, as in the guide. Going over kills it
  (exit 137) and every table is lost. The full test run uses about 250 MiB.
- **Telemetry** is on by default in the emulator. Compose sets `EMULATOR_TELEMETRY=off`.
- **Package signature.** `rpm -i` warns `NOKEY` because AWS's signing key isn't imported in the base
  image, so the package's signature isn't checked. The guide's Dockerfile does the same. It is
  downloaded over HTTPS from AWS.
- **Seeding.** The `seed` container is for DynamoDB Local only: it would need the CA and keys inside
  the container. Seed the emulator from the host instead (below).

### Run the tests and the CLI on it

```powershell
pytest -m integration -k emulator
```
```powershell
$env:AWS_ENDPOINT_URL_DYNAMODB="https://127.0.0.1:9297"; python local/seed/seed.py
```
```powershell
$env:REPO="dynamodb"; python -m agent.cli tool lookup_order --as C-1003 --order O-10021
```

`Remove-Item env:REPO, env:AWS_ENDPOINT_URL_DYNAMODB` goes back to the in-memory repo.
Stopping the emulator loses every table. After a restart the keys and CA are new, so seed again.

### What it covers for ShopHelper (checked 10 Dec 2026, emulator release v1.0.1172)

The integration suite is green: all 32 `emulator` tests pass. That is the 31 repo-contract tests,
including the 20-thread refund race, plus the 14-command CLI parity script. Every operation
DynamoRepo uses is implemented, and none returned 501:

| Operation / behaviour | Emulator | Fallback needed |
|---|---|---|
| CreateTable (PAY_PER_REQUEST, GSIs), DeleteTable, `table_exists` / `table_not_exists` waiters | ✅ | none |
| Table status `CREATING` → `ACTIVE`, `DELETING` for about 2 s (DynamoDB Local skips both, as real DynamoDB does not) | ✅ more realistic | none: the waiters now poll every 1 s, not boto's 20 s, so re-seeding existing tables takes about 20 s, not 2½ minutes |
| PutItem, GetItem, Scan (paginated), BatchWriteItem | ✅ | none |
| Query on the table and on GSIs (`customer-date-index`, `customer-created-index`) | ✅ | none |
| PutItem / UpdateItem with `ConditionExpression` → `ConditionalCheckFailedException` | ✅ | none |
| TransactWriteItems, all-or-nothing | ✅ | none |
| `TransactionCanceledException` with per-item `CancellationReasons` (`None`, `ConditionalCheckFailed`) | ✅ same as DynamoDB Local | none (the repo's message-parsing fallback isn't needed) |
| TransactGetItems | ✅ (not used yet) | none |
| Numbers (`64.10` comes back as `64.1`, as on DynamoDB) | ✅ | none |
| SigV4 signature check | ✅ enforced | none |
| IAM / resource policies | ❌ not evaluated | real AWS in Phase 2 |

So there's no gap to fall back from today. If a later emulator release, or a new repo operation,
returns 501 `NotImplemented`, run that test on DynamoDB Local (`-k dynamodb-local`) or moto
instead, and add a row to this table.

AWS doesn't publish a per-operation list for DynamoDB. The fidelity page
(https://docs.aws.amazon.com/emulator/latest/userguide/fidelity.html) gives per-release scores, and
https://github.com/aws/aws-emulator-evaluation-suite lists the fidelity tests. So the table above
comes from this project's own tests and a direct check of each call, not from AWS's report.
