# Privacy and ethics

A system that watches people's bodies around the clock, and that decides when a nurse
should be interrupted, is never just a technical artefact. This section sets out the
privacy obligations VitalWatch was designed around, what is actually implemented in the
code, what would still be needed before any real deployment, and the ethical risks that
remain even if every technical box is ticked.

## 1. What data, and why it is sensitive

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

## 2. Privacy by design - what is implemented

| Principle (GDPR Art. 5 / 25) | How VitalWatch implements it | Where |
|---|---|---|
| **Pseudonymisation at the edge** | The gateway replaces the MRN with `PT-` + HMAC-SHA256(key, MRN). Stable (histories join up), not reversible without the key, and rotating the key unlinks old from new data. Names, MRNs and dates of birth never enter Kafka or MongoDB. A unit test asserts that no MRN appears anywhere in the published messages. | `privacy.py`, `tests/test_simulator.py` |
| **Data minimisation** | Messages carry only what alerting needs: pseudonym, ward, bed, vitals, O2 flag, consciousness. Age is generalised to a 10-year band; diagnosis to a coarse condition group. | `schemas.py`, `simulator/physiology.py` (`PatientProfile.public`) |
| **No demographics in the model** | Age, sex and ethnicity are deliberately *not* model features, so the model cannot learn to treat groups differently through them. (This does not make it fair - see §4.) | `processing/features.py`, model card |
| **Storage limitation** | Raw vitals expire after 30 days via a MongoDB TTL index; alerts, episodes and acknowledgements after 365 days (clinical governance). Kafka holds raw data for 24 h only. Both are configurable. | `storage/mongo.py`, `config.py`, `docker-compose.yml` |
| **Purpose limitation** | Live monitoring is the only purpose served. The model was trained on *simulated* data; re-using real patient streams for training would be a new purpose needing its own legal basis and governance. | design |
| **Integrity** | Every message is schema- and plausibility-validated; malformed or impossible data is quarantined in a dead-letter topic, never stored, never scored. | `schemas.py`, `processor_service.py` |
| **Accountability** | Every acknowledgement records who, when and why in an append-only audit collection, visible in the dashboard. | `storage/*`, Audit tab |
| **Least privilege at runtime** | Containers run as a non-root user. | `Dockerfile` |

## 3. What a real deployment would still need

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

## 4. Ethical analysis

### 4.1 Alarm fatigue is itself an ethical problem
Between 72 % and 99 % of clinical alarms are false or non-actionable (Sendelbach & Funk,
2013), and alarm hazards have repeatedly topped ECRI's list of health-technology hazards.
Nurses exposed to constant false alarms silence, ignore or widen limits - and real events
are then missed. Reducing false alarms is therefore not a convenience feature; it is a
patient-safety intervention. The evaluation shows the naive approach producing
**over a hundred false alarms per patient-day** in simulation; VitalWatch's design goal was to
cut that by more than an order of magnitude without losing sensitivity.

### 4.2 But every suppressed alarm is a bet
Filtering alarms moves risk from "too many alarms" to "the one that mattered was filtered".
Choosing that trade-off is a **clinical and ethical** decision, not a technical one. The
system encodes a deliberately conservative stance:

* thresholds are chosen to keep **recall at or above 95 %** first, and only then to minimise
  false alarms;
* a **NEWS2 ≥ 7 emergency is never vetoed** by the model, whatever it predicts;
* a **high-severity finding breaks through the cooldown**;
* the bedside monitor's own alarms are not replaced - VitalWatch is a second line at the
  central station.

### 4.3 Automation bias and deskilling
People over-trust automated systems, both in what they flag and - more dangerously - in
what they *don't*. "No alert" must never be read as "patient is fine". The dashboard
therefore shows NEWS2 for every bed on the overview, and the raw numbers and trends of every
patient on the beds page, not just the alerting ones; model risk is shown as a separate, clearly labelled bar; and every alert
states its *reasons* ("SpO2 86 % sustained over 60 s", "heart rate 118 vs usual 74"), so
staff can check the machine's reasoning against the patient in front of them.

### 4.4 Bias and fairness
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

### 4.5 Validity: the model has only ever seen simulated patients
Its excellent validation metrics are metrics on a simulator. They demonstrate that the
pipeline, features and evaluation methodology work - not that the model would work on real
people. A credible path to clinical use is: retrospective validation on real ward data
(e.g. MIMIC-IV, eICU), external validation at a second site, a prospective *silent* trial
(the model runs, nobody sees its output, outcomes are compared), and only then a controlled
live trial. Software intended to detect patient deterioration is a **medical device**
(EU MDR Annex VIII, Rule 11; FDA Software as a Medical Device), and would need conformity
assessment, a quality-management system (ISO 13485) and risk management (ISO 14971).
**VitalWatch is not a medical device and must not be used for patient care.**

### 4.6 Transparency, accountability and human oversight
* Every alert carries human-readable reasons and the detector that raised it.
* A model card (`models/MODEL_CARD.md`) documents data, features, excluded attributes,
  performance, operating points and limitations.
* Responsibility stays with clinicians: an alert is a prompt to assess, the
  acknowledgement records which professional took ownership, and the audit trail makes
  that reviewable.

### 4.7 Security is a safety property
Anyone who can write to `vitals.raw` can fabricate a crisis or, worse, mask a real one by
injecting normal values. Authentication, ACLs and message validation (§3) are therefore
patient-safety controls, not only privacy controls. Duplicate and out-of-order detection
already prevent replayed messages from distorting a patient's state.

### 4.8 Workload and the wider system
Better alerting changes how a ward works. It should free nurses to spend time with
patients, not become an argument for fewer nurses per patient. Introducing such a system
should involve the nurses who will use it, from design to evaluation.

## 5. Residual risks

| Risk | Likelihood | Impact | Mitigation in this design | Still open |
|---|---|---|---|---|
| Real event filtered as artefact | low | severe | recall-first thresholds, NEWS2 ≥ 7 never vetoed, high severity bypasses cooldown | prospective validation |
| Re-identification of pseudonymised stream | medium | high | HMAC pseudonyms, minimisation, short retention | TLS, ACLs, access logging |
| Sensor bias (SpO2 / skin pigmentation) | high | high | documented, not hidden | subgroup evaluation on real data, policy for ABG confirmation |
| Automation bias ("no alert = fine") | medium | severe | raw vitals always visible, reasons on every alert | training, human-factors study |
| Model drift / population shift | medium | high | rules + NEWS2 safety net work without the model | drift monitoring, periodic re-validation |
| Message injection / tampering | low | severe | validation, DLQ, dedup | authentication, ACLs, signed messages |

## References

* Royal College of Physicians. *National Early Warning Score (NEWS) 2.* London: RCP, 2017.
* Sendelbach S, Funk M. Alarm fatigue: a patient safety concern. *AACN Advanced Critical Care* 2013;24(4):378-386.
* Sjoding MW, Dickson RP, Iwashyna TJ, Gay SE, Valley TS. Racial bias in pulse oximetry measurement. *N Engl J Med* 2020;383:2477-2478.
* Drew BJ, et al. Insights into the problem of alarm fatigue with physiologic monitor devices. *PLoS ONE* 2014;9(10):e110274.
* Regulation (EU) 2016/679 (GDPR), Articles 5, 6, 9, 25, 35 and Recital 26.
* Regulation (EU) 2017/745 (Medical Devices Regulation), Annex VIII Rule 11.
* Mitchell M, et al. Model cards for model reporting. *FAT\* '19*, 2019.
