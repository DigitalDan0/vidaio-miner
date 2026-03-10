from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Summarize Vidaio request audit logs.")
    parser.add_argument(
        "--log-dir",
        default=str(Path(__file__).resolve().parents[1] / "logs" / "request_audit"),
        help="Directory containing daily JSONL audit files.",
    )
    parser.add_argument(
        "--date",
        help="Specific date to review in YYYY-MM-DD format. Defaults to latest file.",
    )
    parser.add_argument(
        "--latest",
        type=int,
        default=1,
        help="How many latest daily files to review when --date is omitted.",
    )
    return parser.parse_args()


def load_paths(log_dir: Path, date: str | None, latest: int) -> list[Path]:
    if date:
        path = log_dir / f"{date}.jsonl"
        return [path] if path.exists() else []
    return sorted(log_dir.glob("*.jsonl"))[-latest:]


def load_events(paths: list[Path]) -> list[dict]:
    events: list[dict] = []
    for path in paths:
        with path.open(encoding="utf-8") as handle:
            for raw_line in handle:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return events


def fmt_avg(values: list[float]) -> str:
    return f"{mean(values):.2f}s" if values else "-"


def main() -> None:
    args = parse_args()
    log_dir = Path(args.log_dir)
    paths = load_paths(log_dir, args.date, args.latest)

    if not paths:
        print("No audit files found.")
        return

    print("Files")
    for path in paths:
        print(f"  {path}")
    print()

    events = load_events(paths)
    if not events:
        print("No events found.")
        return

    upscaler_events = [event for event in events if event.get("component") == "upscaler"]
    completed = [event for event in upscaler_events if event.get("event") == "upscaler_request_completed"]
    failed = [
        event for event in upscaler_events
        if event.get("event") in {"upscaler_request_failed", "upscaler_request_rejected"}
    ]

    print("Totals")
    print(f"  upscaler completed: {len(completed)}")
    print(f"  upscaler failed: {len(failed)}")
    print(f"  miner completed: {sum(event.get('event') == 'miner_request_completed' for event in events)}")
    print(f"  miner failed: {sum(event.get('event') in {'miner_request_failed', 'miner_request_exception'} for event in events)}")
    print()

    by_group: dict[tuple[str, str], list[dict]] = defaultdict(list)
    failure_counts: Counter[tuple[str, str]] = Counter()
    for event in completed:
        key = (str(event.get("validator_uid")), str(event.get("task_type")))
        by_group[key].append(event)
    for event in failed:
        key = (str(event.get("validator_uid")), str(event.get("task_type")))
        failure_counts[key] += 1

    print("By validator/task")
    for key in sorted(set(by_group) | set(failure_counts)):
        group = by_group.get(key, [])
        elapsed = [event.get("elapsed_seconds") for event in group if isinstance(event.get("elapsed_seconds"), (int, float))]
        step2 = [event.get("step2_seconds") for event in group if isinstance(event.get("step2_seconds"), (int, float))]
        download = [event.get("download_seconds") for event in group if isinstance(event.get("download_seconds"), (int, float))]
        within_60 = sum(value <= 60 for value in elapsed)
        within_100 = sum(value <= 100 for value in elapsed)
        print(
            f"  uid={key[0]} task={key[1]} ok={len(group)} fail={failure_counts[key]} "
            f"avg_total={fmt_avg(elapsed)} avg_step2={fmt_avg(step2)} avg_download={fmt_avg(download)} "
            f"<=60s={within_60} <=100s={within_100}"
        )
    print()

    if failed:
        print("Failure reasons")
        reasons = Counter(
            (
                event.get("stage", "unknown"),
                event.get("error_type", event.get("event")),
            )
            for event in failed
        )
        for (stage, error_type), count in reasons.most_common():
            print(f"  stage={stage} error={error_type}: {count}")
        print()

    if completed:
        print("Slowest completed requests")
        slowest = sorted(
            completed,
            key=lambda event: event.get("elapsed_seconds", 0),
            reverse=True,
        )[:10]
        for event in slowest:
            print(
                f"  {event.get('ts')} uid={event.get('validator_uid')} task={event.get('task_type')} "
                f"elapsed={event.get('elapsed_seconds')}s step2={event.get('step2_seconds')}s "
                f"download={event.get('download_seconds')}s request_id={event.get('request_id')}"
            )


if __name__ == "__main__":
    main()
