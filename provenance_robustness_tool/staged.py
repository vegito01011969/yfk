"""Bounded operations, durable same-job checkpoints, and fail-closed publication checks."""
from __future__ import annotations

import array
import hashlib
import json
import math
import os
import random
import re
import shutil
import signal
import subprocess
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any


class OperationTimeout(RuntimeError):
    pass


class Commands:
    def __init__(self, seconds: float) -> None:
        self.deadline = time.monotonic() + seconds

    def run(self, args: list[str], *, binary: bool = False) -> Any:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise OperationTimeout("Operation execution/validation deadline reached")
        process = subprocess.Popen(
            args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=not binary, start_new_session=True,
        )
        try:
            stdout, stderr = process.communicate(timeout=remaining)
        except BaseException as exc:
            # Descendants can retain the pipes even after the group leader exits.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                process.communicate(timeout=1)
            except subprocess.TimeoutExpired:
                for pipe in (process.stdout, process.stderr):
                    if pipe is not None:
                        pipe.close()
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
            if isinstance(exc, subprocess.TimeoutExpired):
                raise OperationTimeout("Operation execution/validation deadline reached") from exc
            raise
        if process.returncode:
            detail = stderr.decode(errors="replace") if binary else stderr
            raise RuntimeError(detail[-4000:])
        return stdout, stderr


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def probe(path: Path, runner: Commands) -> dict:
    stdout, _ = runner.run([
        "ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path),
    ])
    data = json.loads(stdout)
    if not data.get("streams") or float(data.get("format", {}).get("duration") or 0) <= 0:
        raise ValueError("Empty or invalid media")
    return data


def capabilities(runner: Commands) -> dict:
    filters, _ = runner.run(["ffmpeg", "-hide_banner", "-filters"])
    encoders, _ = runner.run(["ffmpeg", "-hide_banner", "-encoders"])
    version, _ = runner.run(["ffmpeg", "-version"])
    names = sorted({p[1] for line in filters.splitlines() if len(p := line.split()) > 2})
    options = {}
    for name in ("adynamicequalizer", "haas", "afir"):
        if name in names:
            stdout, stderr = runner.run(["ffmpeg", "-hide_banner", "-h", f"filter={name}"])
            options[name] = parse_filter_options(stdout + stderr)
    return {
        "filters": names,
        "encoders": sorted({p[1] for line in encoders.splitlines() if len(p := line.split()) > 2}),
        "version": version.splitlines()[0],
        "filter_options": options,
    }


def parse_filter_options(help_text: str) -> dict:
    options: dict = {}
    current = None
    for line in help_text.splitlines():
        header = re.match(r"\s{2,}(\w+)\s+<([^>]+)>\s+\S+\s+(.*)", line)
        if header:
            name, kind, description = header.groups()
            current = {"type": kind, "choices": {}}
            limits = re.search(r"\(from (\S+) to (\S+)\)", description)
            if limits:
                try:
                    current["min"], current["max"] = map(float, limits.groups())
                except ValueError:
                    pass
            options[name] = current
        elif current is not None:
            choice = re.match(r"\s{4,}(\w+)\s+(-?\d+)\s+", line)
            if choice:
                current["choices"][choice[1]] = int(choice[2])
    return options


