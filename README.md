# GatePool

**3-rider campus-to-metro micro-pooling PWA for the 6:00 PM MPSTME Main Gate exit surge.**

- **[Live app](https://gatepool.amplify.app/)`**
- **[Demo video](https://www.youtube.com/watch?v=RwzYb4HEuzc)**

## Problem

At 6:00 PM, hundreds of MPSTME students leave the Main Gate at once trying to reach nearby metro stations. Solo rides get cancelled, drivers surge prices, and students wait without knowing whether anyone else is heading their way. Phone-number sharing and ad-hoc WhatsApp coordination also create privacy and safety gaps.

## Solution

GatePool forms **3-rider pools** for three destinations only:

- `GUNDAVALI_METRO` (55%)
- `DN_NAGAR_METRO` (25%)
- `ANDHERI_STATION` (20%)

Students sign in with Cognito email OTP, verify with an institutional email or authenticated College ID OCR, pick an `ANY` or `WOMEN_ONLY` pool, and match with nearby students. A pool locks at 3 riders with a shared 4-digit meetup code; the Captain uploads a ride screenshot, Amazon Textract extracts the fare and vehicle number, and payment unlocks only after the physical meetup handshake. A single local command, `python3 eval.py`, benchmarks the matching model with zero AWS calls.

## Architecture

```mermaid
flowchart LR
  Student["Student browser / installed PWA"]
  Amplify["AWS Amplify Hosting\nap-south-1\nReact + Vite PWA"]
  Cognito["Amazon Cognito\nEmail OTP + JWT"]
  APIGW["API Gateway HTTP API\nCognito JWT authorizer"]
  Lambda["AWS Lambda (Python 3.12)\nMatching, OCR, pool & settlement handlers"]
  DDB[("DynamoDB\nUsers + ActivePools with TTL")]
  S3[("Amazon S3\nUploads + fit-photos 1-day lifecycle")]
  Textract["Amazon Textract\nCollege ID & ride screenshot OCR"]

  Student --> Amplify
  Student -->|Signup / OTP / login| Cognito
  Student -->|Bearer JWT| APIGW
  Cognito -.->|JWT validation| APIGW
  APIGW --> Lambda
  Lambda --> DDB
  Lambda --> S3
  Lambda --> Textract
```

All backend resources are defined in `backend/template.yaml` (AWS SAM, `ap-south-1`). The frontend is a React + Vite PWA served by AWS Amplify Hosting with a custom service worker for the offline app shell.

## Engineering Guardrails

### Option A authentication and College ID OCR

- Cognito email OTP is required for every account. Institutional domains (`.edu.in`, `.ac.in`, `@nmims.edu.in`, `@nmims.in`, `@svkm.ac.in`) auto-unlock pooling; personal emails can still sign up and log in but must complete OCR verification before matching.
- ID uploads use authenticated `POST /auth/id-upload-url` and `POST /verify-id` routes with `CognitoAuthorizer`. Presigned uploads are restricted to `id-verifications/<uuid>.<ext>` and JPG/PNG files up to 5 MB.
- Textract OCR fails fast with clear `400` errors:
  - Campus identifier must include `MUKESH PATEL`, `MPSTME`, `NMIMS`, or `SVKM`.
  - Expiry year must be `>= 2026`.
  - Student marker must include `B.TECH`, `M.TECH`, `MBA`, `STUDENT`, or a 9–11 digit roll number.
- Successful verification stores `verified=true`, `is_verified=true`, `verification_method="ID_OCR"`, preserves an existing `gender`, and unlocks pooling.

### Matching and pool lifecycle

- `POST /match` targets `target_size=3`, prioritizes `priority=1` Captain-First pools, strictly partitions `WOMEN_ONLY` from `ANY`, and skips `excluded_users`.
- A solo rider is `SEARCHING` with no timer. The 5-minute `PARTIAL_OPEN` countdown starts only when the second rider joins; the third rider immediately locks the room as `MATCHED` and assigns the 4-digit meetup code.
- Fares split equally across pooled riders (`÷3` live split), with final fare locked only when the Captain uploads the booking screenshot for Amazon Textract OCR.

### Per-rider 4-digit meetup handshake

- `POST /verify-meetup` requires a co-rider to enter the shared 4-digit meetup code when more than one rider is present; the Captain is auto-counted once a co-rider verifies.
- `verified_riders` tracks each rider individually, and the room flips to `MEETUP_VERIFIED` only when every rider in `rider_ids` is verified.
- Payment is locked before the gate handshake: `POST /settle` returns `403` unless status is `MEETUP_VERIFIED`.

### Vote-based keep-waiting and no-show consensus

- `POST /keep-waiting` records per-rider votes. `PARTIAL_OPEN` requires all riders; `CAPTAIN_CLAIMED` requires verified riders plus the Captain. The 5-minute timer resets only on full consensus.
- `POST /no-show` uses `no_show_votes: [{voter_id, target_user_id}]` consensus before removing an unverified rider, excluding them, recalculating fares, verifying the remaining room, and applying the consecutive no-show counter.
- Keep-waiting and no-show votes are mutually exclusive per rider. Consensus and room state changes clear both vote sets so stale ballots cannot leak into a new state.
- Four consecutive no-shows trigger a 30-minute `cooldown_until`, enforced by `match.py`.

### Post-expiry `CAPTAIN_CLAIMED` deadlock escape

- Before the meetup deadline, leaving a `CAPTAIN_CLAIMED` room returns `409 "Cannot leave room after Captain has claimed a ride."`.
- Once the meetup timer expires (`meetup_deadline ?? expires_at ?? captain_timeout_at`), `Leave Room (0 Strikes)` appears in the room UI and calls `POST /leave-room`.
- Post-expiry leaving has zero strikes, removes and excludes the leaver, clears votes/verified/captain/claim/payment fields, deletes their fit photo, and re-swarmes the remainder to `PARTIAL_OPEN` with a fresh 5-minute timer, `SEARCHING`, or `CLOSED` depending on how many riders remain.
- The room UI polls `GET /pool/{id}` every 5 seconds, pauses when the tab is hidden, and refreshes immediately on visibility change.

### Ephemeral fit-check photos

- `POST /upload-url` accepts `purpose=fit_photo` only from members of `MATCHED` or `CAPTAIN_CLAIMED` pools. The key is always `fit-photos/<pool_id>/<user_id>.jpg`.
- `GET /pool/{id}` returns short-lived presigned view URLs so photos are visible only inside the room.
- Photos are deleted on rider leave, no-show removal, and pool settlement, and the S3 bucket lifecycle expires `fit-photos/` objects after 1 day.

### Payment dispute controls

- The `MEETUP_VERIFIED` payment screen uses `FLAG UNPAID SHARE` / `✓ FLAGGED` actions for disputed shares.
- `POST /strike` allows at most one strike per rider per pool. `NO_SHOW` and `NON_PAYMENT` ban at 2 strikes; `FARE_FRAUD` and `DISPUTE_FARE` ban immediately.

## Benchmark

`eval.py` runs a **local, zero-cost discrete-event simulation** using only the Python standard library. It makes no API Gateway, Cognito, DynamoDB, S3, or Textract calls.

```bash
python3 eval.py
```

Defaults simulate 250 students exiting over a 15-minute wave across the three hubs with a 55% / 25% / 20% distribution (138 `GUNDAVALI_METRO`, 62 `DN_NAGAR_METRO`, 50 `ANDHERI_STATION`), 3-seat pools, a 5-minute `PARTIAL_OPEN` window, `MATCHED` locking, equal fare splitting, and a deterministic seed. The default run also models the `WOMEN_ONLY` partition with a 30% opt-in share; use `--women-only-share 0` for a single `ANY` queue, or pass `--json` for machine-readable output.

**Benchmark output targets (the script prints exact observed values):**
| Metric | Observed (`seed=2026`, 250 students, 15 min) |
| --- | --- |
| Match efficiency | **97.2%** (243/250, 81 × 3-seat pools) |
| Mean wait delay | **0.33 min** (p95: 1.34 min) |
| Total saved | **₹16,800 (66.7%)** vs matched solo fares (64.8% across all 250) |

The script also prints the p95 wait, per-hub matches, expired partial pools, and savings against all 250 students' solo baseline. Unmatched riders are reported explicitly and are not counted in the matched-rider savings denominator. *Note: `eval.py` is a local deterministic simulation using assumed solo fare baselines (`₹96` / `₹120` / `₹105`) with zero AWS or live ride-hail API calls.*

## Local Setup

### Prerequisites

- Node.js 20+ and npm
- Python 3.12+ (for the backend and `eval.py`)
- AWS CLI and AWS SAM CLI, configured for `ap-south-1`
- Docker only if you want fully local Lambda invocation; SAM build/deploy works without it for pure Python handlers

### Backend (`ap-south-1`)

```bash
cd backend
sam build
sam deploy --guided
```

Use stack name `gatepool-backend` and region `ap-south-1`. You can also run `./deploy.sh`, which wraps `sam build && sam deploy --guided`. After deployment, copy the stack outputs (`ApiUrl`, `UserPoolId`, `UserPoolClientId`, `UploadsBucketName`) into `frontend/src/api.js` and `frontend/src/cognito.js` if the stack was recreated or changed.

### Frontend

```bash
cd frontend
npm ci
npm run dev
```

Open the Vite URL printed in the terminal (default port `3000`). The frontend points at the live API URL in `frontend/src/api.js`.

Production build check:

```bash
cd frontend
npm run build
npm run preview
```

`frontend/public/manifest.webmanifest`, `frontend/public/sw.js`, and the SVG icons are copied into `frontend/dist` by Vite. In a production build, `main.jsx` registers `/sw.js`; open DevTools → Application → Manifest/Service Workers to verify the PWA and test offline shell reload.

## Deploying the PWA to AWS Amplify Hosting

1. Push the repository to GitHub:

```bash
git add .
git commit -m "feat: eval.py simulation benchmark, PWA & Amplify deploy"
git push origin main
```

2. In the AWS Console, switch the region to **Asia Pacific (Mumbai) `ap-south-1`**, open **AWS Amplify → Hosting → New app → Host web app**, and connect the repository and `main` branch.
3. Amplify reads `/amplify.yml` from the repository root. It runs `npm --prefix frontend ci`, builds with `npm --prefix frontend run build`, and publishes `frontend/dist`.
4. Add an SPA rewrite rule so direct route loads such as `/room/:poolId` resolve to the PWA:

```text
Source: </^[^.]+$|\.(?!(css|gif|ico|jpg|js|png|txt|svg|woff|woff2|ttf|map|json|webmanifest)$)([^.]+$)/>
Target: /index.html
Status: 200
```

5. Copy the Amplify app URL into the `Live app` placeholder above. Record a short demo walkthrough (login → OCR fallback → match → meetup code → payment) and paste the link into the `Demo video` placeholder.
6. Verify on the deployed URL:
   - Install prompt/manifest appears in Chrome DevTools → Application.
   - Direct navigation to `/dispatch` and `/room/<poolId>` works.
   - Offline reload serves the cached GatePool shell.
   - `python3 eval.py` still passes locally with the benchmark target bands.

## Repository Map

```text
.
├── amplify.yml                 # Amplify Hosting build + frontend/dist artifact
├── eval.py                     # Local zero-cost discrete-event benchmark
├── README.md
├── SPEC.md
├── SUBTASKS.md
├── backend/
│   ├── template.yaml           # SAM stack: Cognito, HTTP API, Lambdas, DynamoDB, S3
│   ├── handlers/               # Matching, auth/OCR, votes, meetup, settlement, strikes
│   ├── deploy.sh
│   └── smoke_test.py
└── frontend/
    ├── public/
    │   ├── manifest.webmanifest
    │   ├── sw.js               # Offline shell + same-origin runtime cache
    │   └── icons/
    └── src/
        ├── api.js
        ├── cognito.js
        └── pages/
```
