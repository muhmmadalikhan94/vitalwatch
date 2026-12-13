<div class="title" markdown="1">

# VitalWatch

**A Real-Time Patient Monitoring System with Stream Processing, Anomaly Detection and NoSQL Storage**

Project report · Muhammad Ali Khan · December 2026

Code: <https://github.com/muhmmadalikhan94/vitalwatch>

</div>

## Abstract

Bedside monitors measure vital signs continuously, but default threshold alarms are mostly
false, and staff learn to ignore them. VitalWatch is an end-to-end streaming system that
monitors a whole ward: a gateway publishes pseudonymised readings to Apache Kafka; a
horizontally scalable stream processor keeps per-patient state - 60-second and 5-minute
event-time windows, a learned personal baseline and an alert state machine - and combines
clinical rules, a signal-quality check, windowed NEWS2 and a gradient-boosted model to raise
explained alerts on a dedicated topic; a sink stores every reading and alert in MongoDB
time-series collections; and a live dashboard shows the ward to nurses. On a held-out simulated
ward of 48 patients over 24 hours, with 153 clinical events and almost 6 000 sensor artefacts
and non-actionable episodes, the deployed hybrid detector caught **every event**, reduced false
alarms from **116.9 to 0.61 per patient-day (−99.5 %)** compared with bedside thresholds, with a
median detection delay of **3.1 minutes** from physiological onset, and delivered alerts
**25 ms** (median) after the triggering reading was published. The report also discusses the
privacy obligations and ethical risks of continuous monitoring - from pseudonymisation and
retention to alarm fatigue, automation bias and pulse-oximeter bias - and is explicit about
what simulated data can and cannot show.

**Contents:** 1 Introduction · 2 Background · 3 Architecture · 4 Data · 5 Stream processing and
anomaly detection · 6 Storage · 7 Dashboard · 8 Evaluation · 9 Privacy and ethics ·
10 Limitations · 11 Future work · 12 Conclusion · References · Appendices

## 1. Introduction

Patients on general wards rarely deteriorate without warning. Heart rate climbs, breathing
quickens and blood pressure sags for minutes to hours before a cardiac arrest or an ICU
admission, and the earlier that trajectory is noticed, the better the outcome. Bedside
monitors already measure these signals continuously - the bottleneck is attention. Default
monitor alarms are simple threshold checks on single readings, and between 72 % and 99 % of
them are false or clinically irrelevant (Sendelbach & Funk, 2013). Staff become desensitised,
silence alarms, and real deterioration is missed: *alarm fatigue*.

This project builds **VitalWatch**, an end-to-end system that streams vital signs for a whole
ward, detects deterioration with sliding windows, per-patient state and a trained model,
raises explained alerts through a dedicated topic, stores every reading and alert in a NoSQL
database, and presents it all on a live central-station dashboard. It then *measures* what
matters to clinicians - how late alerts are, how many are false, and how many real events
are missed - and discusses the privacy and ethical implications.

### 1.1 Objectives

| # | Requirement from the brief | Where it is met |
|---|---|---|
| O1 | Stream simulated or public vital signs (HR, SpO2, BP, temperature) for many patients | `simulator/` (24-48 beds, events + artefacts), `services/replay_service.py` (CSV / public data) |
| O2 | Detect anomalies with **windows** | `processing/windows.py` (60 s / 5 min event-time windows, O(1) statistics) |
| O3 | ... with **state** | `processing/state.py` (per-patient windows, learned EWMA baseline, de-dup), `processing/alerting.py` (alert state machine) |
| O4 | ... and a **trained model** | `ml/train.py` (gradient-boosted trees + Isolation Forest), `models/MODEL_CARD.md` |
| O5 | Raise alerts through a **separate topic** | `vitals.alerts` (Kafka), `services/processor_service.py` |
| O6 | Store histories in a **NoSQL database** | MongoDB time-series collection + alerts / episodes / audit, `storage/mongo.py` |
| O7 | Show a **ward dashboard** | `dashboard/` (FastAPI + WebSocket SPA) |
| O8 | Measure **alert delay, false alarms and missed events** | `evaluation/` + `vitalwatch bench`; results in §8 |
| O9 | Write a section on **privacy and ethics** | §9 |

## 2. Background

**NEWS2.** The National Early Warning Score 2 (RCP, 2017) is the UK standard track-and-trigger
score. Respiratory rate, SpO2 (two scales - scale 2 for hypercapnic respiratory failure),
supplemental oxygen, systolic BP, pulse, consciousness and temperature each score 0-3; a total
of 5-6 calls for an urgent ward response and 7+ for an emergency response. VitalWatch computes
NEWS2 continuously on *window medians* rather than single readings (§5.4).

**Stream processing.** A stream processor consumes an unbounded, ordered log of events and
maintains state over it. The key concepts used here are *event time* vs *processing time*,
*windows* (bounded views over the stream), *keyed state* (state partitioned by a key so it can
be scaled out), and *delivery semantics* (at-most / at-least / exactly once). Apache Kafka
provides the partitioned, replayable log and consumer groups that make these practical.

**Anomaly detection.** Three families are compared: *rules* (encoded clinical knowledge,
transparent but brittle), *unsupervised* models that learn what normal looks like (no labels
needed, but "unusual" is not the same as "dangerous"), and *supervised* models trained on
labelled events (most accurate when labels exist, but only as good as their training data).

**NoSQL for time series.** Vital signs are append-only, high-volume, queried by patient and
time range, and heterogeneous (missing signals, different devices). Document stores with
native time-series support (MongoDB ≥ 5) bucket and compress such data automatically.

## 3. System architecture

![Architecture](figures/architecture.svg)

The system is a set of independent services connected **only** through Kafka topics
(details, failure modes and scaling in [`architecture.md`](architecture.md)):