def compatible_filter(
    caps: dict, name: str, requested: dict, *, optional: tuple[str, ...] = (),
    alternatives: dict | None = None,
) -> tuple[str, list[str]]:
    catalog = caps.get("filter_options", {}).get(name, {})
    if not catalog:
        raise ValueError(f"Cannot establish supported options for {name}")
    values = []
    notes = []
    for key, requested_value in requested.items():
        if key not in catalog:
            if key in optional:
                notes.append(f"Omitted unsupported {name}.{key}")
                continue
            raise ValueError(f"Required option {name}.{key} is unavailable")
        spec = catalog[key]
        value = requested_value
        choices = spec["choices"]
        if isinstance(value, str) and choices:
            candidates = (alternatives or {}).get(key, [value])
            value = next((candidate for candidate in candidates if candidate in choices), None)
            if value is None:
                if key in optional:
                    notes.append(f"Omitted unsupported {name}.{key}={requested_value}")
                    continue
                raise ValueError(f"No compatible value for {name}.{key}={requested_value}")
            if value != requested_value:
                notes.append(f"Adapted {name}.{key}: {requested_value} -> {value}")
        elif isinstance(value, str):
            raise ValueError(f"Cannot verify enumerated value {name}.{key}={value}")
        if isinstance(value, (int, float)):
            if value < spec.get("min", -math.inf) or value > spec.get("max", math.inf):
                raise ValueError(f"Value outside supported range: {name}.{key}={value}")
        values.append(f"{key}={value}")
    return name + "=" + ":".join(values), notes


def operation(
    name: str, category: str, *, video: str = "", audio: str = "",
    graph: str = "", encoder: str = "", factor: float = 1.0,
    effects: list[str] | None = None,
) -> dict:
    expressions = ";".join([video, audio, graph])
    required = sorted(set(re.findall(r"(?:^|[,;]|\])([a-z][a-z0-9_]*)=", expressions)))
    return {
        "id": name, "category": category, "video": video, "audio": audio,
        "graph": graph, "encoder": encoder, "factor": factor,
        "effects": effects or [name], "requires": required, "status": "pending",
    }


