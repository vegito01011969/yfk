from __future__ import annotations

import json
import subprocess
from importlib import util
from pathlib import Path

import pytest

from viral_pipeline.config import Settings
from viral_pipeline.domain import (
    ClipCandidate,
    NarrationScript,
    PipelineContext,
    PublishPackage,
    RenderAsset,
    YouTubeVideo,
)
from viral_pipeline.source_history import SourceHistory
from viral_pipeline.stages import UploadYouTubeStage, _render_final_video


def source(video_id: str) -> YouTubeVideo:
    return YouTubeVideo(
        id=video_id, trend_id="theme", title=video_id,
        url=f"https://www.youtube.com/watch?v={video_id}",
    )


def test_only_published_sources_are_excluded(tmp_path):
    history = SourceHistory(tmp_path / "history.json")
    history.mark_videos_seen([source("one"), source("two"), source("three")], run_id="run")
    history.mark_videos_seen([source("failed")], run_id="run", stage="download_failed")
    assert history.seen_video_ids() == set()
    history.mark_videos_published(
        ["one", "one"], run_id="run", upload_id="upload", published_at="timestamp",
    )
    history.mark_videos_seen([source("one")], run_id="later", stage="download_failed")
    history.mark_videos_published(
        ["one"], run_id="later", upload_id="other", published_at="later",
    )
    assert history.seen_video_ids() == {"one"}
    assert history._data()["videos"]["one"]["publication"] == {
        "run_id": "run", "upload_id": "upload", "published_at": "timestamp",
    }


def test_legacy_history_stays_excluded_without_claiming_publication(tmp_path):
    path = tmp_path / "history.json"
    path.write_text(json.dumps({
        "videos": {"old": {"stage": "downloaded"}, "failed": {"stage": "download_failed"}},
        "queries": {"chess::en": {"run_count": 3}},
    }))
    history = SourceHistory(path)
    assert history.seen_video_ids() == {"old", "failed"}
    history.mark_videos_seen([source("new")], run_id="run")
    data = json.loads(path.read_text())
    assert data["version"] == 2
    assert data["videos"]["old"]["legacy_excluded"] is True
    assert "publication" not in data["videos"]["old"]
    assert history.seen_video_ids() == {"old", "failed"}
    assert history.query_stats("chess", "en")["run_count"] == 3


@pytest.mark.parametrize("domain", [
    "kids_funny", "football", "basketball", "tennis", "formula1", "cricket",
    "volleyball", "wwe", "inappropriate", "chess",
])
def test_successful_upload_excludes_only_rendered_sources(tmp_path, monkeypatch, domain):
    settings = Settings(
        _env_file=None, content_domain=domain, enable_youtube_upload=True,
        apply_provenance_transform=False,
        youtube_upload_expected_channel_id="channel",
        source_history_path=tmp_path / "history.json",
    )
    history = SourceHistory(settings.source_history_path)
    history.mark_videos_seen([source("one"), source("two"), source("three")], run_id="run")
    render = tmp_path / "final.mp4"
    render.write_bytes(b"test")
    context = PipelineContext(
        run_id="run", workdir=tmp_path,
        selected_clips=[ClipCandidate(
            id="clip", video_id="one", trend_id="theme", title="clip",
            start_seconds=0, end_seconds=5,
        )],
        render=RenderAsset(
            path=render, provider="ffmpeg", metadata={"source_video_ids": ["one", "one"]},
        ),
        publish_package=PublishPackage(
            path=tmp_path / "publish.json", title="title", description="description",
            tags=[],
            metadata={"render_path": str(render)},
        ),
    )
    monkeypatch.setattr("viral_pipeline.stages._authenticated_youtube_service", lambda _: object())
    monkeypatch.setattr("viral_pipeline.stages._validate_expected_upload_channel", lambda *_: {})
    calls = []

    def upload(**kwargs):
        calls.append(kwargs)
        return {"id": "published-video"}

    monkeypatch.setattr("viral_pipeline.stages._upload_video", upload)
    stage = UploadYouTubeStage(settings)
    stage.run(context)
    assert history.seen_video_ids() == {"one"}
    saved = history._data()["videos"]["one"]["publication"]
    assert saved["upload_id"] == "published-video"
    # Simulate history persistence failing after the upload result was saved.
    settings.source_history_path.unlink()
    context.youtube_upload = None
    stage.run(context)
    assert len(calls) == 1
    assert history._data()["videos"]["one"]["publication"] == saved


