from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.fixture
def modules(monkeypatch):
    root = Path(__file__).resolve().parent.parent / "provenance_robustness_tool"
    loaded = []
    for name in ("transform", "staged"):
        spec = importlib.util.spec_from_file_location(f"compat_{name}", root / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, spec.name, module)
        spec.loader.exec_module(module)
        loaded.append(module)
    return loaded


OLD_DYNAMIC_HELP = """
adynamicequalizer AVOptions:
   threshold <double> ..F.A....T. set threshold (from 0 to 100) (default 0)
   dfrequency <double> ..F.A....T. set frequency (from 2 to 1000000) (default 1000)
   dqfactor <double> ..F.A....T. set Q (from 0.001 to 1000) (default 1)
   tfrequency <double> ..F.A....T. set frequency (from 2 to 1000000) (default 1000)
   tqfactor <double> ..F.A....T. set Q (from 0.001 to 1000) (default 1)
   attack <double> ..F.A....T. set attack (from 0.01 to 2000) (default 20)
   release <double> ..F.A....T. set release (from 0.01 to 2000) (default 200)
   ratio <double> ..F.A....T. set ratio (from 0 to 30) (default 1)
   range <double> ..F.A....T. set range (from 1 to 200) (default 50)
   mode <int> ..F.A....T. set mode (from -1 to 1) (default cut)
     listen -1 ..F.A....T.
     cut 0 ..F.A....T.
     boost 1 ..F.A....T.
"""

OLD_AFIR_HELP = """
afir AVOptions:
   dry <float> ..F.A...... set dry (from 0 to 10) (default 1)
   wet <float> ..F.A...... set wet (from 0 to 10) (default 1)
   irfmt <int> ..F.A...... set format (from 0 to 1) (default input)
     mono 0 ..F.A......
     input 1 ..F.A......
"""

HAAS_HELP = """
haas AVOptions:
   left_delay <double> ..F.A...... set delay (from 0 to 40) (default 2.05)
   right_delay <double> ..F.A...... set delay (from 0 to 40) (default 2.12)
   side_gain <double> ..F.A...... set gain (from 0.015625 to 64) (default 1)
"""


@pytest.fixture
def legacy_manifest(modules, monkeypatch):
    core, staged = modules
    monkeypatch.setattr(core, "supports_audio_filter", lambda name: False)
    caps = {"filter_options": {
        "adynamicequalizer": staged.parse_filter_options(OLD_DYNAMIC_HELP),
        "afir": staged.parse_filter_options(OLD_AFIR_HELP),
        "haas": staged.parse_filter_options(HAAS_HELP),
    }}
    info = core.VideoInfo(1, 96, 160, 24, True, "h264", "aac", 48000, 128000, -24)
    ops, _ = staged.make_manifest(core, info, 42, 2, caps)
    return staged, caps, {op["id"]: op for op in ops}


def test_legacy_dynamic_eq_uses_advertised_cut_mode_and_manual_threshold(legacy_manifest):
    _, _, ops = legacy_manifest
    op = ops["dynamic_eq"]
    assert op["status"] == "pending"
    assert ":mode=cut" in op["audio"]
    assert "cutabove" not in op["audio"]
    assert ":auto=" not in op["audio"]
    assert "threshold=0:" not in op["audio"]
    assert op["compatibility_adjustments"]


def test_legacy_afir_omits_optional_precision(legacy_manifest):
    _, _, ops = legacy_manifest
    assert ops["room"]["status"] == "pending"
    assert "precision=" not in ops["room"]["graph"]
    assert "afir=dry=1:wet=1:irfmt=mono" in ops["room"]["graph"]


def test_haas_is_valid_and_isolated_from_other_phase_effects(legacy_manifest):
    staged, caps, ops = legacy_manifest
    assert "side_gain=0.02" in ops["haas"]["audio"]
    assert "haas=" not in ops["audio_phase_stereo"]["audio"]
    assert "allpass=" in ops["audio_phase_stereo"]["audio"]
    with pytest.raises(ValueError, match="outside supported range"):
        staged.compatible_filter(caps, "haas", {"side_gain": 0.01})


def test_unrecognized_modes_are_not_replaced_with_guessed_numbers(legacy_manifest):
    staged, caps, _ = legacy_manifest
    caps["filter_options"]["adynamicequalizer"]["mode"]["choices"] = {"listen": -1}
    with pytest.raises(ValueError, match="No compatible value"):
        staged.compatible_filter(caps, "adynamicequalizer", {"mode": "cutabove"},
                                 alternatives={"mode": ["cutabove", "cut"]})


@pytest.mark.parametrize("name", ["dynamic_eq", "haas", "room"])
def test_real_filter_compatibility_with_installed_ffmpeg(modules, name):
    if not shutil.which("ffmpeg"):
        pytest.skip("FFmpeg required")
    core, staged = modules
    caps = staged.capabilities(staged.Commands(30))
    info = core.VideoInfo(1, 96, 160, 24, True, "h264", "aac", 48000, 128000, -24)
    ops, _ = staged.make_manifest(core, info, 42, 2, caps)
    op = next(op for op in ops if op["id"] == name)
    filter_name = {"dynamic_eq": "adynamicequalizer", "haas": "haas", "room": "afir"}[name]
    if filter_name not in caps["filters"]:
        pytest.skip(f"FFmpeg lacks {filter_name}")
    assert op["status"] == "pending", op.get("reason")
    command = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
               "sine=frequency=440:sample_rate=48000:duration=1,aformat=channel_layouts=stereo"]
    if op["graph"]:
        command += ["-filter_complex", op["graph"], "-map", "[aout]"]
    else:
        command += ["-af", op["audio"]]
    result = subprocess.run(command + ["-f", "null", "-"], capture_output=True,
                            text=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("source", ["publish", "context", "legacy", "none"])
def test_summary_reads_actual_render_metadata(tmp_path, monkeypatch, source):
    path = Path(__file__).resolve().parent.parent / "scripts" / "summarize_pipeline_run.py"
    spec = importlib.util.spec_from_file_location("compat_summary", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "pipeline_summary.md"))
    run = tmp_path / "workdir" / "runs" / "test"
    (run / "publish").mkdir(parents=True)
    context = {"run_id": "test", "render": None}
    publish = {}
    if source == "publish":
        publish = {"metadata": {"render_path": "final.mp4"}}
    elif source == "context":
        context["render"] = {"path": "final.mp4"}
    elif source == "legacy":
        publish = {"video_path": "final.mp4"}
    (run / "context.json").write_text(json.dumps(context))
    (run / "publish" / "publish_manifest.json").write_text(json.dumps(publish))
    module.main()
    expected = "none" if source == "none" else "final.mp4"
    assert f"Render path: `{expected}`" in (tmp_path / "pipeline_summary.md").read_text()