| Service | Consumes | Produces | Notes |
|---|---|---|---|
| gateway / simulator | - | `vitals.raw`, `ward.patients` | pseudonymises MRN, stamps ingest time |
| stream processor | `vitals.raw` | `vitals.alerts`, `vitals.enriched`, `vitals.dlq` | consumer group, scalable to 6 replicas |
| storage sink | `vitals.raw`, `vitals.alerts`, `ward.patients` | MongoDB | separate consumer group |
| dashboard | `vitals.enriched`, `vitals.alerts`, `ward.patients` + MongoDB | WebSocket to browsers | stateless apart from a live cache |

Topics are keyed by patient pseudonym, so all of a patient's readings are ordered on one
partition and processed by exactly one processor instance - per-patient state needs no locks
or coordination. Alerts travel on their own topic because they have different consumers,
volume and retention from raw vitals.

Two deployment modes share **the same code**: the full Docker stack (Kafka KRaft, MongoDB 7,
Kafka UI, four services) and a single-process `vitalwatch demo` that swaps Kafka and MongoDB
for faithful in-memory implementations of the same interfaces - partitioned log with
consumer-group offsets, JSON round-trip on every message - so the system can be run and
graded on any laptop.

## 4. Data: the ward simulator

No public dataset provides continuous multi-patient ward vitals *with* reliable ground truth
for both clinical events and sensor artefacts, which is exactly what is needed to measure
missed events and false alarms. VitalWatch therefore includes a deterministic, seedable ward
simulator (`simulator/`) - and a CSV replay service for streaming public recordings
(`vitalwatch replay`).

**Patients.** Each patient gets a condition (post-operative, pneumonia, COPD, cardiac, stroke,
sepsis-watch) that sets their personal baselines (a COPD patient lives at SpO2 88-92 % and is
scored on NEWS2 scale 2), whether they are on oxygen, and which events they are prone to.

**Normal physiology.** Every vital is baseline + daily rhythm + an Ornstein-Uhlenbeck process
(mean-reverting random walk with a realistic time constant) + measurement noise, rounded the
way monitors round.

**Clinical events (ground truth).** Eight event types - tachycardia, bradycardia, hypoxaemia,
hypotension, hypertensive crisis, respiratory distress, sepsis and pyrexia - each moving
several vitals coherently (hypoxaemia: SpO2 ↓, RR ↑, HR ↑) along a smooth ramp → plateau →
recovery profile. Onsets range from 1 minute (tachycardia) to 20-60 minutes (sepsis), which
is what makes *delay* a meaningful metric.

**Artefacts and non-actionable episodes (should not alarm).**

| Kind | What it looks like | Rate / patient / h |
|---|---|---:|
| SpO2 probe off | SpO2 drops to 50-78 % or blanks for 5-40 s | 1.5 |
| Motion | HR +30-70 bpm, SpO2 −4-12 for 5-25 s | 1.5 |
| NIBP cuff error | one BP reading ±35-60 mmHg | 0.6 |
| Lead off | HR/SpO2/RR/BP missing for 10-90 s | 0.4 |
| Temperature probe dislodged | 33-34.8 °C for 1-5 min | 0.25 |
| **Low perfusion** | SpO2 drifts **slowly** down 6-12 points for 2-8 min | 0.5 |
| **Exertion** | HR +18-35, RR +4-8, SBP +8-20, gradual, 2-7 min - real but non-actionable | 0.4 |

The last two are deliberately hard: they are gradual, so a simple "impossible jump" check
cannot catch them, and they look like the start of real events. Without them an early
version of the rule detector reached near-perfect precision - a sign the benchmark was too
easy, not that the detector was good.

The simulator keeps the ground truth (event onsets/ends, artefact intervals, per-reading
event intensity) **off the wire**; it is used only to label training data and to score
alerts.

## 5. Stream processing and anomaly detection

### 5.1 Ordering, duplicates and late data

Readings carry *event time* (monitor clock) and *ingest time* (gateway clock). All windows use
event time, so replaying a backlog gives the same result as processing it live. Each patient's
state rejects readings whose sequence number it has already seen (Kafka redelivery after a
crash) and readings older than the newest one processed (late / out-of-order), counting both.

### 5.2 Windows

`SlidingWindow` keeps the last *span* seconds of one signal and updates running sums on every
insert/evict, so mean, standard deviation and least-squares slope are **O(1)**; min, max and the
largest sample-to-sample jump use monotonic deques (**O(1) amortised**); the median is computed
on demand over the (small) window and cached. Values and times are stored relative to a
reference and the sums rebuilt every 4 096 operations to stop floating-point drift - a test
replays 200 000 readings to check it. Every reading updates a **60 s** and a **5 min** window for
each of seven signals (HR, SpO2, RR, SBP, DBP, temperature and shock index = HR/SBP).

### 5.3 State: the patient's own normal

A fixed threshold treats a resting heart rate of 105 the same in a marathon runner and in a
frail patient whose normal is 60. Each patient therefore has a learned baseline per signal:
a Welford mean/variance during a 2-minute warm-up, then a time-aware EWMA with a 2-hour time
constant. Updates are **gated** - a value more than 3 SD from the baseline only leaks in at
1/20 of the normal rate - so a slowly deteriorating patient does not quietly become the new
normal. The deviation of the 60 s and 5 min medians from this baseline, in units of the
patient's own variability, is one of the most informative features.

### 5.4 Signal quality and windowed NEWS2

Bodies are slow; sensors are not. If the largest jump between consecutive samples in a window
exceeds what physiology can do in 5 s (e.g. SpO2 6 points, temperature 0.6 °C), the signal is
marked **untrusted** while that jump is in the window. Untrusted signals are not scored by the
rules or by NEWS2. NEWS2 itself is computed on 60 s *medians* (5 min for temperature), which a
short artefact cannot move. These two ideas alone remove most probe-off and motion false
alarms (§8).

### 5.5 Detectors

All detectors return *findings* (category, severity, score, human-readable reasons); turning
findings into alerts is left to one shared alert manager (§5.6) so the comparison is fair.