@pytest.mark.parametrize("failure", ["exception", "missing_id", "disabled"])
def test_upload_without_confirmation_does_not_publish(tmp_path, monkeypatch, failure):
    settings = Settings(
        _env_file=None, enable_youtube_upload=failure != "disabled",
        apply_provenance_transform=False,
        youtube_upload_expected_channel_id="channel",
        source_history_path=tmp_path / "history.json",
    )
    render = tmp_path / "final.mp4"
    render.write_bytes(b"test")
    context = PipelineContext(
        run_id="run", workdir=tmp_path,
        selected_clips=[ClipCandidate(
            id="clip", video_id="one", trend_id="theme", title="clip",
            start_seconds=0, end_seconds=5,
        )],
        render=RenderAsset(path=render, provider="ffmpeg", metadata={"source_video_ids": ["one"]}),
        publish_package=PublishPackage(
            path=tmp_path / "publish.json", title="title", description="description",
            tags=[],
            metadata={"render_path": str(render)},
        ),
    )
    monkeypatch.setattr("viral_pipeline.stages._authenticated_youtube_service", lambda _: object())
    monkeypatch.setattr("viral_pipeline.stages._validate_expected_upload_channel", lambda *_: {})

    def upload(**kwargs):
        if failure == "exception":
            raise RuntimeError("upload failed")
        return {}

    monkeypatch.setattr("viral_pipeline.stages._upload_video", upload)
    if failure == "disabled":
        UploadYouTubeStage(settings).run(context)
    else:
        with pytest.raises(RuntimeError):
            UploadYouTubeStage(settings).run(context)
    assert SourceHistory(settings.source_history_path).seen_video_ids() == set()


def test_render_records_only_sources_with_usable_clip_files(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, apply_provenance_transform=False)
    valid_path = tmp_path / "clip.mp4"
    valid_path.write_bytes(b"test")
    context = PipelineContext(
        run_id="run", workdir=tmp_path,
        script=NarrationScript(title="title", hook="hook", body=[], outro="outro"),
        selected_clips=[
            ClipCandidate(
                id="usable", video_id="one", trend_id="theme", title="clip",
                path=valid_path, start_seconds=0, end_seconds=5,
            ),
            ClipCandidate(
                id="missing", video_id="two", trend_id="theme", title="clip",
                path=tmp_path / "missing.mp4", start_seconds=0, end_seconds=5,
            ),
        ],
    )

    def normalize(source, destination, settings):
        destination.write_bytes(b"test")

    def render(command, settings):
        (tmp_path / "stitched_video.mp4").write_bytes(b"test")

    monkeypatch.setattr("viral_pipeline.stages._normalize_clip_for_render", normalize)
    monkeypatch.setattr("viral_pipeline.stages._run_render_command", render)
    assert _render_final_video(context, settings, tmp_path).exists()
    assert context.metadata["render_source_video_ids"] == ["one"]
    assert not (tmp_path / "history.json").exists()


