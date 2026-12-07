# Delegation of Connectivity Entitlements Across Network Domains

A research prototype for delegating a limited network-data allowance to another user and enforcing it at one or more points. It compares three mechanisms for authorization, quota enforcement, revocation, accounting, and coordination.

**Lakshmi Priyanka Derangula** · M.Sc. Computer Science · Hochschule für Angewandte Wissenschaften Kiel (Kiel University of Applied Sciences)

[Research report](docs/Research_Report.pdf) · [Presentation](docs/Presentation.pptx) · [Revised proposal](docs/Revised_Proposal_v2.pdf)

## Mechanisms

| Mechanism | How it authorizes a request | How it accounts for usage and revokes access |
| --- | --- | --- |
| **M1 — Centralized** | Each enforcement point checks the same central allowance. | PostgreSQL records usage and holds the authoritative revocation state. |
| **M2 — Exclusive partitioning** | Each enforcement point checks its own allocated share of the allowance. | Local usage is synchronized to PostgreSQL. Each point applies the revocation update to its local state. |
| **M3 — Voucher-based** | Each enforcement point redeems a provisioned voucher against its local balance. | Redemption records are reconciled centrally. Revocation is applied at the enforcement points. |

The backend uses **FastAPI**, **PostgreSQL** for central state, and **SQLite** for local enforcement state. The dashboard uses **React, TypeScript, and Vite**. In the experiments, B1 and B2 represent logically separate enforcement points. The live phone demo uses a laptop hotspot and an explicit proxy. The controlled experiments model cross-domain behavior within the prototype.

## Run locally

The examples use **Windows PowerShell** and assume Python **3.12**, Node.js **24** with npm, and Docker Compose. Run the following from the repository root after cloning.

1. Create a root `.env` file for Docker Compose. Choose a local development password. This example uses `local_demo_password` so the value can also be used directly in the database URL.

   ```dotenv
   POSTGRES_PASSWORD=local_demo_password
   ```

   Start PostgreSQL and check that the container becomes healthy.

   ```powershell
   docker compose up -d postgres
   docker compose ps
   ```