| Detector | Decision |
|---|---|
| `threshold` | any single reading beyond bedside monitor limits (the status quo) |
| `rules` | window median beyond the limit **and** ≥ 70 % of samples agree **and** the signal is trusted; windowed NEWS2 ≥ 5 |
| `baseline` | 60 s and 5 min medians ≥ 3.5 / 3 SD from the patient's own baseline, in a clinically worrying direction |
| `iforest` | Isolation Forest anomaly score on the 89-feature vector (unsupervised) |
| `ml` | gradient-boosted trees: P(clinical event in progress) ≥ threshold |
| `hybrid` | rule findings **kept only if the model agrees** (risk ≥ veto); model-only *early warning* when very confident; **NEWS2 ≥ 7 always alerts**, the model can never veto an emergency |

The hybrid is the deployed detector: the rules say *what* is wrong in clinical language
("SpO2 86 % sustained over 60 s"), the model decides *whether to believe it*, and the
emergency safety net keeps a hard floor under the model's judgement. Without a model it
degrades gracefully to the plain rules.

**Two-phase evaluation (no look-ahead).** The processor handles micro-batches: it updates state
reading by reading, then scores the whole batch with one model call. A detector evaluated
after the batch could see the patient's *later* readings from the same batch. Every detector
therefore has an `observe` step that snapshots what it needs from state immediately after its
own reading, and an `evaluate` step that only uses that snapshot plus model scores. A test
checks that batching 1 or 30 steps at a time produces **identical** alerts.

### 5.6 Alert state machine

Per patient and category: an alert is **raised** after `raise_after` consecutive positive
evaluations (debounce; 2 readings = 10 s for most detectors), **escalated** if severity rises,
and **resolved** only after `clear_after` consecutive negatives - 2 minutes of normal readings,
so an alert does not flap on and off around a limit (hysteresis). A 10-minute **cooldown** then
blocks re-alerting the same category, except that a *high*-severity finding always breaks
through. (An earlier version resolved after 30 s; the evaluation timeline showed one septic
patient collecting 22 separate - all true - alerts in three hours, an avoidable burden.) The
naive `threshold` detector deliberately keeps monitor-like behaviour: raise on one reading,
resolve on the next normal one, no cooldown. Each transition is published to `vitals.alerts` with a shared `episode_id`, the
reasons, NEWS2, a vitals snapshot, the triggering reading's ingest time and the publish time
(for latency measurement).

### 5.7 The trained model

* **Features (89).** For each of the seven signals: last value; 60 s mean, median, SD, min, max;
  5 min mean, SD, slope; deviation of the 60 s and 5 min values from the learned baseline;
  largest jump. Plus windowed NEWS2, missing-data fraction, oxygen, SpO2 scale and new
  confusion. **No demographics** (§9). Features are produced by the *same* streaming code in
  training and in production, which rules out training/serving skew.
* **Labels.** A reading is positive when a ground-truth event is ≥ 20 % developed. Artefact
  periods are labelled negative, which is precisely what teaches the model to ignore them.
* **Data split by cohort seed.** Training: four wards × 24 patients × 24 h (seeds 101-104).
  Validation (threshold choice only): seed 201. **Test: seed 301, never touched until the
  final evaluation.** No patient appears in two splits.
* **Models.** `HistGradientBoostingClassifier` (early stopping) and an `IsolationForest` fitted
  on artefact-free normal data only.
* **Operating points** are chosen at the *event* level on the validation ward by a rule that
  puts safety first: (1) event recall ≥ 95 %; (2) fewest false alarms per patient-day, treating
  differences under max(0.1, 10 %) as ties (one or two alarms on the validation ward is noise);
  (3) among ties, the shortest median detection delay.

### 5.8 Micro-batching and throughput

The processor polls up to 1 000 messages and scores them with one model call. With all six
detectors running, the offline replay processes each reading in about a quarter of a
millisecond on one core (§8.5), enough for thousands of beds per processor instance.

## 6. Storage

MongoDB was chosen over a relational store because the workload is append-heavy, schema-light
and queried by *patient + time range*, and because MongoDB's native **time-series collections**
bucket and compress such data automatically.

| Collection | Design | Why |
|---|---|---|
| `vitals` | time-series, `timeField=t`, `metaField={patient_id, ward, bed}`, secondary index `(meta.patient_id, t)`, **TTL 30 days** | compressed per-patient buckets; range queries hit few buckets; retention enforced by the database |
| `alerts` | one document per transition, `_id = alert_id` | inserting a redelivered message is a no-op → idempotent sink |
| `episodes` | one document per episode: status, severity, reasons, acknowledgement | the dashboard's "active alerts" query is one indexed lookup |
| `patients` | pseudonymous metadata | |
| `audit` | who acknowledged what, when, with what note | accountability |

The sink runs in its own consumer group: if MongoDB slows down or fails, storage falls behind
and later catches up from Kafka, while alerting continues in real time. Trend charts
down-sample inside the database with an aggregation pipeline (`$dateTrunc` + `$avg`).

## 7. The ward dashboard

A single-page "central station" served by FastAPI. A background consumer feeds an in-memory
hub; every second the hub pushes one compact update (changed patients + KPIs) over a
WebSocket; alerts are pushed immediately. It is plain HTML, CSS and JavaScript with no
framework and no build step. The visual style follows the *Dataviz dashboard template* by Alien
pixels on Dribbble (reference 13); the layout, charts and code are our own, because every element
had to show real ward data. The template's world map, for example, became a map of the ward.

![Ward dashboard](images/dashboard.png)

Colour carries meaning and is used consistently: violet is normal, amber is medium severity, and
rose marks high severity only. The palette was checked for colour-blind readers, and every coloured
mark also has a label or number, so nothing depends on colour vision alone.

The **overview** fits on one screen:

* **The ward globe** - every bed is an island of hexagons. Bright hexagons count the NEWS2 points and
  the numbered marker takes the colour of the worst active alert, so a deteriorating patient stands
  out across the whole ward. Selecting a bed opens that patient. The globe deliberately does not
  turn: all beds always face the viewer, because a bed that is out of sight is a safety problem. The
  layout also keeps every island clear of the cards and gives each bed the same visible area.
