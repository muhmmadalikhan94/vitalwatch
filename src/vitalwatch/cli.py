"""Command-line entry point: ``vitalwatch <command>`` (or ``python -m vitalwatch``)."""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import threading
import time
import uuid
from pathlib import Path

from .config import Settings


def _setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-5s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def _stop_on_signals() -> threading.Event:
    stop = threading.Event()

    def handler(*_):
        stop.set()

    signal.signal(signal.SIGINT, handler)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, handler)
    return stop


# ------------------------------------------------------------------ commands


def cmd_init(args, settings: Settings) -> None:
    from .storage import make_repository
    from .streaming import make_bus

    bus = make_bus("kafka", settings, "vitalwatch-init")
    bus.ensure_topics(settings.topic_specs())
    logging.info("kafka topics ready: %s", [t.name for t in settings.topic_specs()])
    if not args.skip_db:
        repo = make_repository("mongo", settings)
        repo.init()
        logging.info("mongodb collections and indexes ready")


def cmd_simulate(args, settings: Settings) -> None:
    from .services import run_simulator
    from .streaming import make_bus

    bus = make_bus(args.bus, settings, "vitalwatch-simulator")
    run_simulator(bus, settings, n_patients=args.patients, speed=args.speed, interval=args.interval,
                  seed=args.seed, event_rate=args.event_rate, stop=_stop_on_signals())


def cmd_replay(args, settings: Settings) -> None:
    from .services.replay_service import run_replay
    from .streaming import make_bus

    columns = dict(m.split("=", 1) for m in args.map)  # e.g. --map hr=HeartRate
    bus = make_bus(args.bus, settings, "vitalwatch-replay")
    run_replay(bus, settings, Path(args.csv), speed=args.speed, columns=columns, stop=_stop_on_signals())


def cmd_process(args, settings: Settings) -> None:
    from .services import run_processor
    from .streaming import make_bus

    bus = make_bus(args.bus, settings, "vitalwatch-processor")
    run_processor(bus, settings, primary=args.detector, model_dir=Path(args.model_dir) if args.model_dir else None,
                  stop=_stop_on_signals(), group_id=args.group)


def cmd_sink(args, settings: Settings) -> None:
    from .services import run_sink
    from .storage import make_repository
    from .streaming import make_bus

    bus = make_bus(args.bus, settings, "vitalwatch-sink")
    run_sink(bus, settings, make_repository(args.store, settings), stop=_stop_on_signals())


def cmd_dashboard(args, settings: Settings) -> None:
    import uvicorn

    from .dashboard import create_app
    from .storage import make_repository
    from .streaming import make_bus

    bus = make_bus(args.bus, settings, "vitalwatch-dashboard")
    repo = make_repository(args.store, settings)
    repo.init()
    uvicorn.run(create_app(bus, settings, repo), host=args.host, port=args.port, log_level="warning")


def cmd_demo(args, settings: Settings) -> None:
    """Everything in one process: in-memory bus + in-memory store. No Docker needed."""
    import uvicorn

    from .dashboard import create_app
    from .services import run_processor, run_simulator, run_sink
    from .storage import MemoryRepository
    from .streaming import InMemoryBus

    bus = InMemoryBus()
    repo = MemoryRepository()
    stop = threading.Event()
    workers = [
        threading.Thread(target=run_processor, name="processor", daemon=True,
                         args=(bus, settings), kwargs=dict(primary=args.detector, stop=stop, from_beginning=True)),
        threading.Thread(target=run_sink, name="sink", daemon=True, args=(bus, settings, repo), kwargs=dict(stop=stop)),
        threading.Thread(target=run_simulator, name="simulator", daemon=True, args=(bus, settings),
                         kwargs=dict(n_patients=args.patients, speed=args.speed, event_rate=args.event_rate,
                                     seed=args.seed, stop=stop)),
    ]
    for w in workers:
        w.start()
    url = f"http://{'localhost' if args.host in ('0.0.0.0', '127.0.0.1') else args.host}:{args.port}"
    logging.info("demo running: %d patients at x%.0f speed -> open %s", args.patients, args.speed, url)
    if args.open:
        import webbrowser

        threading.Timer(1.5, webbrowser.open, args=(url,)).start()
    try:
        uvicorn.run(create_app(bus, settings, repo), host=args.host, port=args.port, log_level="warning")
    finally:
        stop.set()


