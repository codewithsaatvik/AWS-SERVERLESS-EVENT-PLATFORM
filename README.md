# Serverless Event Management Platform

[![CI](https://github.com/YOUR_ORG/event-platform/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)

A production-style, cloud-native backend on AWS for **event scheduling**, **capacity-safe registrations** and
**automated reminders / notifications**. Python 3.12, AWS SAM, API Gateway (HTTP API), Lambda, DynamoDB,
EventBridge (bus + Scheduler), SNS, S3 and CloudWatch.

**Highlights**

- **Overbooking is impossible.** A seat is claimed with a single DynamoDB `TransactWriteItems` call that
  conditionally inserts the registration *and* conditionally increments `confirmed_count` (`< capacity`).
- **No duplicate bookings.** One registration item per `(event, user)`; the insert is conditional on "no active
  registration". Cancelling frees the seat atomically and the user may re-register later.
- **Event-driven.** Every state change emits a structured EventBridge event; an async Lambda turns those into SNS
  notifications. A scheduled Lambda sends one reminder per attendee before an event starts (idempotent).
- **Least privilege.** Each Lambda has its own IAM policy limited to the exact DynamoDB / SNS / S3 / EventBridge
  actions it uses.
- **Tested.** 59 pytest tests against moto (94 % coverage), including stale-read race simulation, ruff lint and
  `sam validate --lint` in CI.

---

## Architecture

```mermaid
flowchart LR
    Client([Client / Frontend]) -->|HTTPS| APIGW[API Gateway<br/>HTTP API]

    subgraph Sync["Request / response path"]
      APIGW --> EvFn[Event Lambdas<br/>create · list · get · update · cancel]
      APIGW --> RegFn[Registration Lambdas<br/>register · cancel · list]
      APIGW --> ExpFn[Export Lambda]
    end

    EvFn <-->|conditional writes| DDB[(DynamoDB<br/>single table + 2 GSIs)]
    RegFn <-->|TransactWriteItems| DDB
    ExpFn -->|Query roster| DDB
    ExpFn -->|PutObject · SSE-S3| S3[(S3 exports bucket<br/>public access blocked)]

    EvFn -->|PutEvents| Bus{{EventBridge<br/>custom bus}}
    RegFn -->|PutEvents| Bus

    subgraph Async["Event-driven path"]
      Bus -->|rule: UserRegistered<br/>RegistrationCanceled<br/>EventCanceled| NotifFn[Notification Lambda]
      NotifFn -->|Publish| SNS[[SNS topic<br/>notifications]]
      Bus -. failed deliveries .-> DLQ[(SQS DLQ)]
      Sched[EventBridge Scheduler<br/>rate 15 min] --> RemFn[Reminder Lambda]
      RemFn -->|Query gsi1 + claim| DDB
      RemFn -->|Publish per attendee| SNS
    end

    NotifFn -->|Query registrants| DDB
    SNS --> Subs([Email / SQS / Lambda subscribers])
    CW[CloudWatch<br/>JSON logs · alarms] -.- APIGW & EvFn & RegFn & NotifFn & RemFn & DDB & DLQ
```

### Registration (seat claim) flow

```mermaid
sequenceDiagram
    participant C as Client
    participant L as Register Lambda
    participant D as DynamoDB
    participant B as EventBridge
    C->>L: POST /events/{id}/registrations
    L->>D: GetItem event + registration (friendly pre-checks)
    L->>D: TransactWriteItems
    Note over D: ① Put REG#user IF absent OR CANCELLED<br/>② Update event: confirmed_count += 1<br/>IF SCHEDULED AND confirmed_count < capacity AND start_time > now
    alt both conditions hold
        D-->>L: committed
        L->>B: PutEvents(UserRegistered)
        L-->>C: 201 Created
    else registration exists
        D-->>L: cancelled (reason 0)
        L-->>C: 409 DUPLICATE_REGISTRATION
    else full / closed
        D-->>L: cancelled (reason 1)
        L-->>C: 409 EVENT_FULL / EVENT_NOT_OPEN
    end
```

---

## DynamoDB data model

Single table `event-platform-<env>-events`, `PAY_PER_REQUEST`, SSE enabled (PITR + deletion protection in `prod`).

| Item | `pk` | `sk` | `gsi1pk` / `gsi1sk` | `gsi2pk` / `gsi2sk` | Key attributes |
|---|---|---|---|---|---|
| Event | `EVENT#<event_id>` | `METADATA` | `EVENTS` / `<start_time>#<event_id>` | – | `title, description, start_time, end_time, timezone, capacity, confirmed_count, status, reminder_sent_at` |
| Registration | `EVENT#<event_id>` | `REG#<user_id>` | – | `USER#<user_id>` / `EVENT#<event_id>` | `user_id, name, email, status, registered_at, cancelled_at` |

Both indexes use `ProjectionType: ALL`. Timestamps are stored as `YYYY-MM-DDTHH:MM:SSZ` strings, which sort
lexicographically in chronological order.

### Access patterns

| # | Access pattern | Operation | Key condition / guard |
|---|---|---|---|
| 1 | Create event | `PutItem` | `attribute_not_exists(pk)` |
| 2 | Get event (+ remaining seats) | `GetItem` (consistent) | `pk=EVENT#id, sk=METADATA` |
| 3 | List upcoming events (filter by status / window) | `Query gsi1` | `gsi1pk=EVENTS AND gsi1sk BETWEEN from AND to~` (+ status filter, paginated) |
| 4 | Update event | `UpdateItem` | `status = SCHEDULED AND confirmed_count <= :new_capacity` |
| 5 | Cancel event / mark completed | `UpdateItem` | `status = :expected` |
| 6 | **Register user (claim seat)** | `TransactWriteItems` | Put reg `IF absent OR CANCELLED`; Update event `IF SCHEDULED AND confirmed_count < capacity AND start_time > now` |
| 7 | **Cancel registration (release seat)** | `TransactWriteItems` | Update reg `IF status = CONFIRMED`; Update event `IF confirmed_count > 0` |
| 8 | Get one registration | `GetItem` | `pk=EVENT#id, sk=REG#user` |
| 9 | List registrations for an event (organizer) | `Query` | `pk=EVENT#id AND begins_with(sk, "REG#")` (+ status filter) |
| 10 | List events a user is registered for | `Query gsi2` → `BatchGetItem` | `gsi2pk=USER#user` then batch-get the event items |
| 11 | Find events due for a reminder | `Query gsi1` | `gsi1sk BETWEEN now AND now+window`, `status = SCHEDULED` |
| 12 | Claim reminder (idempotency) | `UpdateItem` | `attribute_not_exists(reminder_sent_at)` |
| 13 | Export roster | access pattern 9 → `S3 PutObject` | – |

**Design notes**

- `gsi2sk` deliberately holds only the event id (not the start time) so rescheduling an event never leaves
  stale index keys on registrations; item #10 fetches fresh event details with `BatchGetItem`.
- Lowering `capacity` below `confirmed_count` is refused with **409** (details include the current count) both in
  the service pre-check *and* atomically in the update condition. There is no waitlist: organizers must cancel
  registrations first, which keeps the model simple and unambiguous.
- `gsi1` uses one partition key (`EVENTS`). That is fine up to many thousands of events and keeps "list upcoming"
  a single cheap query. For very large catalogs, shard it (e.g. `EVENTS#<yyyy-mm>`) and fan out queries.

---

## Domain events (EventBridge)

Bus `event-platform-<env>`, source `eventplatform.events`. Each `detail` carries `schema_version`, `environment`,
`occurred_at` plus the payload below.

| `detail-type` | Emitted when | Consumers |
|---|---|---|
| `EventCreated` | event created | *(extension point)* |
| `UserRegistered` | seat claimed | notification Lambda → confirmation |
| `RegistrationCanceled` | seat released | notification Lambda → cancellation notice |
| `EventCanceled` | event cancelled | notification Lambda → notice to every confirmed attendee |

The rule retries failed Lambda invocations (3 attempts / 1 h) and then parks events in an SQS dead-letter queue
that has a CloudWatch alarm.

## SNS messages

One SNS message per recipient, with plain-text body and these message attributes so subscribers can use
[filter policies](https://docs.aws.amazon.com/sns/latest/dg/sns-message-filtering.html):
`notification_type` (`REGISTRATION_CONFIRMED | REGISTRATION_CANCELLED | EVENT_CANCELLED | EVENT_REMINDER`),
`event_id`, `user_id`, `recipient_email`.

> SNS email subscriptions are *topic-wide*. To email individual attendees, subscribe a Lambda/SQS consumer that
> forwards to Amazon SES using `recipient_email`, or give each recipient a filtered subscription.

---

## API reference

Base URL is the `ApiUrl` stack output. All bodies are JSON; errors look like
`{"error": {"code": "...", "message": "...", "request_id": "...", "details": {...}}}`.

| Method & path | Purpose | Success |
|---|---|---|
| `POST /events` | Create an event | 201 |
| `GET /events?status=&from=&to=&limit=&next_token=` | List upcoming events (default `status=SCHEDULED`, `from=now`; `status=ALL` disables the filter) | 200 |
| `GET /events/{event_id}` | Event details incl. `remaining_seats` | 200 |
| `PATCH /events/{event_id}` | Update fields, or `{"status":"COMPLETED"}` / `{"status":"CANCELLED"}` | 200 |
| `DELETE /events/{event_id}` | Cancel event | 200 |
| `POST /events/{event_id}/registrations` | Register `{user_id, name, email}` | 201 |
| `DELETE /events/{event_id}/registrations/{user_id}` | Cancel a registration | 200 |
| `GET /events/{event_id}/registrations?status=&limit=&next_token=` | Organizer roster | 200 |
| `GET /users/{user_id}/registrations?status=` | Events a user registered for | 200 |
| `POST /events/{event_id}/exports` | Export roster to S3 `{format: csv\|json, include_cancelled}` | 201 |

| Status | Meaning (error `code`) |
|---|---|
| 400 | `VALIDATION_ERROR` – bad JSON, field rules, `end_time <= start_time`, bad `next_token` |
| 404 | `NOT_FOUND` – unknown event or registration |
| 409 | `EVENT_FULL`, `DUPLICATE_REGISTRATION`, `EVENT_NOT_OPEN`, `CONFLICT` (e.g. capacity below confirmed count) |
| 500 | `INTERNAL_ERROR`, `CONFIGURATION_ERROR` – details are logged, never returned |

### `curl` examples

```bash
API=$(aws cloudformation describe-stacks --stack-name event-platform-dev \
  --query "Stacks[0].Outputs[?OutputKey=='ApiUrl'].OutputValue" --output text)

# 1. Create an event (start_time must be ISO-8601 UTC and in the future)
EVENT_ID=$(curl -s -X POST "$API/events" -H 'Content-Type: application/json' -d '{
  "title": "Serverless Meetup",
  "description": "Talks, demos and pizza",
  "start_time": "2027-03-20T10:00:00Z",
  "end_time": "2027-03-20T13:00:00Z",
  "timezone": "Asia/Kolkata",
  "capacity": 50
}' | jq -r .event_id)

# 2. Event details and remaining seats
curl -s "$API/events/$EVENT_ID" | jq

# 3. List upcoming events (paginated)
curl -s "$API/events?limit=10" | jq
curl -s "$API/events?limit=10&next_token=<token from previous page>" | jq

# 4. Register / duplicate / full -> 201 / 409 / 409
curl -s -X POST "$API/events/$EVENT_ID/registrations" -H 'Content-Type: application/json' \
  -d '{"user_id":"user-123","name":"Asha Verma","email":"asha@example.com"}' | jq

# 5. Cancel the registration (frees the seat)
curl -s -X DELETE "$API/events/$EVENT_ID/registrations/user-123" | jq

# 6. Organizer: roster, and events for one user
curl -s "$API/events/$EVENT_ID/registrations?status=CONFIRMED" | jq
curl -s "$API/users/user-123/registrations" | jq

# 7. Raise capacity, or cancel the whole event
curl -s -X PATCH  "$API/events/$EVENT_ID" -H 'Content-Type: application/json' -d '{"capacity": 75}' | jq
curl -s -X DELETE "$API/events/$EVENT_ID" | jq

# 8. Export the attendee roster to S3 (returns bucket, key and a 15-minute presigned URL)
curl -s -X POST "$API/events/$EVENT_ID/exports" -H 'Content-Type: application/json' \
  -d '{"format":"csv"}' | jq
```

The export Lambda can also be invoked asynchronously (e.g. from a Step Functions workflow or a script):

```bash
aws lambda invoke --function-name event-platform-dev-export-roster \
  --cli-binary-format raw-in-base64-out \
  --payload "{\"event_id\":\"$EVENT_ID\",\"format\":\"json\"}" out.json && cat out.json   # contains the S3 key
```

---

## Project layout

```
.
├── template.yaml                 # SAM: API, Lambdas, DynamoDB, EventBridge, SNS, S3, alarms, outputs
├── samconfig.toml                # example dev / prod deploy config
├── pyproject.toml                # pytest + ruff configuration
├── requirements-dev.txt
├── src/
│   ├── requirements.txt          # runtime deps (none: boto3 ships with the runtime)
│   ├── common/                   # config, logging (JSON), exceptions, http helpers, pagination, AWS clients
│   ├── models/                   # entities, key builders, input validation
│   ├── repositories/             # all DynamoDB access (conditional writes + transactions)
│   ├── services/                 # business rules, event publishing, notifications, reminders, export
│   └── handlers/                 # thin Lambda entry points + dependency wiring
├── tests/                        # pytest + moto
├── events/                       # sample payloads for `sam local invoke`
└── .github/workflows/ci.yml
```

Layering: `handlers → services → repositories → DynamoDB`. Handlers only parse HTTP and map exceptions;
services own business rules; repositories are the only code that knows the table layout.

## Local development & testing

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt

ruff check . && ruff format --check .     # lint
pytest --cov=src                          # 59 tests, no AWS account needed (moto)
sam validate --lint --region us-east-1    # template validation
sam build                                 # package Lambdas
```

### `sam local invoke` (needs Docker)

Local invocations talk to **real AWS resources** (a deployed `dev` stack), so deploy first and copy the stack
outputs into `events/env.json`, then replace `REPLACE_WITH_EVENT_ID` in the sample payloads.

```bash
sam build
sam local invoke CreateEventFunction -e events/api-create-event.json --env-vars events/env.json
sam local invoke RegisterFunction    -e events/api-register.json     --env-vars events/env.json
sam local invoke ProcessNotificationFunction -e events/eventbridge-user-registered.json --env-vars events/env.json
sam local invoke SendRemindersFunction       -e events/scheduler-send-reminders.json   --env-vars events/env.json
sam local invoke ExportRosterFunction        -e events/direct-export-roster.json       --env-vars events/env.json
sam local start-api --env-vars events/env.json      # serve the whole API on http://127.0.0.1:3000
```

Tip: keep personal values in `events/env.local.json` (git-ignored).

## Deploy

```bash
# prerequisites: AWS CLI configured, SAM CLI, Python 3.12
sam build
sam deploy --guided                  # first time; saves choices to samconfig.toml
sam deploy                           # later: uses [default] (dev)
sam deploy --config-env prod         # production profile

# optional: receive notifications / alarms by email (confirm the SNS subscription emails)
sam deploy --parameter-overrides Environment=dev NotificationEmail=me@example.com AlarmEmail=ops@example.com
```

Stack parameters: `Environment` (`dev|prod`), `AppName`, `LogLevel`, `LogRetentionDays`,
`ReminderWindowHours` (default 24), `ReminderSchedule` (default `rate(15 minutes)`), `NotificationEmail`,
`AlarmEmail`. Outputs: `ApiUrl`, `EventsTableName`, `ExportBucketName`, `EventBusName`, `NotificationTopicArn`,
`AlarmTopicArn`, `NotificationDLQUrl`.

## Observability

- **Logs** – every Lambda writes single-line JSON (`timestamp, level, message, request_id, route, event_id, …`)
  to its own log group with configurable retention. Query with CloudWatch Logs Insights, e.g.
  `fields @timestamp, message, event_id | filter level = "WARNING" | sort @timestamp desc`.
- **Alarms** (→ `AlarmTopic`) – API 5xx, errors on register / reminders / notifications, DLQ depth, DynamoDB
  throttling. X-Ray active tracing is enabled on all functions.
- **API access logs** go to a dedicated log group.

## Security notes

- **Authentication is intentionally not included** so the platform stays easy to try. Before exposing it, attach a
  JWT authorizer (Cognito / any OIDC IdP) to the `HttpApi` and derive `user_id` from the token claims instead of the
  request body; restrict organizer routes (`PATCH/DELETE /events…`, roster list, export) to an organizer group.
- CORS currently allows `*`; restrict `AllowOrigins` for production.
- S3: all public access blocked, SSE-S3, TLS-only bucket policy, 30-day lifecycle on exports; presigned URLs expire
  after 15 minutes. CSV exports neutralise spreadsheet formula injection.
- Rosters contain personal data (names, emails). Decide on a retention policy that matches your regulations.

## Known trade-offs

- **At-least-once events.** The domain event is published *after* the DynamoDB commit and failures are logged, not
  raised. For guaranteed delivery add a transactional outbox item written in the same transaction plus a DynamoDB
  Streams → EventBridge Pipe forwarder.
- **Reminders** are at-least-once: an event is claimed with a conditional write before sending and the claim is
  released if publishing fails, so a retry may re-send to attendees who were already messaged in the failed run.
  Rescheduling an event clears the claim so a new reminder is sent for the new time.
- No waitlist (see data-model notes) and one reminder per event (window = `ReminderWindowHours`).
- Moto is single-process, so the tests simulate the race that matters (a stale read followed by a conditional write
  on the event row) instead of true multi-threaded contention; DynamoDB itself guarantees the atomicity.

## Cost & cleanup

Everything is pay-per-use, so an idle `dev` stack costs very little: Lambda, API Gateway and DynamoDB on-demand
bill per request; SNS, EventBridge and SQS usage here is tiny. The always-on items are the **Scheduler
invocation every 15 minutes (~2,900 Lambda runs/month)**, **CloudWatch Logs storage** (retention is capped by
`LogRetentionDays`) and DynamoDB/S3 storage. Check current pricing pages and use AWS Budgets for a safety net.
To cut cost further: lengthen `ReminderSchedule` (e.g. `rate(1 hour)`), lower `LogRetentionDays`, or pause the
schedule by setting `State: DISABLED` in `template.yaml`.

```bash
# remove exported rosters first (the bucket must be empty), then delete the stack
BUCKET=$(aws cloudformation describe-stacks --stack-name event-platform-dev \
  --query "Stacks[0].Outputs[?OutputKey=='ExportBucketName'].OutputValue" --output text)
aws s3 rm "s3://$BUCKET" --recursive
sam delete --stack-name event-platform-dev
```

`prod` enables DynamoDB deletion protection and PITR: disable deletion protection
(`aws dynamodb update-table --table-name event-platform-prod-events --no-deletion-protection-enabled`) before
deleting that stack. CloudWatch log groups are part of the stack and are removed with it.

## License

MIT – add your own `LICENSE` file before publishing.