* **Patients by risk** - how many patients sit in each of the four NEWS2 bands.
* **Alarms avoided** - bedside-limit alarms above the line and VitalWatch alerts below it, on one
  scale, per 2, 10 or 30 minutes. The processor runs the threshold detector in shadow mode to
  measure this live.
* **Ward NEWS2** - the ward average and the highest bed over the last 15 minutes.
* **Most urgent**, **active alerts** and **seen by staff** - which patients to see first, open alerts by
  severity, and how many of them somebody has acknowledged.
* **Time to this screen** - the delay from gateway to screen for alerts and readings (median and 95th
  percentile).

The other pages go into detail:

* **Beds and alerts** - one card per bed with HR, SpO2, BP, RR and temperature (out-of-range values
  highlighted), NEWS2, oxygen and SpO2 scale, model risk, and the last 15 minutes: each heart-rate
  capsule spans the lowest to highest reading of its slice, with SpO2 on its own strip below. Beds
  can be searched, filtered to those with alerts, and sorted by bed or acuity. Next to them is the
  alert list, unacknowledged first and then by severity, each alert with its reasons and an
  *Acknowledge* button (staff ID + note, written to the audit trail); a log shows every transition.
* **Patient panel** - NEWS2 and model risk, current values against the patient's *usual* values, and
  30 min / 1 h / 3 h trends from MongoDB with the normal range and alert episodes shaded.
* **Evaluation and audit trail** - the test-ward results and the acknowledgement log.

If the connection to the server drops, the dashboard says that its values are no longer live.

![Beds and alerts](images/beds.png)

![Patient panel](images/patient.png)

## 8. Evaluation

### 8.1 Method

| Split | Simulator seed | Size | Used for |
|---|---|---|---|
| train | 101-104 | 4 wards × 24 patients × 24 h (664 168 rows after down-sampling) | fitting the models |
| validation | 201 | 24 patients × 24 h, 55 events | choosing operating points (§5.7) |
| **test** | **301** | **48 patients × 24 h = 47.7 patient-days, 829 440 readings, 153 events, 5 970 artefacts / non-actionable episodes** | **every number below - touched once** |

The test ward is replayed through the real `StreamProcessor` with all six detectors running
side by side, each with its own instance of the same alert state machine, so they see
identical data and are judged by identical rules. The first 10 minutes are a burn-in. Scoring
is **event-based**, the way a nurse experiences alarms:

* an alert is **true** if it is raised for a patient while one of that patient's events is in
  progress (from onset to 5 minutes after it has resolved), otherwise **false**;
* an event is **detected** if it receives at least one true alert, otherwise **missed**;
* **detection delay** = first true alert − physiological onset of the event (the start of the
  ramp, when nothing is yet abnormal - so zero delay is impossible by construction);
* false alarms are normalised **per patient-day** and attributed to whichever injected
  artefact overlapped the alert's build-up, or to normal variation;
* **alerts per detected event** counts how many separate alerts one real event produces.

### 8.2 Headline results

| Detector | Recall | Missed | PPV | False alarms / patient-day | All alerts / patient-day | Alerts per event | Median delay | p90 delay |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| threshold (bedside) | 100.0 % | 0 | 49.4 % | 116.85 | 231.2 | 35.6 | 2.9 min | 10.9 min |
| rules | 99.3 % | 1 | 44.3 % | 14.41 | 25.9 | 3.6 | 4.3 min | 19.1 min |
| baseline | 98.0 % | 3 | 27.3 % | 10.34 | 14.2 | 1.2 | 5.2 min | 15.1 min |
| iforest | 98.0 % | 3 | 25.8 % | 16.07 | 21.7 | 1.8 | 5.4 min | 25.2 min |
| ml | 99.3 % | 1 | 99.4 % | 0.02 | 3.3 | 1.0 | 3.2 min | 11.3 min |
| **hybrid (deployed)** | **100.0 %** | **0** | **95.9 %** | **0.61** | **14.8** | **4.4** | **3.1 min** | **11.5 min** |

![Detector comparison](figures/detector_comparison.png)

1. **Bedside thresholds** catch everything and are the quickest, but at **117 false alarms per
   patient-day** - one every 12 minutes, at every bed - and 36 separate alarms per real event
   as values flicker across a limit. Their 49 % PPV hides this: during an event they alarm
   over and over, which inflates the "true" count. PPV alone is a misleading alarm metric.
2. **Windowed rules** with the signal-quality gate cut false alarms eight-fold (to 14.4) for
   +1.4 minutes of median delay and one missed bradycardia.
3. The **patient-specific baseline** detector is good at early, within-limits change (it is the
   quickest non-ML detector for pyrexia) but "different from usual" is not the same as
   "dangerous": 10.3 false alarms per patient-day.
4. The **Isolation Forest** is the weakest learned approach - *unusual* is not *dangerous*
   either - confirming that labels, where they can be had, matter.
5. **ML alone** is remarkably clean: a single false alarm in 47.7 patient-days, but it misses
   one hypoxaemia and can only say "deterioration".
6. The **hybrid** detects **every** event, cuts false alarms by **99.5 %** relative to bedside
   thresholds (116.85 → 0.61 per patient-day) and total alerts fifteen-fold, and is only
   **10 s** slower than the naive detector at the median - faster than the rules for every
   event type.

**What is left of the hybrid's false alarms?** 24 of its 29 false alarms are *deterioration*
alerts from the **NEWS2 ≥ 7 safety net**, which by design the model can never veto (typically a
patient on oxygen whose SpO2 drifts with poor perfusion while breathing fast during exertion).
That 0.5 per patient-day is the price of a guarantee, and it was paid knowingly; the model
itself contributes almost nothing.

### 8.3 False alarms: what causes them

![False alarm causes](figures/false_alarm_causes.png)

