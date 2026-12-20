# BloodChain

[Live application](https://bloodchain-gules.vercel.app) · [Demo video](YOUTUBE_URL)

BloodChain is a prototype for coordinating blood inventory and cold-chain transfers between blood banks and hospitals, built for WeMakeDevs × AWS Winter Hacks.

Winter fog can delay a blood shipment beyond the time its insulated container can maintain the required temperature. Diverting it to a nearby blood bank may preserve the unit, but the receiving hospital still needs a replacement. BloodChain coordinates both decisions while preventing competing requests from claiming the same stock.

The inventory, requests and transport telemetry are simulated. The reservation engine and custody workflows run on AWS.

## Demo

The application models four blood banks, eight blood units and three initial requests.

1. **Inventory matching.** Select **Reset Demo**, followed by **Run Sweep Now**, to see how pending requests are matched with available units.
2. **Concurrent reservations.** Select **Simulate Hospital Race (O-)** to submit two competing claims for unit 102. The successful request retains the unit, and the other is reassigned to unit 103.
3. **Weather disruption.** Select **Seal & Dispatch** on `UNIT-PRBC-101`, then inject a **+75m Fog Delay** while it is in transit. The shipment is diverted to Metro Hub, and unit 105 is reserved for the original request.
4. **Compromised shipment.** Dispatch `UNIT-PLT-201` and select **Break Tamper Seal**. BloodChain quarantines the shipment and escalates the request when no eligible replacement is available.

The custody history and workflow execution links are available in **AWS Proof Feed**. The hosted demo uses a shared inventory, which is reinitialized when a visitor resets the application.

## Architecture

```mermaid
flowchart LR
    UI[React control tower] --> Gateway[API Gateway HTTP API]
    Gateway --> API[API Lambda]
    Timer[EventBridge] -->|Every 5 minutes| Sweep[Sweeper Lambda]
    Sweep --> DB[(DynamoDB)]
    API --> DB
    API -->|Dispatch| SF[Step Functions Standard]
    SF --> Worker[Custody Lambda]
    Worker --> DB
```

### Inventory and reservations

An EventBridge rule invokes the inventory sweeper every five minutes. The same matching logic is available through the API. Requests are processed by urgency, blood-group compatibility, expiry and estimated remaining shelf life on arrival. The sweeper also releases expired reservations.

DynamoDB conditional transactions enforce exclusive reservations. The hospital race issues two concurrent claims against the same version of a unit. One succeeds and the other receives a conflict (`409`), triggering a new reservation against available stock.

### Cold-chain monitoring

The thermal model uses Newton's law of cooling to estimate temperature changes inside an insulated container. It calculates the time remaining within the configured temperature range (2–6°C for packed red blood cells and 20–24°C for platelets).

A Step Functions Standard workflow compares the remaining thermal window and shelf life with the estimated travel time, allowing a ten-minute thermal safety buffer. When a transfer fails these checks, it looks for a reachable bank and attempts to reserve a replacement before the diverted unit arrives.

A broken seal or an unsafe temperature triggers quarantine. The request is escalated when no eligible backup can be found.

### Custody records

The application maintains three DynamoDB tables.

| Table | Contents |
|---|---|
| `bloodchain-units` | Inventory, reservations and current transport state |
| `bloodchain-requests` | Hospital requests and their original and replacement assignments |
| `bloodchain-custody-events` | Custody history, decisions and execution references |

The backup reservation and request reassignment are committed in the same transaction. A per-unit SHA-256 hash chain links custody records, with each new record and its corresponding unit state persisted atomically.

## Local setup and deployment

The frontend is built with React, TypeScript, Vite and Tailwind CSS. The backend uses Python 3.12 and boto3, with infrastructure defined using AWS SAM.

**Prerequisites**

- Python 3.12
- Node.js 22.12 or later
- AWS CLI v2 and AWS SAM CLI
- A configured AWS profile with deployment permissions

The following commands use PowerShell and assume you are in the repository root.

### 1. Deploy the backend

Run the local unit tests before deploying. They cover thermal calculations, matching, transaction conflicts, failover and the workflow definition.

```powershell
python -m unittest backend/tests/test_core.py
```

Deploy the [SAM template](backend/template.yaml) to a demo AWS account. The API exposes unauthenticated write operations for the simulated environment.

```powershell
$env:AWS_PROFILE = 'bloodchain'
$env:AWS_DEFAULT_REGION = 'ap-south-1'
aws sts get-caller-identity
Push-Location backend
sam validate
sam build
sam deploy --guided
Pop-Location
```

Replace the profile name with your configured AWS profile. Use the stack name `bloodchain` and copy the `ApiUrl` output after deployment.

### 2. Start the frontend

```powershell
Push-Location frontend
npm.cmd ci
$api = Read-Host 'Paste ApiUrl without a trailing slash'
Set-Content .env "VITE_API_URL=$api" -Encoding ascii
npm.cmd run build
npm.cmd run preview -- --host 127.0.0.1
```

Open [http://127.0.0.1:4173](http://127.0.0.1:4173) and select **Reset Demo** to initialize the inventory. The production build in `frontend/dist/` can also be deployed to a static hosting service such as AWS Amplify Hosting.

### 3. Clean up

Stop the preview with Ctrl+C and run `sam delete --stack-name bloodchain --region ap-south-1` using the deployment profile. This removes the demo stack and its data. Remove any separately hosted frontend as well.

## Scope

BloodChain models inventory coordination and transport decisions using synthetic data. The thermal assumptions and simplified blood-group compatibility rules are illustrative, including an exact-match requirement for platelet replacements. Clinical validation, real sensor integration and access controls would be required for use in a healthcare environment.

## AI tool disclosure

We used OpenAI Codex and Google Antigravity to assist with planning, implementation, testing and documentation.
