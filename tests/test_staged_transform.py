from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest


@pytest.fixture
def modules(monkeypatch):
    root = Path(__file__).resolve().parent.parent / "provenance_robustness_tool"
    loaded = []
    for filename in ("transform", "staged"):
        spec = importlib.util.spec_from_file_location(
            f"test_{filename}_module", root / f"{filename}.py",
        )
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, spec.name, module)
        spec.loader.exec_module(module)
        loaded.append(module)
    return loaded


@pytest.fixture
def simulated(modules, tmp_path, monkeypatch):
    core, staged = modules
    original = tmp_path / "original.mp4"
    original.write_bytes(b"original")
    output = tmp_path / "final.mp4"
    checkpoint = tmp_path / "checkpoints"
    info = core.VideoInfo(2, 96, 160, 24, True, "h264", "aac")
    monkeypatch.setattr(core, "inspect_video", lambda _: info)
    monkeypatch.setattr(staged, "capabilities", lambda _: {"filters": [], "encoders": []})
    ops = [staged.operation("video", "visual"), staged.operation("audio", "audio"),
           staged.operation("delivery", "delivery")]
    monkeypatch.setattr(staged, "make_manifest", lambda *_: (ops, {}))
    calls = []

    def transcode(op, source, destination, *args):
        calls.append(op["id"])
        destination.write_bytes(source.read_bytes() + op["id"].encode())

    monkeypatch.setattr(staged, "transcode", transcode)
    monkeypatch.setattr(staged, "validate_candidate", lambda *args: {"decoded_changed": True})

    def run():
        return staged.run_staged(core, original, output, checkpoint, 42, 2, 300)

    return staged, ops, calls, original, output, checkpoint, run


def test_checkpoint_success_and_idempotent_resume(simulated):
    staged, ops, calls, original, output, checkpoint, run = simulated
    assert run() == 0
    assert calls == ["video", "audio", "delivery"]
    assert len(list(checkpoint.glob("candidate_*"))) == 1
    report = json.loads(output.with_suffix(".mp4.debug.json").read_text())
    assert report["output_hash"] == staged.digest(output)
    assert run() == 0
    assert calls == ["video", "audio", "delivery"]


def test_interruption_resumes_without_repeating_completed_work(simulated, monkeypatch):
    staged, ops, calls, original, output, checkpoint, run = simulated
    real = staged.transcode

    def interrupted(op, *args):
        if op["id"] == "audio":
            raise KeyboardInterrupt()
        return real(op, *args)

    monkeypatch.setattr(staged, "transcode", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run()
    state = json.loads((checkpoint / "progress.json").read_text())
    assert state["operations"][0]["status"] == "applied"
    assert state["operations"][1]["status"] == "running"
    monkeypatch.setattr(staged, "transcode", real)
    assert run() == 0
    assert calls == ["video", "audio", "delivery"]


@pytest.mark.parametrize("failure", ["timeout", "invalid", "unsupported"])
def test_failed_optional_work_preserves_checkpoint(simulated, monkeypatch, failure):
    staged, ops, calls, original, output, checkpoint, run = simulated
    real = staged.transcode
    optional = staged.operation("optional", "visual")
    ops.insert(1, optional)
    if failure == "unsupported":
        optional["requires"] = ["does_not_exist"]

    def fail_optional(op, *args):
        if op["id"] == "optional":
            error = staged.OperationTimeout if failure == "timeout" else ValueError
            raise error("injected failure")
        return real(op, *args)

    monkeypatch.setattr(staged, "transcode", fail_optional)
    assert run() == 0
    state = json.loads((checkpoint / "progress.json").read_text())
    expected = {"timeout": "timed_out", "invalid": "failed", "unsupported": "unsupported"}
    assert state["operations"][1]["status"] == expected[failure]
    assert output.read_bytes() == b"originalvideoaudiodelivery"


@pytest.mark.parametrize("category", ["visual", "audio"])
def test_no_meaningful_processing_blocks_delivery(simulated, monkeypatch, category):
    staged, ops, calls, original, output, checkpoint, run = simulated
    monkeypatch.setattr(staged, "validate_candidate", lambda *args: {
        "decoded_changed": args[-1] != category,
    })
    assert run() == 1
    assert not output.exists()
    assert calls == ["video", "audio"]


def test_changed_input_rejects_checkpoint(simulated):
    staged, ops, calls, original, output, checkpoint, run = simulated
    run()
    original.write_bytes(b"changed")
    with pytest.raises(ValueError, match="identity mismatch"):
        run()


def test_corrupt_checkpoint_is_rejected(simulated):
    staged, ops, calls, original, output, checkpoint, run = simulated
    assert run() == 0
    state = json.loads((checkpoint / "progress.json").read_text())
    Path(state["checkpoint"]).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="missing or corrupt"):
        run()


