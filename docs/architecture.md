# Architecture

## Data flow

```mermaid
flowchart LR
    subgraph bedside["Bedside / device gateway"]
        SIM["Simulator<br/><small>pseudonymises MRN → PT-xxxx<br/>stamps ingest_ts</small>"]
    end

    subgraph kafka["Apache Kafka (KRaft)"]
        RAW[["vitals.raw<br/>6 partitions · key = patient"]]
        PAT[["ward.patients<br/>compacted"]]
        ENR[["vitals.enriched<br/>6 partitions"]]
        ALR[["vitals.alerts<br/>3 partitions"]]
        DLQ[["vitals.dlq"]]
    end

    subgraph proc["Stream processor (consumer group, scalable)"]
        direction TB
        V[validate] --> W[per-patient state<br/>60 s + 5 min windows<br/>learned baseline]
        W --> F[NEWS2 + 89 features]
        F --> M[micro-batch model scoring]
        M --> DET[detectors]
        DET --> AM[alert state machine<br/>persistence · hysteresis · cooldown]
    end

    SIM --> RAW
    SIM --> PAT
    RAW --> V
    V -. invalid .-> DLQ
    AM --> ALR
    F --> ENR

    RAW --> SINK[Storage sink<br/>own consumer group]
    ALR --> SINK
    PAT --> SINK
    SINK --> DB[("MongoDB<br/>vitals: time-series + TTL<br/>alerts · episodes · audit")]

    ENR --> DASH[Dashboard<br/>FastAPI + WebSocket]
    ALR --> DASH
    PAT --> DASH
    DB --> DASH
    DASH <--> NURSE((Nurse))
```

Every arrow between components is a Kafka topic. No service calls another service
directly, so each one can be restarted, upgraded or scaled on its own.

## Topics

| Topic | Key | Partitions | Retention | Producer → consumers |
|---|---|---:|---|---|
| `vitals.raw` | patient pseudonym | 6 | 24 h | gateway → processor, sink |
| `vitals.enriched` | patient pseudonym | 6 | 24 h | processor → dashboard |
| `vitals.alerts` | patient pseudonym | 3 | 7 days | processor → sink, dashboard |
| `vitals.dlq` | original key | 1 | 7 days | processor → (humans / tooling) |
| `ward.patients` | patient pseudonym | 1 | compacted | gateway → sink, dashboard |

**Why key by patient?** Kafka only guarantees order *within a partition*. Keying by patient
puts all of a patient's readings on one partition, in order, consumed by exactly one
processor instance. That is what makes per-patient state (windows, baseline, alert episodes)
correct without any locking or coordination between processors.

**Why a separate alerts topic?** Alerts have different consumers (dashboard, storage,
potentially a paging system), a different retention requirement (kept for audit), and a
different volume (a few per hour instead of thousands per minute). Consumers that only care
about alerts never have to read the firehose.

## Stream processing

### Time

Readings carry **event time** (`ts`, stamped by the monitor) and **ingest time**
(`ingest_ts`, stamped by the gateway). Windows and NEWS2 use event time, so a backlog that
is replayed after an outage produces exactly the same results as live processing.
Latency is measured from ingest time.

Per-patient guard (`PatientState.accept`):

* sequence number already seen → **duplicate** (Kafka redelivery after a crash) → dropped
* timestamp older than the newest processed → **late / out-of-order** → dropped and counted

### Windows

`SlidingWindow` keeps the last *span* seconds of one signal and maintains running sums, so
mean, standard deviation and least-squares slope are O(1) per reading; min, max and the
largest sample-to-sample jump use monotonic deques (O(1) amortised); the median is cached.
To avoid floating-point drift over millions of add/remove operations, values are stored
relative to a reference point and the sums are rebuilt every 4096 operations.

| Window | Span | Used for |
|---|---|---|
| short | 60 s | "what is happening now": rule checks, NEWS2, SQI |
| long | 5 min | trends (slope), temperature rules, baseline confirmation |

### State