| Detector | SpO2 probe off | motion | NIBP cuff | lead off | temp probe | low perfusion | exertion | normal variation |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| threshold | 15.38 | 46.59 | 5.45 | 1.13 | 5.27 | 23.45 | 10.57 | 9.00 |
| rules | 0.02 | 0.04 | 0.00 | 0.08 | 0.10 | 11.03 | 2.37 | 0.76 |
| baseline | 0.00 | 0.00 | 0.00 | 0.00 | 0.02 | 6.42 | 3.80 | 0.10 |
| iforest | 1.66 | 6.99 | 0.67 | 0.38 | 1.45 | 1.57 | 3.34 | 0.02 |
| ml | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 | 0.02 | 0.00 |
| hybrid | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 | 0.17 | 0.42 | 0.02 |

*(false alarms per patient-day)*

The table is the argument for the layered design. **Windows + the signal-quality gate eliminate
the abrupt sensor faults** - motion artefacts fall from 46.6 to 0.04 per patient-day, probe-off
from 15.4 to 0.02 - without any learning. What survives are the **gradual** artefacts (low
perfusion, exertion) that look physiologically plausible sample by sample. Telling those
apart from real deterioration needs the *combination* of signals over time (a desaturation
without the rise in respiratory and heart rate that real hypoxaemia brings), which is exactly
what the trained model adds - and what the hybrid uses it for.

### 8.4 Detection delay and missed events

| Event | n | threshold | rules | baseline | iforest | ml | hybrid |
|---|---:|---:|---:|---:|---:|---:|---:|
| bradycardia | 12 | 12/12 · 1.5 m | 11/12 · 2.6 m | 11/12 · 3.6 m | 10/12 · 3.4 m | 12/12 · 1.5 m | 12/12 · 1.5 m |
| hypertensive crisis | 17 | 17/17 · 6.7 m | 17/17 · 8.2 m | 17/17 · 6.5 m | 17/17 · 7.8 m | 17/17 · 4.4 m | 17/17 · 4.8 m |
| hypotension | 20 | 20/20 · 4.1 m | 20/20 · 5.6 m | 19/20 · 6.0 m | 20/20 · 4.0 m | 20/20 · 3.3 m | 20/20 · 3.3 m |
| hypoxaemia | 22 | 22/22 · 1.6 m | 22/22 · 2.8 m | 22/22 · 4.0 m | 22/22 · 3.9 m | 21/22 · 2.5 m | 22/22 · 2.2 m |
| pyrexia | 17 | 17/17 · 10.3 m | 17/17 · 15.5 m | 16/17 · 9.0 m | 17/17 · 19.9 m | 17/17 · 7.2 m | 17/17 · 7.4 m |
| respiratory distress | 21 | 21/21 · 3.5 m | 21/21 · 3.8 m | 21/21 · 4.7 m | 21/21 · 5.4 m | 21/21 · 2.7 m | 21/21 · 2.8 m |
| sepsis | 19 | 19/19 · 10.8 m | 19/19 · 19.2 m | 19/19 · 21.0 m | 19/19 · 15.3 m | 19/19 · 14.6 m | 19/19 · 14.8 m |
| tachycardia | 25 | 25/25 · 1.8 m | 25/25 · 2.7 m | 25/25 · 3.6 m | 24/25 · 2.5 m | 25/25 · 2.2 m | 25/25 · 2.1 m |

*(detected / total · median delay from physiological onset)*

![Detection delay](figures/detection_delay.png)

* Delay is dominated by **how fast the event develops**: a bradycardia is over the line in a
  minute, a sepsis can take an hour to become unambiguous.
* The hybrid is quicker than the rules on **every** event type, by up to 8 minutes (pyrexia),
  because the model's early warning fires while values are still inside population limits
  but clearly heading out of this patient's normal.
* The naive detector is quickest for sepsis (10.8 vs 14.8 min). That speed is partly noise:
  a single reading crossing HR 130 or 38.4 °C counts as "detection" - in the same patients it
  also produced 35 alarms per event. Trading four minutes on the slowest event type for a
  190-fold reduction in false alarms is the central compromise of this work, and it is
  stated here rather than hidden.
* **Missed events:** none for the hybrid and the naive detector; one bradycardia for the rules,
  one hypoxaemia for ML alone, three each for the baseline detector and the Isolation Forest.

![Timeline](figures/timeline.png)

The timeline shows one septic patient for four hours: the violet band is the event, grey bands
are artefacts (three dislodged temperature probes, SpO2 probe-offs, motion). The bedside
threshold raised **292** alarms, 15 of them before the sepsis began or after it was over; the hybrid raised
**14**, every one of them during the event (fever, tachypnoea, tachycardia, hypotension and
NEWS2 deterioration as each became true - 22 before the 2-minute hysteresis of §5.6).

![Trade-off](figures/tradeoff.png)

The trade-off curves sweep the model threshold (ml) and the veto level (hybrid) on the test
ward - for illustration only, the deployed points were fixed on validation. The hybrid's
curve flattens at about 0.5 false alarms per patient-day however strict the veto: that floor
is the NEWS2 safety net.

### 8.5 Throughput and latency

**Processing cost.** With all six detectors evaluated on every reading (the worst case - a
deployment runs one detector plus the shadow threshold), the offline replay costs
**289 µs per reading** on one core: ~3 450 readings/s, i.e. one processor instance could
serve ~17 000 beds at one reading every 5 s. Processor memory is ~100 KB per patient.

**Live latency** (`vitalwatch bench --bus memory`: gateway → `vitals.raw` → processor →
`vitals.enriched` / `vitals.alerts` → consumer, 48 beds at 10× real time, 4 minutes after a
15 s warm-up):

| Path (from the moment the gateway published the reading) | n | p50 | p95 | p99 | max |
|---|---:|---:|---:|---:|---:|
| reading processed by the stream processor | 23 088 | 20.5 ms | 52.5 ms | 83.3 ms | 274 ms |
| enriched reading received by a consumer (dashboard path) | 23 088 | 22.0 ms | 54.5 ms | 112.0 ms | 275 ms |
| **alert published on `vitals.alerts`** | 60 | **23.0 ms** | **50.0 ms** | 90.4 ms | 113 ms |
| **alert received by a consumer** | 60 | **25.5 ms** | **54.0 ms** | 94.8 ms | 118 ms |

*(96 readings/s offered load; raw output in `reports/latency_memory.json`)*