def make_manifest(core: Any, info: Any, seed: int, level: int, caps: dict) -> tuple[list, dict]:
    plan = core.build_plan(info, seed, attempt=1, stress_level=level)
    rng = random.Random(seed ^ 0x51A6E)
    w, h = info.width, info.height
    # Coverage is independent of severity. Optional families receive restrained nonzero values.
    strength = max(0.25, min(level, 3) / 3)
    crop = min(0.02, 0.008 + strength * 0.008)
    cw, ch = core.even(int(w * (1 - crop))), core.even(int(h * (1 - crop)))
    angle = math.radians(rng.choice([-1, 1]) * 0.35 * strength)
    pp = max(1, int(min(w, h) * 0.0015 * strength))
    ops = [
        operation("geometry", "visual", video=(
            f"crop={cw}:{ch},scale={w}:{h}:flags=lanczos,"
            f"perspective=x0={pp}:y0=0:x1=W-{pp}:y1={pp}:"
            f"x2=0:y2=H-{pp}:x3=W:y3=H,rotate={angle}:fillcolor=black,setsar=1"
        ), effects=["crop_resize", "perspective", "small_rotation"]),
        operation("appearance", "visual", video=(
            f"eq=brightness={0.005 * strength}:contrast={1 + 0.015 * strength}:"
            f"saturation={1 - 0.02 * strength}:gamma={1 + 0.008 * strength},"
            f"hue=h={0.5 * strength},colorchannelmixer=rr=0.998:gg=1:bb=1.002,"
            "chromashift=cbh=1:crv=-1,hqdn3d=0.2:0.2:0.3:0.3,gradfun=1.2:8"
        ), effects=["color_grade", "channel_mix", "chroma_shift", "denoise", "deband"]),
        operation("texture", "visual", video=(
            "gblur=sigma=0.12,noise=alls=1:allf=t+u,unsharp=5:5:0.12:3:3:0"
        ), effects=["mild_blur", "grain", "mild_sharpen"]),
        operation("temporal_blend", "visual", video="tmix=frames=2:weights='3 1'"),
        operation("appearance_overlay", "visual", video=(
            "vignette=angle=0.08,drawbox=x=0:y=0:w=iw:h=ih/3:color=white@0.004:t=fill,"
            "fade=t=in:st=0:d=0.03"
        ), effects=["vignette", "spatial_brightness", "short_fade"]),
    ]
    # Use one synchronized speed change, including the recently added micro-tempo setting.
    factor = plan.audio_rubberband_tempo if info.has_audio else 1.008
    fps = min(60, max(24, info.fps))
    ops.append(operation(
        "timing", "visual", video=f"setpts=PTS/{factor:.8f},fps={fps:.5f}",
        audio=f"atempo={factor:.8f}" if info.has_audio else "", factor=factor,
        effects=["micro_tempo", "fps_conversion"],
    ))
    if info.has_audio:
        rate = plan.audio_sample_rate
        eq = ",".join(core.spectral_eq_filters(plan))
        ops.extend([
            operation("audio_eq_dynamics", "audio", audio=(
                f"aformat=channel_layouts=stereo,aresample={rate}:resampler=soxr:precision=20,"
                f"highpass=f={plan.audio_highpass_hz},lowpass=f={plan.audio_lowpass_hz},"
                f"bass=g=0.2:f=110,treble=g=-0.2:f=6500,{eq},"
                f"acompressor=threshold={plan.audio_compressor_threshold_db:.3f}dB:"
                f"ratio={plan.audio_compressor_ratio:.5f}:"
                f"attack={plan.audio_compressor_attack_ms:.3f}:"
                f"release={plan.audio_compressor_release_ms:.3f}:makeup=1"
            ), effects=["resample", "high_low_pass", "parametric_eq", "compression"]),
            operation("fine_pitch", "audio", audio=(
                f"rubberband=tempo=1:pitch={plan.audio_rubberband_pitch:.8f}:"
                "formant=preserved:pitchq=quality:channels=together"
            )),
            operation("dynamic_eq", "audio", audio=(
                "adynamicequalizer=threshold=0:dfrequency=1800:dqfactor=1.6:"
                "tfrequency=1800:tqfactor=1.2:attack=50:release=180:"
                "ratio=1.2:range=1.5:mode=cutabove:auto=adaptive"
            )),
            operation("audio_phase_stereo", "audio", audio=(
                f"allpass=f={plan.audio_allpass_frequency_hz}:width_type=q:width=1,"
                "aphaseshift=shift=0.02:order=4,extrastereo=m=1.02:c=0,"
                "crossfeed=strength=0.1:range=0.3"
            ), effects=["allpass", "phase_shift", "stereo_width", "crossfeed"]),
            operation("haas", "audio", audio="haas=left_delay=1:right_delay=1.5:side_gain=0.02"),
            operation("audio_modulation", "audio", audio=(
                "aphaser=in_gain=0.95:out_gain=0.98:delay=0.5:decay=0.03:speed=0.15,"
                "flanger=delay=0.1:depth=0.1:width=10:speed=0.1,"
                "tremolo=f=0.2:d=0.005,aecho=0.98:0.99:18:0.015"
            ), effects=["phaser", "flanger", "tremolo", "echo"]),
            operation("audio_optional_spectral", "audio", audio=(
                "afftdn=nr=1:nf=-60,atilt=freq=1000:slope=0.01,"
                "crystalizer=i=0.05:c=0,afreqshift=shift=0.15,"
                "acrusher=bits=15:samples=1:mix=0.005"
            ), effects=["fft_denoise", "tilt", "harmonic_enhancement",
                        "frequency_shift", "bitcrush"]),
            operation("audio_normalization", "audio", audio=(
                "dynaudnorm=f=250:g=3:m=1.2,compand=attacks=0.05:decays=0.2:"
                "points=-80/-80|-20/-20|0/-1"
            ), effects=["dynamic_normalization", "companding"]),
        ])
        # Each optional parallel family is independent so one failure does not lose the others.
        amp = plan.audio_noise_amplitude or 0.0004
        ops.append(operation("pink_noise", "audio", graph=(
            f"anoisesrc=color=pink:amplitude={amp:.8f}:r=48000[noise];"
            "[0:a][noise]amix=inputs=2:duration=first:normalize=0[aout]"
        )))
        ops.append(operation("room", "audio", graph=(
            "[0:a]asplit=2[base][roomsrc];"
            "aevalsrc=if(eq(n\\,0)\\,1\\,if(eq(n\\,480)\\,0.02\\,0)):"
            "s=48000:d=0.025[ir];"
            "[roomsrc][ir]afir=dry=1:wet=1:irfmt=mono:precision=float,volume=0.04[wet];"
            "[base][wet]amix=inputs=2:duration=first:normalize=0[aout]"
        )))
        ops.append(operation("generated_tones", "audio", graph=(
            "sine=frequency=60:sample_rate=48000,volume=0.0002[hum];"
            "sine=frequency=1100:sample_rate=48000,volume=0.0001[tone];"
            "[0:a][hum][tone]amix=inputs=3:duration=first:normalize=0[aout]"
        )))
        layers = [
            ("harmonic_layer", core.harmonic_audio_layer_filter,
             {"pitch_factor": 1.004, "volume_db": -36, "delay_ms": 3}),
            ("spectral_inversion_layer", core.spectral_inversion_layer_filter,
             {"volume_db": -44, "carrier_hz": 4000}),
            ("spectrogram_layer", core.spectrogram_perturbation_layer_filter,
             {"amplitude": 0.0001, "volume_db": -12}),
            ("chop_layer", core.chopped_audio_layer_filter,
             {"start_seconds": 0.1, "duration_seconds": 0.05, "volume_db": -40}),
        ]
        for name, builder, params in layers:
            label = "layer"
            expression = builder(params, info.duration / factor + 1, label)
            graph = ("[0:a]asplit=2[base][layerin];"
                     + expression.replace("[0:a:0]", "[layerin]")
                     + ";[base][layer]amix=inputs=2:duration=first:normalize=0[aout]")
            if name == "spectrogram_layer":
                graph = expression + ";[0:a][layer]amix=inputs=2:duration=first:normalize=0[aout]"
            ops.append(operation(name, "audio", graph=graph))
    else:
        ops.append({**operation("audio_processing", "audio"), "status": "inapplicable",
                    "reason": "Input has no audio stream"})
    ops.extend([
        {**operation("destructive_alternatives", "visual"), "status": "incompatible",
         "effects": ["posterization", "flash_overlay", "audio_video_offset",
                     "speech_normalization", "watermark_box", "progress_bar", "edge_matte"],
         "reason": "Excluded from restrained coverage to preserve legibility and synchronization"},
        operation("video_codec_generation", "encoding", encoder="libx265"),
    ])
    if info.has_audio:
        ops.extend([
            operation("audio_mp3_generation", "encoding", encoder="libmp3lame"),
            operation("audio_opus_generation", "encoding", encoder="libopus"),
        ])
    ops.append(operation("delivery", "delivery", encoder="libx264"))
    for op in ops:
        try:
            if op["id"] == "dynamic_eq":
                # Older builds use 'cut' for cutting above a manual detection threshold.
                threshold = 10 ** (plan.audio_compressor_threshold_db / 20.0)
                expression, notes = compatible_filter(caps, "adynamicequalizer", {
                    "threshold": threshold, "dfrequency": 1800, "dqfactor": 1.6,
                    "tfrequency": 1800, "tqfactor": 1.2, "attack": 50, "release": 180,
                    "ratio": 1.2, "range": 1.5, "mode": "cutabove", "auto": "adaptive",
                }, optional=("auto",), alternatives={"mode": ["cutabove", "cut"]})
                op.update(audio=expression, compatibility_adjustments=notes)
            elif op["id"] == "haas":
                expression, notes = compatible_filter(caps, "haas", {
                    "left_delay": 1, "right_delay": 1.5, "side_gain": 0.02,
                })
                op.update(audio=expression, compatibility_adjustments=notes)
            elif op["id"] == "room":
                expression, notes = compatible_filter(caps, "afir", {
                    "dry": 1, "wet": 1, "irfmt": "mono", "precision": "float",
                }, optional=("precision",))
                op.update(
                    graph=op["graph"].replace(
                        "afir=dry=1:wet=1:irfmt=mono:precision=float", expression,
                    ), compatibility_adjustments=notes,
                )
        except ValueError as exc:
            op.update(status="unsupported", reason=str(exc))
    return ops, asdict(plan)