def test_low_disk_space_blocks_output_without_losing_original(simulated, monkeypatch):
    from types import SimpleNamespace

    staged, ops, calls, original, output, checkpoint, run = simulated
    monkeypatch.setattr(staged.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    assert run() == 1
    assert not output.exists()
    assert original.read_bytes() == b"original"
    assert calls == []


def test_progress_write_failure_does_not_destroy_checkpoint(simulated, monkeypatch):
    staged, ops, calls, original, output, checkpoint, run = simulated
    real = staged.atomic_json

    def fail_commit(path, state):
        if any(op["status"] == "applied" for op in state["operations"]):
            raise OSError("disk write failed")
        real(path, state)

    monkeypatch.setattr(staged, "atomic_json", fail_commit)
    with pytest.raises(OSError, match="disk write failed"):
        run()
    persisted = json.loads((checkpoint / "progress.json").read_text())
    assert Path(persisted["checkpoint"]).exists()
    monkeypatch.setattr(staged, "atomic_json", real)
    assert run() == 0


def test_process_timeout_is_bounded(modules):
    _, staged = modules
    with pytest.raises(staged.OperationTimeout):
        staged.Commands(0.05).run([sys.executable, "-c", "import time; time.sleep(30)"])


def test_timeout_kills_descendants_after_parent_exits(modules):
    _, staged = modules
    child_code = "import time; time.sleep(3)"
    parent_code = (
        f"import subprocess,sys; subprocess.Popen([sys.executable, '-c', {child_code!r}])"
    )
    started = time.monotonic()
    with pytest.raises(staged.OperationTimeout):
        staged.Commands(0.4).run([sys.executable, "-c", parent_code])
    assert time.monotonic() - started < 2.5


@pytest.mark.parametrize("drain_stalls", [False, True])
def test_timeout_cleanup_is_bounded_even_with_exited_leader(modules, monkeypatch, drain_stalls):
    import io

    _, staged = modules
    killed = []
    waits = []
    drains = []

    class ExitedLeader:
        pid = 2468
        stdout = io.BytesIO()
        stderr = io.BytesIO()

        def communicate(self, *, timeout):
            assert timeout is not None
            drains.append(timeout)
            if len(drains) == 1 or drain_stalls:
                raise subprocess.TimeoutExpired("fixture", timeout)
            return "", ""

        def poll(self):
            return 0

        def wait(self, *, timeout):
            waits.append(timeout)
            raise subprocess.TimeoutExpired("fixture", timeout)

    process = ExitedLeader()
    monkeypatch.setattr(staged.subprocess, "Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr(staged.os, "killpg", lambda pid, sig: killed.append(pid))
    with pytest.raises(staged.OperationTimeout):
        staged.Commands(0.5).run(["fixture"])
    assert killed == [2468]
    assert len(drains) == 2
    assert drains[1] == 1
    assert waits == ([1] if drain_stalls else [])
    if drain_stalls:
        assert process.stdout.closed and process.stderr.closed


def test_audio_sanity_rejects_nonfinite_samples(modules):
    import array

    _, staged = modules
    with pytest.raises(ValueError, match="non-finite"):
        staged.audio_stats(array.array("f", [float("nan")]).tobytes())


@pytest.fixture
def resumable_assembly(tmp_path, monkeypatch):
    from viral_pipeline.config import Settings
    from viral_pipeline.domain import (
        ClipCandidate,
        NarrationScript,
        PipelineContext,
        VoiceoverAsset,
    )
    from viral_pipeline.stages import _render_final_video

    settings = Settings(_env_file=None, apply_provenance_transform=True, render_mode="narrated")
    clip_path = tmp_path / "clip.mp4"
    clip_path.write_bytes(b"source")
    previous = tmp_path / "pre_provenance_final_video.mp4"
    voice = tmp_path / "voice.wav"
    voice.write_bytes(b"voice")
    context = PipelineContext(
        run_id="run", workdir=tmp_path,
        script=NarrationScript(title="title", hook="hook", body=[], outro="outro"),
        voiceover=VoiceoverAsset(path=voice, provider="test"),
        selected_clips=[ClipCandidate(
            id="clip", video_id="one", trend_id="theme", title="clip", path=clip_path,
            start_seconds=0, end_seconds=5,
        )],
    )
    inputs = []

    def transform(path, *_):
        inputs.append(path)
        if path != previous:
            path.replace(previous)
        return tmp_path / "final_video.mp4"

    monkeypatch.setattr("viral_pipeline.stages._apply_provenance_transform_if_enabled", transform)
    monkeypatch.setattr("viral_pipeline.stages._normalize_clip_for_render",
                        lambda src, dst, _: dst.write_bytes(b"normalized"))
    monkeypatch.setattr("viral_pipeline.stages._run_render_command",
                        lambda command, _: Path(command[-1]).write_bytes(b"stitched"))
    monkeypatch.setattr("viral_pipeline.stages._mux_voiceover",
                        lambda src, voice, dst, _: dst.write_bytes(b"assembled"))
    _render_final_video(context, settings, tmp_path)
    inputs.clear()
    return settings, context, inputs, clip_path, previous


def test_assembly_resume_reuses_original_and_rejects_changed_clips(resumable_assembly, tmp_path):
    from viral_pipeline.stages import _render_final_video

    settings, context, inputs, clip_path, previous = resumable_assembly
    assert _render_final_video(context, settings, tmp_path).name == "final_video.mp4"
    assert inputs == [previous]
    clip_path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="Assembly inputs changed"):
        _render_final_video(context, settings, tmp_path)


@pytest.mark.parametrize(("name", "value"), [
    ("render_width", 640), ("render_height", 1136), ("render_fps", 24),
    ("render_mode", "numbered_compilation"), ("render_intro_seconds", 3),
    ("render_outro_seconds", 3), ("content_label", "Changed"),
    ("max_clip_seconds", 15), ("enable_voiceover", True),
])
def test_assembly_resume_rejects_changed_render_settings(resumable_assembly, tmp_path, name, value):
    from viral_pipeline.stages import _render_final_video

    settings, context, inputs, _, _ = resumable_assembly
    setattr(settings, name, value)
    with pytest.raises(ValueError, match="Assembly inputs changed"):
        _render_final_video(context, settings, tmp_path)
    assert inputs == []


@pytest.mark.parametrize("change", ["bytes", "path", "removed"])
def test_assembly_resume_rejects_changed_voiceover(resumable_assembly, tmp_path, change):
    from viral_pipeline.stages import _render_final_video

    settings, context, inputs, _, _ = resumable_assembly
    if change == "bytes":
        context.voiceover.path.write_bytes(b"different voice")
    elif change == "path":
        new_path = tmp_path / "other.wav"
        new_path.write_bytes(b"voice")
        context.voiceover.path = new_path
    else:
        context.voiceover = None
    with pytest.raises(ValueError, match="Assembly inputs changed"):
        _render_final_video(context, settings, tmp_path)
    assert inputs == []


@pytest.mark.parametrize("invalid", ["missing", "visual", "audio", "hash", "failed"])
def test_upload_gate_rejects_unvalidated_media(tmp_path, monkeypatch, invalid):
    from viral_pipeline.config import Settings
    from viral_pipeline.domain import ClipCandidate, PipelineContext, PublishPackage
    from viral_pipeline.stages import UploadYouTubeStage

    settings = Settings(
        _env_file=None, enable_youtube_upload=True, apply_provenance_transform=True,
        youtube_upload_expected_channel_id="channel",
    )
    media = tmp_path / "final.mp4"
    media.write_bytes(b"test")
    report = {
        "status": "failed" if invalid == "failed" else "completed",
        "meaningful_visual": invalid != "visual",
        "meaningful_audio": invalid != "audio",
        "input_info": {"has_audio": True},
        "output_hash": "stale" if invalid == "hash" else hashlib.sha256(b"test").hexdigest(),
    }
    if invalid != "missing":
        media.with_suffix(".mp4.debug.json").write_text(json.dumps(report))
    context = PipelineContext(
        run_id="gate", workdir=tmp_path,
        selected_clips=[ClipCandidate(
            id="clip", video_id="one", trend_id="theme", title="clip",
            start_seconds=0, end_seconds=5,
        )],
        publish_package=PublishPackage(
            path=tmp_path / "publish.json", title="test", description="test", tags=[],
            metadata={"render_path": str(media)},
        ),
    )

    def unexpected_auth(_):
        raise AssertionError("Unvalidated media must be rejected before authentication")

    monkeypatch.setattr("viral_pipeline.stages._authenticated_youtube_service", unexpected_auth)
    with pytest.raises((RuntimeError, FileNotFoundError)):
        UploadYouTubeStage(settings).run(context)


def test_all_workflows_require_staged_processing():
    workflows = Path(__file__).resolve().parent.parent / ".github" / "workflows"
    files = [p for p in workflows.glob("*.yml") if p.name != "ci.yml"]
    assert len(files) == 10
    for path in files:
        content = path.read_text()
        assert "timeout-minutes: 180" in content
        assert "timeout-minutes: 150" in content
        assert 'PIPELINE_ATTEMPT_TIMEOUT_SECONDS: "7200"' in content
        assert 'PROVENANCE_OPERATION_TIMEOUT_SECONDS: "300"' in content
        assert 'PROVENANCE_TRANSFORM_FAIL_OPEN: "false"' in content
        assert "PROVENANCE_TRANSFORM_TIMEOUT_SECONDS" not in content


@pytest.mark.parametrize("has_audio", [True, False])
def test_real_staged_media_and_resume(modules, tmp_path, has_audio):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg required")
    core, staged = modules
    original, output = tmp_path / "input.mp4", tmp_path / "output.mp4"
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i",
        "color=c=0x305060:s=320x568:r=24:d=4,"
        "drawbox=x=40:y=60:w=140:h=180:color=0x90c080:t=fill,"
        "drawbox=x=120:y=320:w=100:h=100:color=0xc09070:t=fill",
    ]
    if has_audio:
        command += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=4"]
    command += ["-c:v", "libx264", "-c:a", "aac", "-shortest", str(original)]
    subprocess.run(command, check=True, capture_output=True, timeout=30)
    assert staged.run_staged(core, original, output, tmp_path / "cp", 42, 2, 30) == 0
    report = json.loads(output.with_suffix(".mp4.debug.json").read_text())
    assert report["meaningful_visual"]
    assert report["meaningful_audio"] == has_audio
    assert report["operations"][-1]["status"] == "applied"
    assert all(op["validation"]["ssim"] >= 0.68 for op in report["operations"]
               if op["status"] == "applied")
    assert staged.run_staged(core, original, output, tmp_path / "cp", 42, 2, 30) == 0


def test_real_media_quality_rejection_is_not_bypassed(modules, tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg required")
    core, staged = modules
    original, candidate = tmp_path / "original.mp4", tmp_path / "candidate.mp4"
    for path, color in ((original, "0x90c080"), (candidate, "black")):
        subprocess.run([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s=320x568:r=24:d=1",
            "-c:v", "libx264", str(path),
        ], check=True, capture_output=True, timeout=30)
    info = core.VideoInfo(1, 320, 568, 24, False, "h264", None)
    with pytest.raises(ValueError, match="Cumulative visual similarity failed"):
        staged.validate_candidate(original, original, candidate, staged.Commands(30),
                                  info, 1.0, "visual")