Per patient: 2 windows × 7 signals (HR, SpO2, RR, SBP, DBP, temperature, shock index), a
learned baseline per signal (time-aware EWMA, τ = 2 h, with *gated* updates so that a
deteriorating patient does not become the new normal), a missing-data window, and the
alert episodes. Measured with `tracemalloc`: about 100 KB per patient once the windows are
full → a 1 000-bed hospital needs ~100 MB of processor memory, spread across the replicas.

### Signal quality

A jump between two consecutive samples that physiology cannot produce (e.g. SpO2 −6 % in
5 s, temperature −0.6 °C in 5 s) marks the signal **untrusted** for as long as the jump is
inside the window. Untrusted signals are not scored by rules or NEWS2. This one idea removes
almost all probe-off / motion false alarms (see the evaluation).

### Detection and alerting

See the docstrings in `processing/detectors.py` and `processing/alerting.py`. Detectors are
stateless and return *findings*; the alert manager turns findings into alerts with
persistence (`raise_after`), hysteresis (`clear_after`), escalation and cooldown. Emergencies
(severity *high*) break through the cooldown.

### Micro-batching

The processor polls up to 1 000 messages, updates state reading by reading, then scores the
whole batch with **one** model call. Tree-model inference costs roughly the same for one row
as for hundreds, so batching keeps the model off the critical path.

## Delivery guarantees and failure modes

Producers use `acks=all` and idempotence. Consumers commit offsets only **after** a batch is
fully handled → **at-least-once**. Duplicates are neutralised downstream (sequence-number
de-duplication in the processor, `alert_id` upserts in the sink), giving effectively-once
results.

| Failure | What happens |
|---|---|
| Processor crashes | Group rebalances; another instance (or the restarted one) resumes from the last committed offset. Uncommitted readings are replayed and de-duplicated. Windows refill within 60 s / 5 min; baselines re-learn (warm-up 2 min). |
| MongoDB down | Sink stops committing and retries. Alerting is unaffected (separate consumer group). Sink catches up from Kafka when MongoDB returns (24 h retention buffer). |
| Dashboard down | Nothing upstream notices. On restart it rebuilds patient list from the compacted `ward.patients` topic. |
| Malformed message | Sent to `vitals.dlq` with the error, source partition and offset. Never crashes the processor, never stored. |
| Broker restart | librdkafka reconnects; idempotent producer avoids duplicates on retry. |

## Storage model (MongoDB)

| Collection | Shape | Indexes / TTL |
|---|---|---|
| `vitals` | **time-series** collection, `timeField=t`, `metaField=meta{patient_id, ward, bed}`, granularity *seconds* | `(meta.patient_id, t)`; `expireAfterSeconds` = 30 days |
| `alerts` | one document per alert transition, `_id = alert_id` | `(episode_id)`, `(patient_id, ts)`; TTL 365 days |
| `episodes` | one document per alert episode with current status, severity, acknowledgement | `(status, last_ts)`, `(patient_id, last_ts)`; TTL 365 days |
| `patients` | pseudonymous metadata (bed, age band, condition, baselines) | `_id = patient pseudonym` |
| `audit` | who acknowledged what, when, with what note | `(ts)` |

**Why a document store, and why time-series collections?** Readings are append-only,
written in high volume, read by *patient and time range*, and their shape varies (missing
signals, devices with different sensors). Time-series collections store each patient's
readings in compressed internal buckets, so a day of 5-second data is a few dozen bucket
documents rather than 17 280 rows, and range queries touch only the relevant buckets.
Trend charts use an aggregation pipeline (`$dateTrunc` + `$avg`) to down-sample inside the
database instead of shipping thousands of points to the browser.

## Scaling

* **Processors**: add replicas to the consumer group (`docker compose up --scale processor=3`);
  parallelism is bounded by the 6 partitions of `vitals.raw` (raise partitions for more).
* **Throughput**: one processor handles ~3 450 readings/s with all six detectors running
  (289 µs per reading, measured by `vitalwatch evaluate`) - that is ~17 000 beds at one
  reading every 5 s. Live, an alert reaches a consumer 25 ms (p50) / 54 ms (p95) after the
  triggering reading was published (`vitalwatch bench --bus memory`).
* **Storage**: time-series collections shard on `meta.patient_id`.