def transcode(
    op: dict, source: Path, destination: Path, runner: Commands, info: Any, plan: dict,
) -> None:
    command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source)]
    command += ["-map_metadata", "-1", "-map_chapters", "-1"]
    if op["graph"]:
        command += ["-filter_complex", op["graph"], "-map", "0:v:0", "-map", "[aout]"]
    else:
        command += ["-map", "0:v:0", "-map", "0:a?"]
    if op["video"]:
        command += ["-vf", op["video"]]
    if op["audio"]:
        command += ["-af", op["audio"]]
    delivery = op["category"] == "delivery"
    video_encode = bool(op["video"]) or op["encoder"] in {"libx265", "libx264"}
    command += ["-c:v", op["encoder"] if op["encoder"] in {"libx265", "libx264"}
                else "libx264" if video_encode else "copy"]
    if video_encode:
        command += ["-preset", "veryfast", "-crf", "20" if delivery else "16", "-threads", "2"]
        if op["encoder"] == "libx265":
            command += ["-x265-params", "pools=1:frame-threads=1"]
        command += ["-pix_fmt", "yuv420p"]
    if info.has_audio:
        audio_encoder = ("aac" if delivery else op["encoder"]
                         if op["encoder"] in {"libmp3lame", "libopus"}
                         else "pcm_s24le" if op["audio"] or op["graph"] else "copy")
        command += ["-c:a", audio_encoder]
        if audio_encoder in {"aac", "libmp3lame", "libopus"}:
            command += ["-b:a", plan["audio_bitrate"]]
        if audio_encoder != "copy":
            command += ["-ar", "48000" if audio_encoder == "libopus"
                        else str(plan["audio_sample_rate"]), "-ac", "2"]
    if delivery:
        command += ["-movflags", "+faststart"]
    command.append(str(destination))
    runner.run(command)