def cmd_train(args, settings: Settings) -> None:
    from .ml.train import reselect, train

    out = Path(args.out) if args.out else settings.model_dir
    if args.thresholds_only:
        reselect(out)
    else:
        train(out, quick=args.quick)


def cmd_evaluate(args, settings: Settings) -> None:
    from .evaluation.report import evaluate

    evaluate(
        n_patients=args.patients,
        hours=args.hours,
        seed=args.seed,
        model_dir=Path(args.model_dir) if args.model_dir else settings.model_dir,
        reports_dir=settings.reports_dir,
        figures=not args.no_figures,
    )


def cmd_figures(args, settings: Settings) -> None:
    from .evaluation.figures import main as render_figures

    render_figures()


def cmd_bench(args, settings: Settings) -> None:
    """Measure live end-to-end latency on the running pipeline."""
    import numpy as np

    from .streaming import make_bus

    stop = threading.Event()
    if args.bus == "memory":  # spin up an in-process pipeline to measure
        from .services import run_processor, run_simulator

        bus = make_bus("memory", settings)
        threading.Thread(target=run_processor, daemon=True, args=(bus, settings),
                         kwargs=dict(stop=stop, from_beginning=True)).start()
        threading.Thread(target=run_simulator, daemon=True, args=(bus, settings),
                         kwargs=dict(n_patients=args.patients, speed=args.speed, event_rate=0.6, stop=stop)).start()
    else:
        bus = make_bus(args.bus, settings, "vitalwatch-bench")
    cons = bus.consumer([settings.topic_enriched, settings.topic_alerts], f"vitalwatch-bench-{uuid.uuid4().hex[:6]}")
    reading_ms, proc_ms, alert_ms, alert_emit_ms = [], [], [], []
    logging.info("warming up for %ds, then measuring for %ds ...", args.warmup, args.seconds)
    t_measure = time.monotonic() + args.warmup  # ignore start-up (model loading, consumer joins)
    t_end = t_measure + args.seconds
    t_first = None
    while time.monotonic() < t_end:
        msgs = cons.poll(2000, 0.5)
        if time.monotonic() < t_measure:
            continue
        for m in msgs:
            now = time.time()
            v = m.value or {}
            if m.topic == settings.topic_enriched and v.get("ingest_ts"):
                t_first = t_first or now
                reading_ms.append((now - v["ingest_ts"]) * 1000)
                if v.get("processed_at"):
                    proc_ms.append((v["processed_at"] - v["ingest_ts"]) * 1000)
            elif m.topic == settings.topic_alerts and v.get("reading_ingest_ts"):
                alert_ms.append((now - v["reading_ingest_ts"]) * 1000)
                if v.get("emitted_at"):
                    alert_emit_ms.append((v["emitted_at"] - v["reading_ingest_ts"]) * 1000)
    stop.set()
    cons.close()

    def summary(xs):
        if not xs:
            return None
        a = np.asarray(xs)
        return {"n": len(a), "p50": round(float(np.percentile(a, 50)), 2), "p95": round(float(np.percentile(a, 95)), 2),
                "p99": round(float(np.percentile(a, 99)), 2), "max": round(float(a.max()), 2)}

    span = time.time() - (t_first or time.time())
    out = {
        "bus": args.bus,
        "seconds": args.seconds,
        "throughput_readings_per_s": round(len(reading_ms) / span, 1) if span > 0 else None,
        "reading_end_to_end_ms": summary(reading_ms),
        "reading_processing_ms": summary(proc_ms),
        "alert_end_to_end_ms": summary(alert_ms),
        "alert_publish_ms": summary(alert_emit_ms),
    }
    print(json.dumps(out, indent=2))
    settings.reports_dir.mkdir(parents=True, exist_ok=True)
    path = settings.reports_dir / f"latency_{args.bus}.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    logging.info("saved %s", path)