Most of the ~20 ms is **micro-batching**, not computation: the gateway publishes all 48
readings of a monitoring cycle at once, the processor takes them as one batch, and the last
reading of the batch waits for the other 47 to be processed (≈ 48 × 0.3 ms with a 2-detector
deployment, plus JSON encoding and Python thread scheduling - simulator, processor and
measuring consumer share one interpreter in this benchmark).

These are measured on the in-memory bus, so they isolate the cost of the processing itself.
Kafka adds network hops and up to `linger.ms` = 5 ms of producer batching per hop; the same
command (`--bus kafka`) measures the full Docker stack. Either way the system's latency is
milliseconds, while a nurse's response time is minutes - **alert delay is dominated by how
quickly physiology changes and how much evidence the detector waits for, not by the
pipeline**. That is why §8.4 measures delay from physiological onset.

### 8.6 Which detector should be deployed?

On simulated data, ML alone has the fewest false alarms (0.02 vs 0.61 per patient-day) and
the fewest alerts per event (1.0 vs 4.4). The hybrid is still the better deployment choice:

* it **detected every event**; ML missed one;
* its **emergency floor does not depend on the model** - if the model is wrong, stale or
  facing a population it was not trained on, NEWS2 ≥ 7 still alerts;
* it **degrades gracefully**: without a model it is the windowed rules, not silence;
* its alerts say **what** is wrong in clinical language (hypoxaemia, hypotension, fever …)
  rather than "risk 0.94";
* the extra alerts per event are mostly *different* findings for the same patient (a septic
  patient is tachycardic *and* febrile *and* hypotensive), which the dashboard groups on the
  patient's tile.

And the model's near-perfect scores (validation AUROC 0.998) say more about the simulator
than about real patients (§10) - another reason not to give it sole authority.

## 9. Privacy and ethics

A system that watches people's bodies around the clock, and that decides when a nurse
should be interrupted, is never just a technical artefact. This section sets out the
privacy obligations VitalWatch was designed around, what is actually implemented in the
code, what would still be needed before any real deployment, and the ethical risks that
remain even if every technical box is ticked.

### 9.1 What data, and why it is sensitive

The stream carries heart rate, oxygen saturation, respiratory rate, blood pressure,
temperature and level of consciousness, continuously, for identifiable hospital patients.
Under the GDPR / UK GDPR this is **data concerning health**, a *special category* under
Article 9, processed lawfully only under a specific condition - for direct care, Article
9(2)(h) (provision of health care) together with an Article 6 basis such as public task.
In the US it is **protected health information** under HIPAA. Continuous, large-scale,
systematic monitoring of special-category data is exactly the case for which Article 35
requires a **Data Protection Impact Assessment** before go-live.

Pseudonymised data is still personal data (GDPR Recital 26): a stream of vitals with bed
numbers and timestamps can be linked back to a person by anyone with the ward's admission
list. The design therefore treats *everything* on the wire as personal data and protects
it accordingly, rather than relying on pseudonymisation alone.

### 9.2 Privacy by design - what is implemented

| Principle (GDPR Art. 5 / 25) | How VitalWatch implements it | Where |
|---|---|---|
| **Pseudonymisation at the edge** | The gateway replaces the MRN with `PT-` + HMAC-SHA256(key, MRN). Stable (histories join up), not reversible without the key, and rotating the key unlinks old from new data. Names, MRNs and dates of birth never enter Kafka or MongoDB. A unit test asserts that no MRN appears anywhere in the published messages. | `privacy.py`, `tests/test_simulator.py` |
| **Data minimisation** | Messages carry only what alerting needs: pseudonym, ward, bed, vitals, O2 flag, consciousness. Age is generalised to a 10-year band; diagnosis to a coarse condition group. | `schemas.py`, `simulator/physiology.py` (`PatientProfile.public`) |
| **No demographics in the model** | Age, sex and ethnicity are deliberately *not* model features, so the model cannot learn to treat groups differently through them. (This does not make it fair - see §9.4.) | `processing/features.py`, model card |
| **Storage limitation** | Raw vitals expire after 30 days via a MongoDB TTL index; alerts, episodes and acknowledgements after 365 days (clinical governance). Kafka holds raw data for 24 h only. Both are configurable. | `storage/mongo.py`, `config.py`, `docker-compose.yml` |
| **Purpose limitation** | Live monitoring is the only purpose served. The model was trained on *simulated* data; re-using real patient streams for training would be a new purpose needing its own legal basis and governance. | design |
| **Integrity** | Every message is schema- and plausibility-validated; malformed or impossible data is quarantined in a dead-letter topic, never stored, never scored. | `schemas.py`, `processor_service.py` |
| **Accountability** | Every acknowledgement records who, when and why in an append-only audit collection, visible in the dashboard. | `storage/*`, Audit tab |
| **Least privilege at runtime** | Containers run as a non-root user. | `Dockerfile` |

### 9.3 What a real deployment would still need

The docker-compose stack is a teaching and evaluation environment and is honest about it:
it uses plaintext listeners and no authentication so that it starts with one command.
Before handling real patients it would need:

1. **Encryption in transit** - Kafka `SASL_SSL` listeners with mTLS between services; MongoDB
   TLS; HTTPS for the dashboard.
2. **Authentication and authorisation** - Kafka ACLs per service principal (the gateway may
   only *write* `vitals.raw`; the dashboard may only *read* `vitals.enriched` / `vitals.alerts`);
   MongoDB role-based access; dashboard login through the hospital's identity provider (SSO),
   with ward-scoped access so staff only see their own patients.
3. **Encryption at rest** - encrypted volumes; MongoDB Queryable / Client-Side Field Level
   Encryption for anything identifying.
4. **Key management** - the pseudonymisation key in a secrets manager / HSM, with rotation.
5. **Access logging** - not only who acknowledged an alert, but who *viewed* which patient.
6. **Data-subject rights** - access and rectification work per pseudonym; erasure is
   bounded by the 24 h Kafka retention (or tombstones on the compacted topic) plus a delete
   in MongoDB.
