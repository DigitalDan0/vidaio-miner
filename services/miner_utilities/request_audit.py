from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


AUDIT_LOG_DIR = Path(
    os.getenv(
        "VIDAIO_AUDIT_DIR",
        str(Path(__file__).resolve().parents[2] / "logs" / "request_audit"),
    )
)


def append_audit_log(event: str, component: str, **fields: Any) -> None:
    try:
        AUDIT_LOG_DIR.mkdir(parents=True, exist_ok=True)
        record = {
            "ts": datetime.now().isoformat(timespec="milliseconds"),
            "component": component,
            "event": event,
            **{key: value for key, value in fields.items() if value is not None},
        }
        log_path = AUDIT_LOG_DIR / f"{datetime.now():%Y-%m-%d}.jsonl"
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")
    except Exception:
        # Logging should never break request handling.
        return


def url_host(url: str | None) -> str | None:
    if not url:
        return None
    return urlsplit(url).netloc or None


def ffprobe_video(path: str | Path) -> dict[str, Any]:
    file_path = Path(path)
    metadata: dict[str, Any] = {
        "file_size_bytes": file_path.stat().st_size if file_path.exists() else None,
    }

    if not file_path.exists():
        metadata["probe_error"] = "file_missing"
        return metadata

    command = [
        "ffprobe",
        "-v", "error",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(file_path),
    ]

    try:
        process = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        payload = json.loads(process.stdout)
        streams = payload.get("streams") or []
        format_info = payload.get("format") or {}
        video_stream = next(
            (stream for stream in streams if stream.get("codec_type") == "video"),
            {},
        )

        raw_rate = video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate")
        frame_rate = None
        if raw_rate and raw_rate != "0/0":
            numerator, denominator = raw_rate.split("/", 1)
            if float(denominator):
                frame_rate = round(float(numerator) / float(denominator), 3)

        duration_value = video_stream.get("duration") or format_info.get("duration")
        metadata.update(
            {
                "width": video_stream.get("width"),
                "height": video_stream.get("height"),
                "codec_name": video_stream.get("codec_name"),
                "duration_seconds": round(float(duration_value), 3)
                if duration_value
                else None,
                "frame_rate": frame_rate,
                "bit_rate": int(video_stream["bit_rate"])
                if str(video_stream.get("bit_rate", "")).isdigit()
                else None,
            }
        )
    except Exception as exc:
        metadata["probe_error"] = str(exc)

    return metadata
