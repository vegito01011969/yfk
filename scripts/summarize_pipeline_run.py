from __future__ import annotations

import json
import os
from collections import Counter
from pathlib import Path
from typing import Any


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _count(value: Any) -> int:
    return len(value) if isinstance(value, list) else 0


def main() -> None:
    label = os.environ.get("PIPELINE_SUMMARY_LABEL", "Pipeline")
    summary_path = Path(os.environ.get("GITHUB_STEP_SUMMARY", "pipeline_summary.md"))
    context_paths = sorted(
        Path("workdir/runs").glob("*/context.json"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    if not context_paths:
        summary_path.open("a", encoding="utf-8").write(
            f"## {label}\n\nNo pipeline context was created.\n"
        )
        return

    context_path = context_paths[0]
    run_dir = context_path.parent
    context = _read_json(context_path)
    upload = _read_json(run_dir / "upload" / "youtube_upload.json")
    publish = _read_json(run_dir / "publish" / "publish_manifest.json")
    upload_metadata = upload.get("metadata") or {}
    upload_reason = (
        upload_metadata.get("reason") if isinstance(upload_metadata, dict) else None
    )
    download_summary = context.get("metadata", {}).get("download_summary") or {}

    trends = context.get("selected_trends") or []
    trend = trends[0] if trends else {}
    trend_metadata = trend.get("metadata") or {}
    selected_clips = context.get("selected_clips") or []
    downloaded = [
        video
        for video in context.get("analyzed_videos") or []
        if (video.get("local_path") or video.get("metadata", {}).get("download_backend"))
    ]
    primary_query = (
        trend_metadata.get("primary_search_query") or trend.get("title") or "unknown"
    )
    analyzed_count = _count(context.get("analyzed_videos"))
    render_path = (
        (publish.get("metadata") or {}).get("render_path")
        or (context.get("render") or {}).get("path")
        or publish.get("video_path") or context.get("final_video_path") or "none"
    )

    lines = [
        f"## {label}",
        "",
        f"- Run ID: `{context.get('run_id') or run_dir.name}`",
        f"- Search theme: `{trend.get('title') or 'unknown'}`",
        f"- Primary query: `{primary_query}`",
        f"- Candidate videos: `{_count(context.get('videos'))}`",
        f"- Analyzed/downloaded source videos: `{analyzed_count}` / `{len(downloaded)}`",
        f"- Selected clips: `{_count(selected_clips)}`",
        f"- Render path: `{render_path}`",
        f"- Upload status: `{upload.get('status') or 'not reached'}`",
    ]
    if upload_reason:
        lines.append(f"- Upload skip reason: `{upload_reason}`")
    transform_path = run_dir / "render" / "final_video.mp4.debug.json"
    if transform_path.exists():
        transform = _read_json(transform_path)
        counts = Counter(item.get("status", "pending") for item in transform.get("operations", []))
        lines.extend([
            "", "### Robustness Processing",
            f"- Status: `{transform.get('status', 'unknown')}`",
            f"- Meaningful visual/audio: `{transform.get('meaningful_visual', False)}` / "
            f"`{transform.get('meaningful_audio', False)}`",
            f"- Operation results: `{dict(counts)}`",
        ])
        for item in transform.get("operations", []):
            if item.get("status") != "applied":
                lines.append(f"- `{item.get('id')}`: `{item.get('status')}` — "
                             f"{str(item.get('reason') or 'Not yet attempted')[:240]}")
    if isinstance(download_summary, dict) and download_summary:
        lines.extend(
            [
                f"- Download backend: `{download_summary.get('backend') or 'unknown'}`",
                (
                    "- Download attempts/success/fail: "
                    f"`{download_summary.get('attempted_count', 0)}` / "
                    f"`{download_summary.get('downloaded_count', 0)}` / "
                    f"`{download_summary.get('failed_count', 0)}`"
                ),
                f"- Download failure counts: `{download_summary.get('failure_counts') or {}}`",
                f"- Download error counts: `{download_summary.get('error_counts') or {}}`",
            ]
        )
        sample_failures = download_summary.get("sample_failures")
        if isinstance(sample_failures, list) and sample_failures:
            lines.append("")
            lines.append("### Sample Download Failures")
            for item in sample_failures[:3]:
                if not isinstance(item, dict):
                    continue
                lines.append(
                    "- "
                    f"`{item.get('id')}` "
                    f"`{item.get('kind')}` "
                    f"`{item.get('error')}`"
                )
                stderr = str(item.get("stderr") or "").strip()
                if stderr:
                    lines.append(f"  - stderr: `{stderr[-240:]}`")
    if upload.get("video_id"):
        lines.append(f"- YouTube video ID: `{upload['video_id']}`")
    lines.append("")
    summary_path.open("a", encoding="utf-8").write("\n".join(lines))


if __name__ == "__main__":
    main()