7. **A DPIA, a privacy notice for patients, and a data-processing agreement** with any vendor.

### 9.4 Ethical analysis

#### 9.4.1 Alarm fatigue is itself an ethical problem
Between 72 % and 99 % of clinical alarms are false or non-actionable (Sendelbach & Funk,
2013), and alarm hazards have repeatedly topped ECRI's list of health-technology hazards.
Nurses exposed to constant false alarms silence, ignore or widen limits - and real events
are then missed. Reducing false alarms is therefore not a convenience feature; it is a
patient-safety intervention. The evaluation shows the naive approach producing
**over a hundred false alarms per patient-day** in simulation; VitalWatch's design goal was to
cut that by more than an order of magnitude without losing sensitivity.

#### 9.4.2 But every suppressed alarm is a bet
Filtering alarms moves risk from "too many alarms" to "the one that mattered was filtered".
Choosing that trade-off is a **clinical and ethical** decision, not a technical one. The
system encodes a deliberately conservative stance:

* thresholds are chosen to keep **recall at or above 95 %** first, and only then to minimise
  false alarms;
* a **NEWS2 ≥ 7 emergency is never vetoed** by the model, whatever it predicts;
* a **high-severity finding breaks through the cooldown**;
* the bedside monitor's own alarms are not replaced - VitalWatch is a second line at the
  central station.

#### 9.4.3 Automation bias and deskilling
People over-trust automated systems, both in what they flag and - more dangerously - in
what they *don't*. "No alert" must never be read as "patient is fine". The dashboard
therefore shows NEWS2 for every bed on the overview, and the raw numbers and trends of every
patient on the beds page, not just the alerting ones; model risk is shown as a separate, clearly labelled bar; and every alert
states its *reasons* ("SpO2 86 % sustained over 60 s", "heart rate 118 vs usual 74"), so
staff can check the machine's reasoning against the patient in front of them.

#### 9.4.4 Bias and fairness
* **Measurement bias.** Pulse oximeters overestimate SpO2 in patients with darker skin;
  occult hypoxaemia was found almost three times as often in Black as in White patients
  (Sjoding et al., *NEJM* 2020). Any system built on SpO2 - including NEWS2 itself - inherits
  that bias, and the simulator does not model it, so neither the rules nor the model can
  correct for it. Excluding ethnicity from the features does *not* fix this: the bias is in
  the sensor, not the model.
* **What fairness would require.** Before deployment, performance (recall, false alarms,
  delay) must be reported *per subgroup* on real data. That needs demographic data for
  evaluation - a real tension with minimisation, resolved by keeping demographics out of the
  live stream and model, but available to a governed evaluation process.
* **Population shift.** NEWS2 was developed and validated mainly in UK adult populations; its
  thresholds may not transfer to other populations, to children, or to pregnancy (which has
  its own score). SpO2 scale 2 is for confirmed hypercapnic respiratory failure only;
  applying it wrongly hides hypoxaemia.

#### 9.4.5 Validity: the model has only ever seen simulated patients
Its excellent validation metrics are metrics on a simulator. They demonstrate that the
pipeline, features and evaluation methodology work - not that the model would work on real
people. A credible path to clinical use is: retrospective validation on real ward data
(e.g. MIMIC-IV, eICU), external validation at a second site, a prospective *silent* trial
(the model runs, nobody sees its output, outcomes are compared), and only then a controlled
live trial. Software intended to detect patient deterioration is a **medical device**
(EU MDR Annex VIII, Rule 11; FDA Software as a Medical Device), and would need conformity
assessment, a quality-management system (ISO 13485) and risk management (ISO 14971).
**VitalWatch is not a medical device and must not be used for patient care.**

#### 9.4.6 Transparency, accountability and human oversight
* Every alert carries human-readable reasons and the detector that raised it.
* A model card (`models/MODEL_CARD.md`) documents data, features, excluded attributes,
  performance, operating points and limitations.
* Responsibility stays with clinicians: an alert is a prompt to assess, the
  acknowledgement records which professional took ownership, and the audit trail makes
  that reviewable.

#### 9.4.7 Security is a safety property
Anyone who can write to `vitals.raw` can fabricate a crisis or, worse, mask a real one by
injecting normal values. Authentication, ACLs and message validation (§9.3) are therefore
patient-safety controls, not only privacy controls. Duplicate and out-of-order detection
already prevent replayed messages from distorting a patient's state.

#### 9.4.8 Workload and the wider system
Better alerting changes how a ward works. It should free nurses to spend time with
patients, not become an argument for fewer nurses per patient. Introducing such a system
should involve the nurses who will use it, from design to evaluation.

### 9.5 Residual risks

| Risk | Likelihood | Impact | Mitigation in this design | Still open |
|---|---|---|---|---|
| Real event filtered as artefact | low | severe | recall-first thresholds, NEWS2 ≥ 7 never vetoed, high severity bypasses cooldown | prospective validation |
| Re-identification of pseudonymised stream | medium | high | HMAC pseudonyms, minimisation, short retention | TLS, ACLs, access logging |
| Sensor bias (SpO2 / skin pigmentation) | high | high | documented, not hidden | subgroup evaluation on real data, policy for ABG confirmation |
| Automation bias ("no alert = fine") | medium | severe | raw vitals always visible, reasons on every alert | training, human-factors study |
| Model drift / population shift | medium | high | rules + NEWS2 safety net work without the model | drift monitoring, periodic re-validation |
| Message injection / tampering | low | severe | validation, DLQ, dedup | authentication, ACLs, signed messages |

## 10. Limitations

* **Simulated data.** Every number in §8 is measured on simulated patients. The simulator
  was made deliberately difficult (gradual artefacts, non-actionable exertion, slow sepsis,
  per-patient baselines, COPD patients on scale 2), but a supervised model can still learn the
  simulator's own regularities; its near-perfect validation AUROC says more about the
  simulator than about medicine. The *comparisons* between detectors and the *methodology*
  transfer; the absolute values do not.