# ---------------------------------------------------------------------- main


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="vitalwatch", description="Real-time patient vitals monitoring")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="create Kafka topics and MongoDB collections/indexes")
    s.add_argument("--skip-db", action="store_true")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("simulate", help="publish simulated ward vitals to vitals.raw")
    s.add_argument("--bus", default="kafka", choices=["kafka", "memory"])
    s.add_argument("--patients", type=int, default=24)
    s.add_argument("--speed", type=float, default=1.0, help="simulation speed-up factor")
    s.add_argument("--interval", type=float, default=5.0, help="seconds (sim-time) between readings")
    s.add_argument("--seed", type=int, default=42)
    s.add_argument("--event-rate", type=float, default=0.15, help="clinical events per patient per hour")
    s.set_defaults(fn=cmd_simulate)

    s = sub.add_parser("replay", help="stream recorded vitals (e.g. a public dataset) from CSV to vitals.raw")
    s.add_argument("csv")
    s.add_argument("--bus", default="kafka", choices=["kafka", "memory"])
    s.add_argument("--speed", type=float, default=1.0)
    s.add_argument("--map", action="append", default=[], metavar="FIELD=COLUMN",
                   help="column mapping, e.g. --map hr=HeartRate --map time=Time")
    s.set_defaults(fn=cmd_replay)

    s = sub.add_parser("process", help="run the stream processor (vitals.raw -> vitals.alerts)")
    s.add_argument("--bus", default="kafka", choices=["kafka", "memory"])
    s.add_argument("--detector", default="hybrid", choices=["threshold", "rules", "baseline", "iforest", "ml", "hybrid"])
    s.add_argument("--model-dir", default=None)
    s.add_argument("--group", default="vitalwatch-processor")
    s.set_defaults(fn=cmd_process)

    s = sub.add_parser("sink", help="store vitals and alerts in the NoSQL database")
    s.add_argument("--bus", default="kafka", choices=["kafka", "memory"])
    s.add_argument("--store", default="mongo", choices=["mongo", "memory"])
    s.set_defaults(fn=cmd_sink)

    s = sub.add_parser("dashboard", help="serve the ward dashboard")
    s.add_argument("--bus", default="kafka", choices=["kafka", "memory"])
    s.add_argument("--store", default="mongo", choices=["mongo", "memory"])
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=8000)
    s.set_defaults(fn=cmd_dashboard)

    s = sub.add_parser("demo", help="everything in one process, no Kafka/MongoDB needed")
    s.add_argument("--patients", type=int, default=24)
    s.add_argument("--speed", type=float, default=10.0)
    s.add_argument("--event-rate", type=float, default=0.3)
    s.add_argument("--seed", type=int, default=7)
    s.add_argument("--detector", default="hybrid", choices=["threshold", "rules", "baseline", "iforest", "ml", "hybrid"])
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--open", action="store_true", help="open the dashboard in a browser")
    s.set_defaults(fn=cmd_demo)

    s = sub.add_parser("train", help="train the anomaly models and choose thresholds")
    s.add_argument("--out", default=None)
    s.add_argument("--quick", action="store_true", help="small dataset, for smoke tests")
    s.add_argument("--thresholds-only", action="store_true", help="re-pick operating points without refitting")
    s.set_defaults(fn=cmd_train)

    s = sub.add_parser("evaluate", help="replay the held-out test ward through every detector")
    s.add_argument("--patients", type=int, default=48)
    s.add_argument("--hours", type=float, default=24.0)
    s.add_argument("--seed", type=int, default=301)
    s.add_argument("--model-dir", default=None)
    s.add_argument("--no-figures", action="store_true")
    s.set_defaults(fn=cmd_evaluate)

    s = sub.add_parser("figures", help="re-render evaluation figures from reports/figure_data.json")
    s.set_defaults(fn=cmd_figures)

    s = sub.add_parser("bench", help="measure live end-to-end latency")
    s.add_argument("--bus", default="kafka", choices=["kafka", "memory"])
    s.add_argument("--seconds", type=int, default=180)
    s.add_argument("--warmup", type=int, default=15, help="seconds ignored at the start")
    s.add_argument("--patients", type=int, default=48, help="(memory bus only)")
    s.add_argument("--speed", type=float, default=10.0, help="(memory bus only)")
    s.set_defaults(fn=cmd_bench)
    return p


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    _setup_logging(args.verbose)
    try:
        args.fn(args, Settings())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":  # pragma: no cover
    main(sys.argv[1:])