@pytest.mark.parametrize("recovery_fails", [False, True, "timeout"])
def test_retry_wrapper_recovers_confirmed_upload_without_new_run(
    tmp_path, monkeypatch, recovery_fails,
):
    scripts_dir = Path(__file__).resolve().parent.parent / "scripts"
    spec = util.spec_from_file_location(
        "retry_history_test", scripts_dir / "run_pipeline_until_upload.py",
    )
    module = util.module_from_spec(spec)
    monkeypatch.syspath_prepend(str(scripts_dir))
    spec.loader.exec_module(module)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PIPELINE_UPLOAD_ATTEMPTS", "3")
    monkeypatch.setenv("PIPELINE_REQUIRE_UPLOAD", "true")
    monkeypatch.setenv("YOUTUBE_UPLOAD_ALLOW_DUPLICATE", "true")
    settings = Settings(
        _env_file=None, enable_youtube_upload=True,
        apply_provenance_transform=False,
        youtube_upload_expected_channel_id="channel",
        source_history_path=tmp_path / "history.json",
    )
    run_dir = tmp_path / "workdir" / "runs" / "run"
    run_dir.mkdir(parents=True)
    render = run_dir / "final.mp4"
    render.write_bytes(b"test")
    context = PipelineContext(
        run_id="run", workdir=run_dir,
        selected_clips=[ClipCandidate(
            id="clip", video_id="one", trend_id="theme", title="clip",
            start_seconds=0, end_seconds=5,
        )],
        render=RenderAsset(path=render, provider="ffmpeg", metadata={"source_video_ids": ["one"]}),
        publish_package=PublishPackage(
            path=run_dir / "publish.json", title="title", description="description", tags=[],
            metadata={"render_path": str(render)},
        ),
    )
    monkeypatch.setattr("viral_pipeline.stages._authenticated_youtube_service", lambda _: object())
    monkeypatch.setattr("viral_pipeline.stages._validate_expected_upload_channel", lambda *_: {})
    uploads = []

    def upload(**kwargs):
        uploads.append(kwargs)
        return {"id": "published-video"}

    monkeypatch.setattr("viral_pipeline.stages._upload_video", upload)
    real_write = SourceHistory._write

    def fail_write(self, data):
        raise OSError("history write failed")

    fresh_runs = []

    class FailedAttempt:
        def __init__(self, command, **kwargs):
            fresh_runs.append(command)

        def wait(self, **kwargs):
            # Runner persisted context before the upload stage, not after its failure.
            (run_dir / "context.json").write_text(context.model_dump_json())
            monkeypatch.setattr(SourceHistory, "_write", fail_write)
            with pytest.raises(OSError, match="history write failed"):
                UploadYouTubeStage(settings).run(context)
            return 1

    recoveries = []

    def recover(command, *, env, **kwargs):
        recoveries.append(command)
        assert command == [
            "viral-pipeline", "run", "--run-id", "run", "--stage", "upload_youtube",
        ]
        assert env["YOUTUBE_UPLOAD_ALLOW_DUPLICATE"] == "false"
        if recovery_fails == "timeout":
            raise subprocess.TimeoutExpired(command, 60)
        if recovery_fails:
            return subprocess.CompletedProcess(command, 1)
        monkeypatch.setattr(SourceHistory, "_write", real_write)
        restored = PipelineContext.model_validate_json((run_dir / "context.json").read_text())
        recovery_settings = settings.model_copy(update={"youtube_upload_allow_duplicate": False})
        UploadYouTubeStage(recovery_settings).run(restored)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(module.subprocess, "Popen", FailedAttempt)
    monkeypatch.setattr(module.subprocess, "run", recover)
    if recovery_fails:
        with pytest.raises(SystemExit, match="refusing a fresh attempt"):
            module.main()
    else:
        module.main()
        assert SourceHistory(settings.source_history_path).seen_video_ids() == {"one"}
    assert len(fresh_runs) == len(recoveries) == len(uploads) == 1


@pytest.mark.parametrize("status", ["running", "failed"])
def test_wrapper_resumes_interrupted_transform_but_does_not_repeat_failed_traversal(
    tmp_path, monkeypatch, status,
):
    scripts_dir = Path(__file__).resolve().parent.parent / "scripts"
    spec = util.spec_from_file_location(
        "retry_transform_test", scripts_dir / "run_pipeline_until_upload.py",
    )
    module = util.module_from_spec(spec)
    monkeypatch.syspath_prepend(str(scripts_dir))
    spec.loader.exec_module(module)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PIPELINE_UPLOAD_ATTEMPTS", "3")
    monkeypatch.setenv("PIPELINE_REQUIRE_UPLOAD", "true")
    run_dir = tmp_path / "workdir" / "runs" / "run"
    cp = run_dir / "render" / "transform_checkpoints"
    cp.mkdir(parents=True)
    (cp / "progress.json").write_text(json.dumps({"status": status}))
    context = {"run_id": "run", "workdir": str(run_dir)}
    commands = []

    class Attempt:
        def __init__(self, command, **kwargs):
            commands.append(command)

        def wait(self, **kwargs):
            if len(commands) == 2:
                context["youtube_upload"] = {"status": "uploaded", "video_id": "confirmed"}
            (run_dir / "context.json").write_text(json.dumps(context))
            return 0 if len(commands) == 2 else 1

    monkeypatch.setattr(module.subprocess, "Popen", Attempt)
    if status == "failed":
        with pytest.raises(SystemExit, match="Robustness traversal"):
            module.main()
        assert commands == [["viral-pipeline", "run", "--no-resume"]]
    else:
        module.main()
        assert commands == [
            ["viral-pipeline", "run", "--no-resume"],
            ["viral-pipeline", "run", "--run-id", "run"],
        ]