* **Ground-truth definition.** Detection delay is measured from the physiological onset of an
  event (the start of its ramp), not from when a clinician would have recognised it, so it
  includes time during which nothing is yet abnormal.
* **Continuous BP.** Real ward BP is usually intermittent cuff measurement every 15-60 min;
  the simulator provides continuous BP as from an arterial line.
* **State recovery.** After a processor restart or a partition rebalance, windows refill in
  1-5 minutes and baselines re-learn from scratch; persisting state to a changelog topic
  (as Kafka Streams does) would remove that gap.
* **Kafka path not load-tested here.** The Kafka and MongoDB implementations are exercised
  by the Docker stack; the automated tests and the measured latency in §8.5 use the
  in-memory implementations of the same interfaces.
* **Security.** The compose stack has no TLS or authentication (see §9.3).

## 11. Future work

1. Validate retrospectively on real data (MIMIC-IV, eICU, VitalDB) using the existing CSV
   replay path, and report subgroup performance.
2. Persist per-patient state in a compacted changelog topic for instant failover.
3. Calibrate model risk to a clinically interpretable probability and show its trend.
4. Add escalation routing (pager / mobile) as another consumer of `vitals.alerts`.
5. Drift monitoring: compare the live feature distribution with the training distribution and
   alert the operators, not the nurses, when they diverge.
6. A human-factors study of the dashboard with ward nurses.

## 12. Conclusion

VitalWatch shows that the hard part of ward monitoring is not measuring vital signs but
deciding which changes deserve a human's attention. A streaming architecture keyed by patient
makes per-patient windows, learned baselines and alert state cheap and scalable; a signal-quality
gate and windowed NEWS2 remove most artefact alarms; and a trained model used as a *filter and
early-warning layer* on top of explainable clinical rules - never as a replacement for the
emergency rules - cut false alarms by more than two orders of magnitude (117 → 0.6 per
patient-day) and total alerts fifteen-fold, while still catching every one of the 153 events in
the held-out test ward with a median delay only 10 seconds longer than naive thresholds, and
alerts reach the screen tens of milliseconds after the reading that triggered them. Just as important are the things the numbers cannot show: the
model has only seen simulated patients, pulse oximetry is biased, and the choice between a missed
event and a false alarm belongs to clinicians. Those are documented, not hidden.

## References

1. Royal College of Physicians. *National Early Warning Score (NEWS) 2: Standardising the
   assessment of acute-illness severity in the NHS.* London: RCP; 2017.
2. Sendelbach S, Funk M. Alarm fatigue: a patient safety concern. *AACN Adv Crit Care.*
   2013;24(4):378-386.
3. Drew BJ, Harris P, Zègre-Hemsey JK, et al. Insights into the problem of alarm fatigue with
   physiologic monitor devices: a comprehensive observational study of consecutive intensive
   care unit patients. *PLoS ONE.* 2014;9(10):e110274.
4. Sjoding MW, Dickson RP, Iwashyna TJ, Gay SE, Valley TS. Racial bias in pulse oximetry
   measurement. *N Engl J Med.* 2020;383(25):2477-2478.
5. Liu FT, Ting KM, Zhou ZH. Isolation forest. *Proc. IEEE ICDM.* 2008:413-422.
6. Ke G, Meng Q, Finley T, et al. LightGBM: a highly efficient gradient boosting decision tree.
   *NeurIPS.* 2017 (histogram-based boosting, as implemented by scikit-learn's
   `HistGradientBoostingClassifier`).
7. Akidau T, Bradshaw R, Chambers C, et al. The Dataflow Model: a practical approach to
   balancing correctness, latency, and cost in massive-scale, unbounded, out-of-order data
   processing. *PVLDB.* 2015;8(12):1792-1803.
8. Kreps J, Narkhede N, Rao J. Kafka: a distributed messaging system for log processing.
   *NetDB Workshop.* 2011.
9. Mitchell M, Wu S, Zaldivar A, et al. Model cards for model reporting. *Proc. FAT\*.* 2019:220-229.
10. Regulation (EU) 2016/679 (General Data Protection Regulation), Art. 5, 6, 9, 25, 35; Recital 26.
11. Regulation (EU) 2017/745 (Medical Devices Regulation), Annex VIII, Rule 11.
12. Pedregosa F, et al. Scikit-learn: machine learning in Python. *JMLR.* 2011;12:2825-2830.
13. Alien pixels. *Dataviz dashboard template for FIGMA.* Dribbble.
    <https://dribbble.com/shots/26462535-Dataviz-dashboard-template-for-FIGMA> (visual style of the dashboard).

## Appendix A - Reproducing every number in this report

```bash
pip install -e ".[all]"
pytest                          # 100+ tests
vitalwatch train                # ~13 min: training set, models, thresholds, model card
vitalwatch evaluate             # ~10 min: test ward -> reports/evaluation.json, docs/evaluation.md, figures
vitalwatch bench --bus memory   # live latency on the in-process pipeline
docker compose up --build       # full stack; then: vitalwatch bench --bus kafka
```

Everything is seeded: the same commands regenerate the same cohorts, the same model and the
same tables.

## Appendix B - Repository map

| Path | Contents |
|---|---|
| `src/vitalwatch/simulator/` | patient profiles, clinical events, artefacts, ward simulator |
| `src/vitalwatch/streaming/` | bus abstraction, Kafka and in-memory implementations |
| `src/vitalwatch/processing/` | windows, patient state, SQI, NEWS2, features, detectors, alert state machine, pipeline |
| `src/vitalwatch/ml/` | training, threshold selection, model card, model loading |
| `src/vitalwatch/storage/` | MongoDB and in-memory repositories |
| `src/vitalwatch/services/` | gateway/simulator, CSV replay, processor, sink |
| `src/vitalwatch/dashboard/` | FastAPI app, live hub, static single-page dashboard |
| `src/vitalwatch/evaluation/` | replay, event-level metrics, threshold sweeps, report and figures |
| `tests/` | unit, property-style and end-to-end tests |
| `models/` | trained model, metadata, model card |
| `docs/` | this report, architecture, evaluation results, figures |