def decoded_sample(path: Path, runner: Commands, kind: str, *, full: bool = False) -> bytes:
    args = ["ffmpeg", "-v", "error", "-i", str(path)]
    if not full:
        args += ["-t", "2"]
    if kind == "visual":
        args += ["-an", "-vf", "scale=160:284,fps=2", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"]
    else:
        args += ["-vn", "-ac", "2", "-ar", "24000", "-f", "f32le", "-"]
    return runner.run(args, binary=True)[0]


def audio_stats(data: bytes) -> dict:
    values = array.array("f")
    values.frombytes(data)
    if not values or not all(math.isfinite(v) for v in values):
        raise ValueError("Missing or non-finite decoded audio")
    return {"rms": math.sqrt(sum(v * v for v in values) / len(values)),
            "clipped": sum(abs(v) >= 0.999 for v in values) / len(values)}


def validate_candidate(
    original: Path, previous: Path, candidate: Path, runner: Commands,
    info: Any, speed: float, category: str,
) -> dict:
    data = probe(candidate, runner)
    video = next(s for s in data["streams"] if s["codec_type"] == "video")
    audio = next((s for s in data["streams"] if s["codec_type"] == "audio"), None)
    duration = float(data["format"]["duration"])
    expected = info.duration / speed
    if (int(video["width"]), int(video["height"])) != (info.width, info.height):
        raise ValueError("Unexpected video dimensions")
    if abs(duration - expected) > max(0.5, expected * 0.01):
        raise ValueError("Unexpected duration drift")
    if info.has_audio and audio is None:
        raise ValueError("Audio stream lost")
    ends = []
    for stream in (video, audio):
        if stream:
            start = float(stream.get("start_time") or 0)
            if not math.isfinite(start) or start < -0.1 or start > 0.25:
                raise ValueError("Invalid stream start timestamp")
            if stream.get("duration"):
                ends.append(start + float(stream["duration"]))
            elif duration_tag := stream.get("tags", {}).get("DURATION"):
                hours, minutes, seconds = duration_tag.split(":")
                ends.append(float(hours) * 3600 + float(minutes) * 60 + float(seconds))
    if len(ends) == 2 and abs(ends[0] - ends[1]) > 0.25:
        raise ValueError("Audio/video end-time misalignment")
    runner.run(["ffmpeg", "-v", "error", "-xerror", "-i", str(candidate),
                "-map", "0:v", "-map", "0:a?", "-f", "null", "-"])
    comparison = (
        f"[0:v]setpts=(PTS-STARTPTS)/{speed:.8f},fps=2,scale=160:284,setsar=1[a];"
        "[1:v]setpts=PTS-STARTPTS,fps=2,scale=160:284,setsar=1[b];[a][b]ssim=shortest=1"
    )
    _, stderr = runner.run([
        "ffmpeg", "-hide_banner", "-i", str(original), "-i", str(candidate),
        "-filter_complex", comparison, "-an", "-t", "20", "-f", "null", "-",
    ])
    match = re.search(r"All:([\d.]+)", stderr)
    if match is None or float(match.group(1)) < 0.68:
        raise ValueError(
            f"Cumulative visual similarity failed: {match.group(1) if match else 'unmeasurable'}"
        )
    audio_quality = None
    if info.has_audio:
        baseline = audio_stats(decoded_sample(original, runner, "audio", full=True))
        audio_quality = audio_stats(decoded_sample(candidate, runner, "audio", full=True))
        if baseline["rms"] > 0.0001 and audio_quality["rms"] < baseline["rms"] * 0.05:
            raise ValueError("Unexpected audio silence")
        if audio_quality["clipped"] > max(0.01, baseline["clipped"] + 0.005):
            raise ValueError("Excessive audio clipping")
    changed = False
    if category in {"visual", "audio"}:
        before = decoded_sample(previous, runner, category)
        changed = before != decoded_sample(candidate, runner, category)
    if category == "delivery" and (
        video["codec_name"] != "h264" or (info.has_audio and audio["codec_name"] != "aac")
    ):
        raise ValueError("Unexpected delivery codecs")
    return {"ssim": float(match.group(1)), "duration": duration,
            "expected_duration": expected, "audio": audio_quality, "decoded_changed": changed}


def run_staged(
    core: Any, original: Path, output: Path, checkpoint_dir: Path,
    seed: int | None, level: int, operation_timeout: int,
) -> int:
    output.parent.mkdir(parents=True, exist_ok=True)
    checkpoint_dir.mkdir(parents=True, exist_ok=True)
    report_path = output.with_suffix(output.suffix + ".debug.json")
    state_path = checkpoint_dir / "progress.json"
    caps = capabilities(Commands(operation_timeout))
    identity = {
        "input": digest(original), "level": level, "timeout": operation_timeout,
        "tool": digest(Path(__file__)), "core": digest(Path(core.__file__)), "capabilities": caps,
    }
    saved = json.loads(state_path.read_text()) if state_path.exists() else None
    if saved and (saved["identity"] != identity or (seed is not None and saved["seed"] != seed)):
        raise ValueError("Checkpoint identity mismatch; use a new checkpoint directory")
    if saved:
        state = saved
        info = core.VideoInfo(**state["input_info"])
        current = Path(state["checkpoint"])
        if not current.exists() or digest(current) != state["checkpoint_hash"]:
            raise ValueError("Checkpoint is missing or corrupt")
    else:
        info = core.inspect_video(original)
        actual_seed = seed if seed is not None else time.time_ns() & 0xFFFFFFFF
        ops, plan = make_manifest(core, info, actual_seed, level, caps)
        state = {
            "schema": 1, "status": "running", "identity": identity, "seed": actual_seed,
            "input_info": asdict(info), "plan": plan, "operations": ops,
            "checkpoint": str(original), "checkpoint_hash": identity["input"],
            "speed": 1.0, "meaningful_visual": False, "meaningful_audio": False,
        }
        current = original

    def save() -> None:
        atomic_json(state_path, state)
        atomic_json(report_path, state)

    save()
    # Clean only executor-owned intermediates left behind by an interrupted promotion.
    for path in checkpoint_dir.glob("candidate_*"):
        if path != current:
            path.unlink()
    for index, op in enumerate(state["operations"]):
        if op["status"] not in {"pending", "running"}:
            continue
        missing = set(op["requires"]) - set(caps["filters"])
        if op["encoder"] and op["encoder"] not in caps["encoders"]:
            missing.add(op["encoder"])
        if missing:
            op.update(status="unsupported", reason=", ".join(sorted(missing)))
            save()
            print(f"Robustness {op['id']}: unsupported ({op['reason']})", flush=True)
            continue
        if op["category"] == "delivery" and not (
            state["meaningful_visual"] and (not info.has_audio or state["meaningful_audio"])
        ):
            op.update(status="failed", reason="Required visual/audio processing did not succeed")
            save()
            continue
        suffix = ".mp4" if op["category"] == "delivery" else ".mkv"
        candidate = checkpoint_dir / f"candidate_{index:02d}{suffix}"
        op.update(status="running", reason=None)
        save()
        print(f"Robustness {index + 1}/{len(state['operations'])} {op['id']}: running", flush=True)
        started = time.monotonic()
        try:
            required_space = max(64 * 1024**2, current.stat().st_size * 2)
            if shutil.disk_usage(checkpoint_dir).free < required_space:
                raise OSError("Insufficient free disk for checkpoint candidate")
            runner = Commands(operation_timeout)
            transcode(op, current, candidate, runner, info, state["plan"])
            speed = state["speed"] * op["factor"]
            validation = validate_candidate(
                original, current, candidate, runner, info, speed, op["category"],
            )
            candidate_hash = digest(candidate)
            if time.monotonic() > runner.deadline:
                raise OperationTimeout("Operation execution/validation deadline reached")
        except (OperationTimeout, RuntimeError, ValueError, OSError, StopIteration) as exc:
            op.update(status="timed_out" if isinstance(exc, OperationTimeout) else "failed",
                      reason=str(exc)[-4000:], elapsed_seconds=round(time.monotonic() - started, 3))
            candidate.unlink(missing_ok=True)
            save()
            print(f"Robustness {op['id']}: {op['status']} ({op['reason'][:160]})", flush=True)
            continue
        # Persistence failure stops execution without destroying either checkpoint.
        op.update(status="applied", validation=validation)
        if op["category"] in {"visual", "audio"} and validation["decoded_changed"]:
            state[f"meaningful_{op['category']}"] = True
        old = current
        state.update(checkpoint=str(candidate), checkpoint_hash=candidate_hash, speed=speed)
        op["elapsed_seconds"] = round(time.monotonic() - started, 3)
        save()
        print(f"Robustness {op['id']}: applied in {op['elapsed_seconds']}s", flush=True)
        current = candidate
        if old != original and old.parent == checkpoint_dir:
            old.unlink(missing_ok=True)
    delivery = state["operations"][-1]
    success = delivery["status"] == "applied"
    state["status"] = "completed" if success else "failed"
    if success:
        state["output_hash"] = state["checkpoint_hash"]
    save()
    if success:
        temporary = output.with_suffix(output.suffix + ".tmp")
        shutil.copyfile(current, temporary)
        temporary.replace(output)
    return 0 if success else 1