2. Create `backend/.env` with the corresponding database URL. To use the managed phone gateway, add `GATEWAY_ADMIN_TOKEN` to this file with a locally generated secret of at least 32 characters.

   ```dotenv
   DATABASE_URL=postgresql://connectivity_user:local_demo_password@127.0.0.1:5433/connectivity_research
   ```

   Install dependencies, apply the schema, and start the API. `requests` and `httpx` are additional dependencies used by the experiment scripts.

   ```powershell
   py -3.12 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r .\backend\requirements.txt
   .\.venv\Scripts\python.exe -m pip install requests httpx
   .\.venv\Scripts\python.exe .\backend\migrate.py
   .\.venv\Scripts\python.exe -m uvicorn main:app --app-dir backend --host 127.0.0.1 --port 8000
   ```

   Check [database health](http://127.0.0.1:8000/db-health) before running experiments.

3. In a second terminal at the repository root, start the dashboard.

   ```powershell
   cd frontend
   npm ci
   npm run dev -- --strictPort
   ```

   Open [the dashboard](http://localhost:5173). Vite forwards requests under `/api` to the backend on port 8000. Both `.env` files are ignored by Git.

   **Known build issue.** The current checkout fails the production TypeScript build with TS2552 because `MechanismPartitionPage.tsx` references an undefined `refetch`. The backend experiment commands below run independently of the frontend.

## Run the experiments

Run the following from the repository root with the local database available and migrations applied. Keep the main backend API running on port 8000 for the quota-exhaustion and persisted-accounting checks. The scripts create test records. Use a database dedicated to the prototype.

| Criterion | Script and what it measures |
| --- | --- |
| **C1 — Authorization latency** | [run_c1_comparative_latency.py](backend/run_c1_comparative_latency.py) times 100 direct 1 MB authorization calls per mechanism after 10 warm-ups. Setup and post-run synchronization are outside the timed interval. |
| **C2 — Quota enforcement** | [test_quota_exhaustion.py](backend/test_quota_exhaustion.py) verifies the 2 GB limit for all three mechanisms. [run_c2a_concurrency.py](backend/run_c2a_concurrency.py) tests concurrent requests at one enforcement point. |
| **C3 — Revocation** | [run_c3_comparative_revocation.py](backend/run_c3_comparative_revocation.py) checks that new requests are rejected at B1 and B2 after revocation takes effect. |
| **C4 — Accounting correctness** | [verify_persisted_accounting.py](backend/verify_persisted_accounting.py) compares authorization outcomes with PostgreSQL records and checks that repeated synchronization does not count usage twice. |
| **C5 — Setup and coordination overhead** | [run_c5_setup_overhead.py](backend/run_c5_setup_overhead.py) times partition allocation and voucher issuance. [run_coordination_traffic.py](backend/run_coordination_traffic.py) separately counts PostgreSQL messages and TCP payload bytes over 300 requests per mechanism. |

```powershell
.\.venv\Scripts\python.exe .\backend\run_c1_comparative_latency.py
.\.venv\Scripts\python.exe .\backend\test_quota_exhaustion.py
.\.venv\Scripts\python.exe .\backend\run_c2a_concurrency.py
.\.venv\Scripts\python.exe .\backend\run_c3_comparative_revocation.py
.\.venv\Scripts\python.exe .\backend\verify_persisted_accounting.py
.\.venv\Scripts\python.exe .\backend\run_c5_setup_overhead.py
.\.venv\Scripts\python.exe .\backend\run_coordination_traffic.py --repo .
```

The timing and coordination scripts write CSV files under `experiments/results/` and print their paths. The coordination script expects a loopback PostgreSQL connection. It includes M2/M3 reconciliation after every 20 requests and reports setup separately.

### Additional report experiments

- **Active transfers during revocation.** [run_active_revocation.py](backend/run_active_revocation.py) drives two concurrent controlled HTTP transfers. In a separate PowerShell window at the repository root, start the transfer service as shown below. Leave it running and run the second block from another window. The runner explicitly waits 10 seconds before applying revocation at B2 for M2 and M3.

  ```powershell
  New-Item -ItemType Directory -Force .\experiments\results | Out-Null
  $env:ACTIVE_REVOCATION_RESULTS_FILE = Join-Path (Get-Location).Path "experiments\results\active_server_$([guid]::NewGuid().ToString('N')).jsonl"
  .\.venv\Scripts\python.exe -m uvicorn active_revocation_traffic:app --app-dir backend --host 127.0.0.1 --port 8001
  ```

  ```powershell
  .\.venv\Scripts\python.exe .\backend\run_active_revocation.py --repetitions 1
  ```

  Use `--repetitions 5` for the report's trial count. The `--delay-ms` option controls the transfer harness pacing. The B2 revocation wait is set separately in the runner.

- **Matched HTTP transfer overhead.** [run_c1_matched_http.py](backend/run_c1_matched_http.py) compares paired transfers through an in-process test harness. Run `.\.venv\Scripts\python.exe .\backend\run_c1_matched_http.py --repo .` from the repository root.
- **Historical experiment prerequisites.** The matched byte-cap runner checks the source hashes of the benchmarked revision. The independent HTTP accounting runner requires the original, hash-checked evidence file, which is absent from this checkout. The report's duplicate-voucher experiment used an earlier configuration. The current voucher service checks enforcement-point assignment, so the historical C2B voucher condition should be interpreted using the research report and saved evidence.

## Live phone demo

1. Join the laptop's hotspot from the phone and create a small active **M1** delegation in the dashboard.
2. In **Live Gateway Control**, sign in locally using `GATEWAY_ADMIN_TOKEN`. Select the laptop interface facing the phone, enter the phone's IP as the allowed client, and start the gateway on port `8888`.
3. Configure the phone's Wi-Fi proxy with the laptop's hotspot IP and port `8888`. Open a page and check for a new gateway session.
4. Revoke the delegation and make a new browser request through the proxy. The gateway should reject that request while the hotspot stays connected.

The dashboard's **managed gateway** is M1-only. The backend also exposes manual proxy modes for M2 and M3 through [internet_gateway.py](backend/internet_gateway.py). The demo observes traffic that uses the configured proxy.

## Selected report results

These are the recorded results from the report's test environment. Timing and protocol totals can vary across environments.

| Metric | M1 | M2 | M3 |
| --- | ---: | ---: | ---: |
| Median direct authorization latency (ms) | 25.049 | 6.452 | 6.320 |
| p95 direct authorization latency (ms) | 63.076 | 8.779 | 8.433 |
| Post-revocation checks rejected | 10/10 | 10/10 | 10/10 |
| PostgreSQL messages over 300 requests | 18,300 | 3,690 | 7,095 |
| TCP payload bytes over 300 requests | 815,252 | 183,144 | 266,007 |

For routine HTTP accounting, the client, server, and central consumption records each agreed at **10 MB per mechanism**. In the historical M3 active-revocation trials, the ledger matched the client-received and server-authorized totals at **68,157,440 bytes**, while the voucher and delegation consumption counters remained at zero after reconciliation. See the [research report](docs/Research_Report.pdf) for methodology and limitations.

## Repository layout

| Path | Contents |
| --- | --- |
| [backend/](backend/) | API, gateway, quota services, SQL migrations, and experiment scripts |
| [frontend/](frontend/) | React dashboard and Vite configuration |
| [docs/](docs/) | Report, presentation, revised proposal, and screenshots |
| `experiments/results/` | Results generated by local runs |

Screenshot evidence is organized by mechanism under [M1](docs/screenshots/M1/), [M2](docs/screenshots/M2/), and [M3](docs/screenshots/M3/).
