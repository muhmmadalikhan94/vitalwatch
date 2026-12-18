<div align="center">

# VitalWatch

**A real-time patient monitoring system with stream processing, anomaly detection and NoSQL storage**

![python](https://img.shields.io/badge/python-3.11%2B-3776ab)
![kafka](https://img.shields.io/badge/Apache%20Kafka-KRaft-231f20)
![mongodb](https://img.shields.io/badge/MongoDB-time--series-47a248)
![tests](https://img.shields.io/badge/tests-pytest-0a9edc)
![license](https://img.shields.io/badge/license-MIT-lightgrey)

![VitalWatch central station](docs/images/dashboard.png)

</div>

VitalWatch streams vital signs (heart rate, SpO₂, respiratory rate, blood pressure,
temperature) for a whole ward through Apache Kafka, detects deterioration with **event-time
sliding windows**, **per-patient state** and a **trained model**, raises explained alerts on a
**separate topic**, stores every reading and alert in **MongoDB time-series collections**, and
shows everything on a live **ward dashboard**. It then measures what clinicians care about:
**how late** alerts are, **how many are false**, and **how many real events are missed**.

> The core problem is alarm fatigue: 72-99 % of bedside monitor alarms are false or
> non-actionable, so staff stop listening. VitalWatch's goal was to cut that burden by orders
> of magnitude **without** missing deterioration.

## Results at a glance

Held-out test ward: **48 patients × 24 h**, 829 440 readings, **153 clinical events**, ~6 000 sensor
artefacts and non-actionable episodes - a cohort never used for training or tuning.

| Detector | Events caught | False alarms / patient-day | Median delay |
|---|---:|---:|---:|
| Bedside thresholds (status quo) | 100 % | 116.9 | 2.9 min |
| Windowed rules + signal-quality gate | 99.3 % | 14.4 | 4.3 min |
| Patient-specific baseline | 98.0 % | 10.3 | 5.2 min |
| Isolation Forest (unsupervised) | 98.0 % | 16.1 | 5.4 min |
| Gradient-boosted model | 99.3 % | 0.02 | 3.2 min |
| **Hybrid - rules + model + NEWS2 safety net (deployed)** | **100 %** | **0.61** | **3.1 min** |

* **−99.5 % false alarms** versus bedside thresholds, **every event still detected**, median delay
  only 10 s longer.
* 24 of the hybrid's 29 false alarms come from the NEWS2 ≥ 7 emergency net, which by design the
  model can never veto - the price of a guarantee, paid knowingly.
* Alerts reach a consumer **25 ms (p50) / 54 ms (p95)** after the triggering reading is published;
  one processor core handles ~3 450 readings/s with all six detectors running.

![Detector comparison](docs/figures/detector_comparison.png)

![One septic patient: 292 bedside alarms vs 14 from the hybrid](docs/figures/timeline.png)

Full tables, per-event-type results and the false-alarm breakdown: [`docs/evaluation.md`](docs/evaluation.md).

## Quick start

### 1 - One command, no Docker (in-memory Kafka + MongoDB)

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -e ".[all]"
vitalwatch demo --open
```

The dashboard opens at <http://localhost:8000> with 24 simulated patients at 10× speed. Every
component is the real code - the demo only swaps Kafka and MongoDB for in-memory
implementations of the same interfaces (a partitioned log with consumer-group offsets and a
document store).

**On Windows**, double-click `start.bat` (or run it from a terminal) instead. The first run finds
Python 3.11+, creates `.venv` and installs the project; later runs start the demo straight away.
If port 8000 is taken, the dashboard moves to the next free port (8001, 8002, ...) and the script
says which. Extra arguments go to `vitalwatch demo`, e.g. `start.bat --patients 40 --port 8100`.

### 2 - The full stack (Kafka, MongoDB, Kafka UI, four services)

```bash
docker compose up --build       # Windows: start.bat docker
```

| URL | What | Port variable |
|---|---|---|
| <http://localhost:8000> | ward dashboard | `DASHBOARD_PORT` |
| <http://localhost:8080> | Kafka UI - topics, partitions, consumer lag, live messages | `KAFKA_UI_PORT` |
| `mongodb://localhost:27017` | MongoDB (`vitalwatch` database) | `MONGO_PORT` |
| `localhost:29092` | Kafka, for clients outside Docker | `KAFKA_PORT` |

If a port is already in use on your machine, move it with its variable, in the shell or in
`.env` (e.g. `DASHBOARD_PORT=8001 docker compose up --build`). `start.bat docker` uses
`DASHBOARD_PORT` from `.env` when it is set, otherwise picks a free port itself, and checks that
Docker Desktop is running first. Every service, Kafka and MongoDB included, restarts with
Docker, so the stack comes back on its own after a reboot.

Scale the stream processor horizontally - Kafka rebalances patients across replicas:

```bash
docker compose up --scale processor=3
```

### 3 - Reproduce the results

```bash
pytest                          # unit + end-to-end tests
vitalwatch train                # training data, models, thresholds, model card (~13 min)
vitalwatch evaluate             # held-out test ward -> docs/evaluation.md + figures (~10 min)
vitalwatch bench --bus memory   # live end-to-end latency (or --bus kafka against the stack)
```

Everything is seeded, so the same commands regenerate the same cohorts, model and tables.

## Architecture

![Architecture](docs/figures/architecture.svg)

| Topic | Key | Purpose |
|---|---|---|
| `vitals.raw` | patient | readings from the bedside gateway (6 partitions) |
| `vitals.alerts` | patient | **alert transitions only** - raised / escalated / resolved, with reasons |
| `vitals.enriched` | patient | readings + NEWS2 + model risk, for the dashboard |
| `vitals.dlq` | - | malformed or physiologically impossible messages |
| `ward.patients` | patient | pseudonymous patient metadata, log-compacted |

Keying by patient puts each patient's readings in order on one partition, consumed by one
processor - per-patient windows, baselines and alert episodes need no locking, and the
processor scales out by adding consumers. Details, delivery guarantees and failure modes:
[`docs/architecture.md`](docs/architecture.md).

## The dashboard

| Patient panel: NEWS2, values against the patient's usual, trends with alert episodes | Evaluation page: the test-ward results, live in the app |
|---|---|
| ![Patient panel](docs/images/patient.png) | ![Evaluation page](docs/images/evaluation.png) |

![Beds and alerts page: one card per bed, the alert list with reasons and Acknowledge buttons](docs/images/beds.png)

The globe on the overview is the ward: every bed is an island, each bright hexagon is one NEWS2 point, and the
bed's marker turns amber or rose while it has a medium or high alert. Click a bed to open that patient.

Visual style inspired by the [Dataviz dashboard template](https://dribbble.com/shots/26462535-Dataviz-dashboard-template-for-FIGMA) by Alien pixels.

## How it works

| Stage | What happens | Code |
|---|---|---|
| **Simulate** | 24-48 patients with personal baselines (COPD patients on SpO₂ scale 2), 8 kinds of clinical deterioration with realistic onsets, and 7 kinds of artefact - including the hard ones: slow low-perfusion SpO₂ drift and real-but-harmless exertion. Ground truth never goes on the wire. | [`simulator/`](src/vitalwatch/simulator) |
| **Replay** | Stream recorded / public data from CSV through the same pipeline | [`replay_service.py`](src/vitalwatch/services/replay_service.py) |
| **Window** | 60 s and 5 min event-time windows per signal, O(1) mean/SD/slope, monotonic-deque min/max/jump | [`windows.py`](src/vitalwatch/processing/windows.py) |
| **State** | Per-patient learned baseline (gated EWMA), de-duplication, late-data handling | [`state.py`](src/vitalwatch/processing/state.py) |
| **Quality** | Physiologically impossible jumps mark a signal untrusted; NEWS2 on window medians | [`quality.py`](src/vitalwatch/processing/quality.py), [`news2.py`](src/vitalwatch/processing/news2.py) |
| **Detect** | 6 detectors from bedside thresholds to a hybrid of clinical rules + gradient-boosted model + NEWS2 ≥ 7 safety net | [`detectors.py`](src/vitalwatch/processing/detectors.py) |
| **Alert** | Debounce, hysteresis, escalation, cooldown (emergencies break through) → `vitals.alerts` | [`alerting.py`](src/vitalwatch/processing/alerting.py) |
| **Learn** | 89 streaming features, cohort-split training, event-level threshold selection, model card | [`ml/`](src/vitalwatch/ml), [`MODEL_CARD.md`](models/MODEL_CARD.md) |
| **Store** | MongoDB time-series vitals with TTL, idempotent alert upserts, episodes, audit trail | [`mongo.py`](src/vitalwatch/storage/mongo.py) |
| **Show** | Central-station dashboard: live tiles, alert feed, trends, acknowledgements, KPIs | [`dashboard/`](src/vitalwatch/dashboard) |
| **Measure** | Event-level recall, false alarms per patient-day, detection delay, live latency | [`evaluation/`](src/vitalwatch/evaluation) |

## Documentation

* 📄 **[Project report](docs/report.md)** ([PDF](docs/VitalWatch_Report.pdf)) - design, evaluation, privacy and ethics
* 📊 [Evaluation results](docs/evaluation.md) - every table and figure, generated by `vitalwatch evaluate`
* 🏗️ [Architecture](docs/architecture.md) - topics, state, delivery guarantees, failure modes, storage model
* 🔒 [Privacy and ethics](docs/privacy-and-ethics.md)
* 🧠 [Model card](models/MODEL_CARD.md)

## Privacy and ethics, in short

Real identifiers never enter the stream (HMAC pseudonyms at the gateway); messages carry only
what alerting needs; raw vitals expire after 30 days; demographics are deliberately excluded
from the model; every acknowledgement is audited; and a NEWS2 ≥ 7 emergency can never be
silenced by the model. The model has only ever seen simulated patients, pulse oximetry is
known to be biased by skin pigmentation, and **this is not a medical device** - all of which
is discussed in [§9 of the report](docs/report.md#9-privacy-and-ethics).

## License

MIT - see [LICENSE](LICENSE). Not for clinical use.
