#!/usr/bin/env python3
import argparse
import colorsys
from html import escape
from contextlib import contextmanager
import json
import os
import re
import shutil
import subprocess
import stat
import sys
import tempfile
import textwrap
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import quote

import asc_mac_desktop as mac_desktop
from asc_creative import (CREATIVE_PROFILES, check_creative_assets, file_sha256, load_creative_design,
                          process_creative_assets, replace_text_file, run_id_header)


IPHONE_MEDIUM_TARGET = (1206, 2622)
APP_STORE_IPHONE_TARGETS = (
    # Apple screenshot specifications, checked 1 December 2026.
    (1179, 2556),
    (2556, 1179),
    IPHONE_MEDIUM_TARGET,
    (2622, 1206),
    (1260, 2736),
    (2736, 1260),
    (1242, 2688),
    (2688, 1242),
    (1284, 2778),
    (2778, 1284),
    (1290, 2796),
    (2796, 1290),
    (1320, 2868),
    (2868, 1320),
)

APP_STORE_IPAD_TARGETS = (
    (2064, 2752),
    (2752, 2064),
    (2048, 2732),
    (2732, 2048),
    (1668, 2420),
    (2420, 1668),
    (1488, 2266),
    (2266, 1488),
)

APP_STORE_MAC_TARGETS = (
    (1280, 800),
    (1440, 900),
    (2560, 1600),
    (2880, 1800),
)

TARGETS = {
    "iphone": max((size for size in APP_STORE_IPHONE_TARGETS if size[1] > size[0]), key=lambda size: size[0] * size[1]),
    "ipad": max((size for size in APP_STORE_IPAD_TARGETS if size[1] > size[0]), key=lambda size: size[0] * size[1]),
    "mac": max(APP_STORE_MAC_TARGETS, key=lambda size: size[0] * size[1]),
}

FRAME_FIT = {
    "iphone": (1080, 2450),
    "ipad": (1840, 2400),
    "mac": (2640, 1640),
}

TEMPLATES = {
    "plain": {"gravity": None},
    "title-top": {"gravity": "north"},
    "title-bottom": {"gravity": "south"},
}

EXPORT_TARGETS = {
    "iphone": [("iphone", TARGETS["iphone"])],
    "iphone-medium": [("iphone", IPHONE_MEDIUM_TARGET)],
    "ipad": [("ipad", TARGETS["ipad"])],
    "mac": [("mac", TARGETS["mac"])],
    "all": [("iphone", TARGETS["iphone"]), ("ipad", TARGETS["ipad"]), ("mac", TARGETS["mac"])],
    "iphone-latest": [("iphone", TARGETS["iphone"])],
    "ipad-latest": [("ipad", TARGETS["ipad"])],
    "mac-latest": [("mac", TARGETS["mac"])],
    "all-latest": [("iphone", TARGETS["iphone"]), ("ipad", TARGETS["ipad"]), ("mac", TARGETS["mac"])],
}

FRAMES_BIN_ENV = "ASC_SCREENS_FRAMES_BIN"
DEFAULT_BACKGROUND = ["#060914", "#1A26FF", "#20D7E8"]
GENERATED_DIR_NAMES = {"_framed", "asc_out"}
SCREENSHOT_EXTENSIONS = {".png", ".jpg", ".jpeg", ".heic", ".heif", ".tif", ".tiff"}
VALIDATION_EXTENSIONS = {".png", ".jpg", ".jpeg"}
FONT_CANDIDATES = (
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/Library/Fonts/Arial.ttf",
)


@dataclass(frozen=True)
class ImageJob:
    source: Path
    device: str


@dataclass(frozen=True)
class CaptionLayer:
    text: str
    pointsize: int
    width: int
    height: int
    top: int
    font: str | None


@dataclass(frozen=True)
class CaptionLayout:
    layers: tuple[CaptionLayer, ...]
    frame_top: int
    frame_bottom: int


@dataclass(frozen=True)
class ValidationReport:
    path: Path
    ok: bool
    problems: tuple[str, ...]
    detected_size: tuple[int, int]


@dataclass(frozen=True)
class ValidationSummary:
    total: int
    passed: int
    failed: int
    reports: tuple[ValidationReport, ...]


def default_frames_bin():
    """Apple Frames CLI to use unless --frames-bin says otherwise: $ASC_SCREENS_FRAMES_BIN, else `frames` on PATH."""
    return os.environ.get(FRAMES_BIN_ENV, "").strip() or "frames"


def find_frames_bin(value=None):
    """Resolve the Apple Frames CLI from an explicit path, the environment default or PATH. None if missing."""
    requested = str(value or default_frames_bin())
    if os.sep in requested or requested.startswith("~"):
        path = Path(requested).expanduser()
        if path.exists():
            return path
    found = shutil.which(requested) or shutil.which("frames")
    return Path(found) if found else None


def require_frames_bin(value=None):
    found = find_frames_bin(value)
    if found is None:
        raise SystemExit(f"Need Apple Frames CLI: put frames on PATH, set {FRAMES_BIN_ENV}, or pass --frames-bin")
    return found


def target_for_kind(kind):
    try:
        return TARGETS[kind]
    except KeyError as exc:
        raise ValueError(f"Unknown kind: {kind}") from exc


def fit_inside(source, box):
    source_w, source_h = source
    box_w, box_h = box
    scale = min(box_w / source_w, box_h / source_h, 1)
    return (round(source_w * scale), round(source_h * scale))


def output_path_for_source(output_dir, source):
    return Path(output_dir) / f"{Path(source).stem}.png"


def require_final_outputs_distinct_from_sources(jobs, kinds, scoped_builds):
    """Refuse final screenshot paths that identify any collected original capture."""
    resolved_sources = {Path(job.source).resolve(): Path(job.source) for job in jobs}
    source_identities = {}
    for job in jobs:
        source = Path(job.source)
        try:
            stat = source.stat()
        except OSError:
            continue
        source_identities[(stat.st_dev, stat.st_ino)] = source
    for scoped_root, _copy in scoped_builds:
        for job in jobs:
            if job.device not in kinds:
                continue
            output = output_path_for_source(scoped_root / job.device, job.source)
            source = resolved_sources.get(output.resolve())
            if source is None:
                try:
                    stat = output.stat()
                except OSError:
                    pass
                else:
                    source = source_identities.get((stat.st_dev, stat.st_ino))
            if source is not None:
                raise SystemExit(f"Final screenshot {output} aliases original capture {source}")


def scope_screenshot_builds(output_root, localized_builds):
    """Validate locale literals before Path can normalise or discard components."""
    root = Path(output_root)
    scoped = []
    for locale, copy in localized_builds:
        if locale is None:
            scoped.append((root, copy))
            continue
        if (not isinstance(locale, str) or not locale or locale in (".", "..")
                or any(char in locale for char in ("/", "\\", "\0", ":"))):
            raise SystemExit(f"Unsafe locale output: {locale!r}")
        scoped.append((root / locale, copy))
    return scoped


def mac_wallpaper_path(work_dir, size):
    return Path(work_dir) / f"wallpaper-{size[0]}x{size[1]}.png"


def mac_raw_path(work_dir, source):
    return Path(work_dir) / f"{Path(source).stem}_desktop.png"


def mac_framed_path(work_dir, screen):
    return Path(work_dir) / f"{Path(screen).stem}_framed.png"


def preflight_screenshot_destinations(args, jobs, scoped_builds, targets):
    """Check every selected output namespace before creating the staging directory."""
    root = Path(args.output_root).absolute()
    effective_root = root.resolve()
    kinds = [kind for kind, _ in targets]
    existing_root = root
    while not existing_root.exists() and existing_root != existing_root.parent:
        existing_root = existing_root.parent
    root_device = existing_root.stat().st_dev
    require_final_outputs_distinct_from_sources(jobs, kinds, scoped_builds)
    protected = [Path(job.source).expanduser() for job in jobs]
    if needs_frames(jobs, kinds, mac_style(args)):
        frames = find_frames_bin(getattr(args, "frames_bin", None))
        if frames is not None:
            protected.append(frames)
    for name in ("config", "copy_file", "mac_app", "mac_wallpaper"):
        value = getattr(args, name, None)
        if value:
            protected.append(Path(value).expanduser())
    protected.extend(Path(value).expanduser() for value in
                     (mac_desktop.split_list(getattr(args, "mac_dock", None)) or ()))
    resolved = [path.resolve() for path in protected]
    identities = set()
    for path in protected:
        try:
            info = path.stat()
            identities.add((info.st_dev, info.st_ino))
        except OSError:
            pass

    def check(path, directory=False):
        path = Path(path)
        target = path.resolve()
        if not target.is_relative_to(effective_root):
            raise SystemExit(f"Cannot safely write outside output root: {path}")
        parent = path if directory else path.parent
        while parent != root and parent != parent.parent:
            if parent.is_symlink() or (parent.exists() and
                    (not parent.is_dir() or parent.stat().st_dev != root_device)):
                raise SystemExit(f"Cannot safely write through {parent}")
            parent = parent.parent
        for source, real in zip(protected, resolved):
            if target == real or (directory and real.is_relative_to(target) and path == root / "_framed"):
                raise SystemExit(f"Cannot overwrite source or configuration: {path} ({source})")
            if source.is_dir() and target.is_relative_to(real):
                raise SystemExit(f"Cannot write inside source or configuration: {path} ({source})")
        if path != root and path.is_symlink():
            raise SystemExit(f"Cannot safely write symlink: {path}")
        if path.exists():
            info = path.stat()
            if (info.st_dev, info.st_ino) in identities:
                raise SystemExit(f"Cannot overwrite source or configuration: {path}")
            if directory and info.st_dev != root_device:
                raise SystemExit(f"Cannot safely use mounted output path: {path}")
            if (directory and not stat.S_ISDIR(info.st_mode)) or (not directory and not stat.S_ISREG(info.st_mode)):
                raise SystemExit(f"Cannot safely use output path: {path}")
            if not directory and info.st_nlink > 1:
                raise SystemExit(f"Cannot safely replace hardlinked output: {path}")

    check(root, directory=True)
    stage_parent = root / "_framed"
    check(stage_parent, directory=True)
    check(stage_parent / ".asc-screens-promotion.lock")
    for name in ("asc_review.json", "asc_review.html", "asc_upload.json"):
        check(root / name)
    seen = set()
    for scoped_root, _copy in scoped_builds:
        scoped_root = Path(scoped_root).absolute()
        try:
            relative = scoped_root.relative_to(root)
        except ValueError:
            raise SystemExit(f"Cannot safely stage output outside {root}: {scoped_root}")
        parts = relative.parts
        if len(parts) > 1 or any(part in (".", "..") for part in parts):
            raise SystemExit(f"Unsafe locale output: {scoped_root}")
        key = tuple(unicodedata.normalize("NFD", part.casefold()) for part in parts)
        if key in seen or (parts and parts[0].casefold() in {"iphone", "ipad", "mac", "_framed", "asc_review.json", "asc_review.html", "asc_upload.json"}):
            raise SystemExit(f"Colliding locale output: {scoped_root}")
        seen.add(key)
        check(scoped_root, directory=True)
        for kind, size in targets:
            selected = [job for job in jobs if job.device == kind]
            if not selected:
                continue
            check(scoped_root / kind, directory=True)
            for job in selected:
                check(output_path_for_source(scoped_root / kind, job.source))
            if kind in ("iphone", "ipad") or (kind == "mac" and mac_style(args) != "fill"):
                work = scoped_root / "_framed" / kind
                check(work, directory=True)
                if kind == "mac":
                    framed = mac_style(args) == "framed"
                    scene_size = mac_desktop.MACBOOK_SCREEN if framed else size
                    check(mac_wallpaper_path(work, scene_size))
                    check(mac_desktop.renderer_script_path(work))
                    check(mac_desktop.renderer_spec_path(work, *scene_size))
                    if framed:
                        screens = work / "screens"
                        check(screens, directory=True)
                    for job in selected:
                        check(mac_raw_path(work, job.source))
                        if framed:
                            screen = output_path_for_source(screens, job.source)
                            check(screen)
                            check(mac_framed_path(work, screen))
                else:
                    if work.exists():
                        for parent, dirs, files in os.walk(work, followlinks=False):
                            for name in dirs:
                                check(Path(parent) / name, directory=True)
                            for name in files:
                                check(Path(parent) / name)
                    for job in selected:
                        check(work / f"{job.source.stem}_framed.png")

def literal_png_output(path):
    # ImageMagick otherwise expands scene patterns such as %02d in any path component.
    return ["-define", "filename:literal=true", f"PNG24:{path}"]


def title_from_source(source):
    stem = Path(source).stem
    title = re.sub(r"(?i)(?:-ipad|-iphone)$", "", stem).strip()
    return title or stem


IDENTIFY_TIMEOUT = 60


def image_size(path):
    result = subprocess.run(
        ["magick", "identify", "-format", "%w %h", str(path)],
        check=True,
        text=True,
        capture_output=True,
        timeout=IDENTIFY_TIMEOUT,
    )
    width, height = result.stdout.split()
    return int(width), int(height)


def list_pngs(path):
    return sorted(p for p in path.iterdir() if p.is_file() and p.suffix.lower() in SCREENSHOT_EXTENSIONS)


def is_generated_path(path):
    return any(part in GENERATED_DIR_NAMES for part in path.parts)


def list_pngs_recursive(path):
    return sorted(
        p
        for p in path.rglob("*")
        if p.is_file() and p.suffix.lower() in SCREENSHOT_EXTENSIONS and not is_generated_path(p)
    )


def run(cmd):
    subprocess.run(cmd, check=True)


def supported_sizes_for_kind(kind):
    if kind == "iphone":
        return APP_STORE_IPHONE_TARGETS
    if kind == "ipad":
        return APP_STORE_IPAD_TARGETS
    if kind == "mac":
        return APP_STORE_MAC_TARGETS
    raise ValueError(f"Unknown kind: {kind}")


def expand_export_targets(selection):
    try:
        return EXPORT_TARGETS[selection]
    except KeyError as exc:
        raise ValueError(f"Unknown export target: {selection}") from exc


def normalize_hex(color):
    color = color.strip()
    if not color:
        raise ValueError("Empty color")
    if not color.startswith("#"):
        color = f"#{color}"
    value = color[1:]
    if re.fullmatch(r"[0-9a-fA-F]{3}", value):
        value = "".join(ch * 2 for ch in value)
    elif not re.fullmatch(r"[0-9a-fA-F]{6}", value):
        raise ValueError(f"Bad hex color: {color}")
    return f"#{value.upper()}"


def parse_background_spec(text):
    parts = [part for part in re.split(r"[,\s]+", text.strip()) if part]
    colors = [normalize_hex(part) for part in parts]
    if not 1 <= len(colors) <= 3:
        raise ValueError("Background needs 1 to 3 hex colors")
    return colors


def derive_background_palette(base):
    base = normalize_hex(base)
    r = int(base[1:3], 16) / 255.0
    g = int(base[3:5], 16) / 255.0
    b = int(base[5:7], 16) / 255.0
    h, l, s = colorsys.rgb_to_hls(r, g, b)

    def to_hex(hue, lightness, saturation):
        red, green, blue = colorsys.hls_to_rgb(hue % 1.0, max(0.0, min(1.0, lightness)), max(0.0, min(1.0, saturation)))
        return "#%02X%02X%02X" % (round(red * 255), round(green * 255), round(blue * 255))

    return [
        to_hex(h - 0.08, l * 0.72, min(1.0, s * 1.10)),
        to_hex(h, max(0.0, min(1.0, l * 1.02)), min(1.0, s * 0.92)),
        to_hex(h + 0.11, min(1.0, l * 1.18 + 0.04), min(1.0, s * 1.05)),
    ]


def blend_hex(left, right, ratio):
    left = normalize_hex(left)
    right = normalize_hex(right)
    ratio = max(0.0, min(1.0, ratio))
    lr = int(left[1:3], 16)
    lg = int(left[3:5], 16)
    lb = int(left[5:7], 16)
    rr = int(right[1:3], 16)
    rg = int(right[3:5], 16)
    rb = int(right[5:7], 16)
    red = round(lr + (rr - lr) * ratio)
    green = round(lg + (rg - lg) * ratio)
    blue = round(lb + (rb - lb) * ratio)
    return f"#{red:02X}{green:02X}{blue:02X}"


def expand_background_palette(colors):
    if len(colors) == 1:
        return derive_background_palette(colors[0])
    if len(colors) == 2:
        return [colors[0], blend_hex(colors[0], colors[1], 0.5), colors[1]]
    return colors


def resolve_background_palette(spec=None, theme=None):
    if spec:
        colors = parse_background_spec(spec)
        return expand_background_palette(colors)
    if theme == "purple":
        return ["#3B005F", "#16002E", "#040018"]
    return DEFAULT_BACKGROUND[:]


def background_command(width, height, colors):
    if len(colors) != 3:
        raise ValueError("Background palette needs 3 colors")
    base, mid, accent = colors
    return [
        "-size",
        f"{width}x{height}",
        f"xc:{base}",
        "-sparse-color",
        "Barycentric",
        f"0,0 {base} {round(width * 0.52)},{round(height * 0.28)} {mid} {width},{round(height * 0.14)} {accent} {round(width * 0.35)},{height} {base}",
        "-blur",
        "0x48",
    ]


def classify_device_from_size(width, height):
    ratio = min(width, height) / max(width, height)
    if width > height and ratio >= 0.60 and ratio < 0.70:
        return "mac"
    return "ipad" if ratio >= 0.64 else "iphone"


def device_for_path(path):
    width, height = image_size(path)
    return classify_device_from_size(width, height)


def has_alpha(path):
    result = subprocess.run(
        ["magick", "identify", "-format", "%[channels]", str(path)],
        check=True,
        text=True,
        capture_output=True,
        timeout=IDENTIFY_TIMEOUT,
    )
    return "a" in result.stdout.lower()


def validate_screenshot_file(path, kind, size_reader=image_size, alpha_reader=has_alpha):
    width, height = size_reader(path)
    problems = []
    if path.suffix.lower() not in VALIDATION_EXTENSIONS:
        problems.append("format must be PNG, JPG, or JPEG")
    if (width, height) not in supported_sizes_for_kind(kind):
        problems.append(f"size {width}x{height} is not accepted for {kind}")
    if path.suffix.lower() == ".png" and not problems and alpha_reader(path):
        problems.append("transparency is not allowed for App Store screenshots")
    return ValidationReport(path=path, ok=not problems, problems=tuple(problems), detected_size=(width, height))


def validate_output_dir(output_dir, kind=None, files=None, validator=None):
    if validator is None:
        validator = validate_screenshot_file
    if kind is None:
        kind = Path(output_dir).name
    selected = files if files is not None else [path for path in list_pngs_recursive(Path(output_dir)) if path.suffix.lower() in VALIDATION_EXTENSIONS]
    reports = tuple(validator(path, kind) for path in selected)
    passed = sum(1 for report in reports if report.ok)
    failed = len(reports) - passed
    return ValidationSummary(total=len(reports), passed=passed, failed=failed, reports=reports)


def print_validation_summary(summary):
    for report in summary.reports:
        marker = "OK" if report.ok else "FAIL"
        detail = ", ".join(report.problems) if report.problems else "ready"
        print(f"{marker} {report.path}: {detail}")
    print(f"Validated {summary.total} screenshot(s): {summary.passed} ok, {summary.failed} failed")
    return 0 if summary.failed == 0 else 1


def collect_jobs(input_root):
    root = Path(input_root)
    explicit = []
    for device in ("iphone", "ipad", "mac"):
        for device_dir in sorted(p for p in root.rglob(device) if p.is_dir() and not is_generated_path(p)):
            explicit.extend(ImageJob(source=path, device=device) for path in list_pngs_recursive(device_dir))

    if explicit:
        return explicit

    mixed = []
    for path in list_pngs_recursive(root):
        mixed.append(ImageJob(source=path, device=device_for_path(path)))
    return mixed


def duplicate_output_names(jobs):
    """Sources that would write the same output file (same device and filename stem)."""
    seen = {}
    clashes = []
    for job in jobs:
        key = (job.device, unicodedata.normalize("NFD", job.source.stem.casefold()))
        if key in seen:
            clashes.append((seen[key], job.source))
        else:
            seen[key] = job.source
    return clashes


def require_unique_output_names(jobs):
    clashes = duplicate_output_names(jobs)
    if clashes:
        detail = "; ".join(f"{first} and {second}" for first, second in clashes)
        raise SystemExit(f"These screenshots would overwrite each other's output; rename one of each pair: {detail}")


def mac_style(args):
    return getattr(args, "mac_style", None) or "framed"


def needs_frames(jobs, kinds, mac="framed"):
    """Apple Frames is needed for iPhone, iPad and framed Mac screenshots."""
    framed = {"iphone", "ipad", *(("mac",) if mac == "framed" else ())} & set(kinds)
    return any(job.device in framed for job in jobs)


def frame_inputs(device, jobs, framed_dir, frames_bin, frame_color):
    files = [job.source for job in jobs if job.device == device]
    if not files:
        return []

    framed_dir.mkdir(parents=True, exist_ok=True)
    framed = []
    for source in files:
        cmd = [str(frames_bin), "frame", "-o", str(framed_dir)]
        if frame_color:
            cmd += ["-c", frame_color]
        cmd.append(str(source))
        try:
            run(cmd)
        except subprocess.CalledProcessError as exc:
            detail = exc.stderr.strip() if getattr(exc, "stderr", None) else "frame command failed"
            print(f"Skip {source}: {detail}", file=sys.stderr)
            continue
        framed_path = framed_dir / f"{source.stem}_framed.png"
        if not framed_path.exists():
            print(f"Skip {source}: frame output missing", file=sys.stderr)
            continue
        framed.append((source, framed_path))
    return framed


def composite(kind, source, framed, output_dir, background_colors, target_size=None, template="plain", copy=None):
    target_w, target_h = target_size or target_for_kind(kind)
    max_w, max_h = FRAME_FIT[kind]
    if kind == "iphone" and (target_w, target_h) == IPHONE_MEDIUM_TARGET:
        default_w, default_h = TARGETS[kind]
        max_w = round(max_w * target_w / default_w)
        max_h = round(max_h * target_h / default_h)
    framed_w, framed_h = image_size(framed)
    if copy is None:
        copy = {"title": title_from_source(source), "subtitle": ""}
    else:
        copy = copy or {"title": "", "subtitle": ""}
    layout = caption_layout(target_w, target_h, template, copy)
    fit_w, fit_h = fit_inside(
        (framed_w, framed_h),
        (min(max_w, target_w), min(max_h, layout.frame_bottom - layout.frame_top)),
    )
    frame_placement = ["-gravity", "center"]
    if layout.layers:
        frame_top = layout.frame_top + (layout.frame_bottom - layout.frame_top - fit_h) // 2
        frame_placement = ["-gravity", "north", "-geometry", f"+0+{frame_top}"]

    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_path_for_source(output_dir, source)
    run(
        [
            "magick",
            *background_command(target_w, target_h, background_colors),
            *overlay_text_command(target_w, target_h, template, copy, layout=layout),
            "(",
            str(framed),
            # Keep only the first frame, including for a multi-image input.
            "-delete", "1--1",
            "-filter",
            "Lanczos",
            "-define",
            "filter:blur=0.9891028367558475",
            "-resize",
            f"{fit_w}x{fit_h}!",
            ")",
            *frame_placement,
            "-composite",
            "-alpha",
            "off",
            "-colorspace",
            "sRGB",
            "-depth",
            "8",
            "-type",
            "TrueColor",
            "-strip",
            "-delete", "1--1",
            *literal_png_output(output),
        ]
    )
    return output


def validate(output_dir, kind, files=None):
    summary = validate_output_dir(output_dir, kind=kind, files=files)
    return print_validation_summary(summary)


def process_kind(args, jobs, kind, background_colors, target_size=None, template="plain", copy=None):
    if kind == "mac":
        return process_mac(args, jobs, target_size=target_size, background_colors=background_colors)

    output_dir = Path(args.output_root) / kind
    framed_dir = Path(args.output_root) / "_framed" / kind
    framed = frame_inputs(kind, jobs, framed_dir, Path(args.frames_bin), args.frame_color)
    outputs = []
    for source, frame in framed:
        try:
            kwargs = {}
            if target_size is not None:
                kwargs["target_size"] = target_size
            if template != "plain":
                kwargs["template"] = template
            if copy:
                scene_copy = copy.get("_scene_copies", {}).get(Path(os.path.abspath(source)))
                kwargs["copy"] = scene_copy if scene_copy is not None else copy
            outputs.append(composite(kind, source, frame, output_dir, background_colors, **kwargs))
        except ValueError as exc:
            raise SystemExit(f"Cannot compose {source}: {exc}") from exc
        except subprocess.CalledProcessError as exc:
            detail = exc.stderr.strip() if getattr(exc, "stderr", None) else "composite command failed"
            print(f"Skip {source}: {detail}", file=sys.stderr)
    if args.validate and outputs:
        if validate(output_dir, kind, outputs):
            raise SystemExit(1)
    return outputs


def process_mac(args, jobs, target_size=None, background_colors=None):
    if mac_style(args) in {"framed", "desktop"}:
        return process_mac_desktop(args, jobs, target_size=target_size, background_colors=background_colors)
    target_w, target_h = target_size or target_for_kind("mac")
    output_dir = Path(args.output_root) / "mac"
    output_dir.mkdir(parents=True, exist_ok=True)
    outputs = []
    for job in jobs:
        if job.device != "mac":
            continue
        output = output_path_for_source(output_dir, job.source)
        try:
            run(
                [
                    "magick",
                    str(job.source),
                    "-delete", "1--1",
                    "-filter",
                    "Lanczos",
                    "-resize",
                    f"{target_w}x{target_h}!",
                    "-alpha",
                    "off",
                    "-colorspace",
                    "sRGB",
                    "-depth",
                    "8",
                    "-type",
                    "TrueColor",
                    "-strip",
                    *literal_png_output(output),
                ]
            )
        except subprocess.CalledProcessError as exc:
            detail = exc.stderr.strip() if getattr(exc, "stderr", None) else "scale command failed"
            print(f"Skip {job.source}: {detail}", file=sys.stderr)
            continue
        outputs.append(output)
    if args.validate and outputs:
        if validate(output_dir, "mac", outputs):
            raise SystemExit(1)
    return outputs


def corner_alpha(path):
    """Alpha of the top-left pixel: 0 for a window capture with its own shadow, 1 for an opaque capture."""
    result = subprocess.run(
        ["magick", f"{path}[0]", "-alpha", "set", "-format", "%[fx:p{0,0}.a]", "info:"],
        check=True,
        text=True,
        capture_output=True,
    )
    return float(result.stdout.strip() or 1)


def region_brightness(path, geometry):
    result = subprocess.run(
        ["magick", str(path), "-crop", geometry, "+repage", "-colorspace", "Gray", "-format", "%[fx:mean]", "info:"],
        check=True,
        text=True,
        capture_output=True,
    )
    return float(result.stdout.strip())


def mac_wallpaper_command(options, width, height, background_colors, output):
    if options.wallpaper is not None:
        source = ["magick", f"{options.wallpaper}[0]", "-auto-orient", "-resize", f"{width}x{height}^",
                  "-gravity", "center", "-extent", f"{width}x{height}"]
    else:
        source = ["magick", *background_command(width, height, background_colors or DEFAULT_BACKGROUND)]
    return [*source, "-alpha", "off", "-colorspace", "sRGB", "-depth", "8", "-strip", *literal_png_output(output)]


def preflight_mac_desktop(args, jobs=None, kinds=("mac",)):
    """Check Swift and the Mac desktop settings before any rendering starts."""
    if mac_style(args) not in {"framed", "desktop"} or "mac" not in kinds:
        return None
    if jobs is not None and not any(job.device == "mac" for job in jobs):
        return None
    swift = shutil.which("swift")
    if not swift:
        raise SystemExit("Mac desktop screenshots need Swift: xcode-select --install (or use --mac-style fill).")
    try:
        return swift, mac_desktop.resolve_options(args)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc


def process_mac_desktop(args, jobs, target_size=None, background_colors=None):
    """Place each Mac window capture on a desktop with the menu bar and the Dock.

    framed (default): the desktop is shown on a MacBook Pro screen, framed with
    Apple Frames and placed on the background. desktop: the desktop alone.
    """
    mac_jobs = [job for job in jobs if job.device == "mac"]
    if not mac_jobs:
        return []
    swift, options = preflight_mac_desktop(args)
    framed = mac_style(args) == "framed"
    output_size = target_size or target_for_kind("mac")
    output_dir = Path(args.output_root) / "mac"
    work_dir = Path(args.output_root) / "_framed" / "mac"
    output_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    if framed:
        target_w, target_h = mac_desktop.MACBOOK_SCREEN
        layout_scale = {"logical_width": mac_desktop.MACBOOK_LOGICAL_WIDTH, "menubar_pt": mac_desktop.NOTCH_MENUBAR_PT}
        scene_dir = work_dir / "screens"
        scene_dir.mkdir(parents=True, exist_ok=True)
    else:
        target_w, target_h = output_size
        layout_scale = {}
        scene_dir = output_dir

    wallpaper = mac_wallpaper_path(work_dir, (target_w, target_h))
    run(mac_wallpaper_command(options, target_w, target_h, background_colors, wallpaper))
    entries = mac_desktop.dock_entries(options, opaque_corner=lambda path: corner_alpha(path) >= 0.5)
    try:
        layout = mac_desktop.desktop_layout((target_w, target_h), entries, **layout_scale)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    dock_x, dock_y, dock_w, dock_h = (round(value) for value in layout.dock_rect)
    menubar_dark = region_brightness(wallpaper, f"{target_w}x{layout.menubar_height}+0+0") < mac_desktop.BRIGHT_BACKGROUND
    dock_dark = region_brightness(wallpaper, f"{dock_w}x{dock_h}+{dock_x}+{dock_y}") < mac_desktop.BRIGHT_BACKGROUND

    scenes = []
    for job in mac_jobs:
        raw = mac_raw_path(work_dir, job.source)
        rect = mac_desktop.window_rect(layout, image_size(job.source))
        # Opaque captures get rounded corners and a window shadow; captures that
        # already carry the macOS shadow (transparent surround) are placed as they are.
        scenes.append((job.source, rect, corner_alpha(job.source) >= 0.5, raw))
    spec = mac_desktop.build_spec((target_w, target_h), layout, entries, options, wallpaper, menubar_dark, dock_dark, scenes)
    try:
        mac_desktop.render(spec, work_dir, swift_bin=swift)
    except subprocess.CalledProcessError as exc:
        raise SystemExit(f"Mac desktop render failed ({exc.returncode}); see the Swift error above.") from exc

    outputs = []
    for source, _rect, _decorate, raw in scenes:
        screen = output_path_for_source(scene_dir, source)
        run(["magick", str(raw), "-delete", "1--1", "-alpha", "off", "-colorspace", "sRGB", "-depth", "8",
             "-type", "TrueColor", "-strip", *literal_png_output(screen)])
        if not framed:
            outputs.append(screen)
            continue
        command = [str(args.frames_bin), "frame", "-o", str(work_dir)]
        if args.frame_color:
            command += ["-c", args.frame_color]
        try:
            run([*command, str(screen)])
        except subprocess.CalledProcessError as exc:
            raise SystemExit(f"Apple Frames could not frame {source} as a MacBook Pro") from exc
        device = mac_framed_path(work_dir, screen)
        if not device.exists():
            raise SystemExit(f"Apple Frames wrote no MacBook frame for {source}")
        outputs.append(composite("mac", source, device, output_dir, background_colors or DEFAULT_BACKGROUND,
                                 target_size=output_size, copy={"title": "", "subtitle": ""}))
    if args.validate and outputs:
        if validate(output_dir, "mac", outputs):
            raise SystemExit(1)
    return outputs


def app_preview_output_path(output_root, source, size=(886, 1920), fps=30, max_duration=30):
    width, height = size
    return Path(output_root) / "video" / f"{Path(source).stem}_{width}x{height}_{fps}fps_{max_duration}s_level40_silent-aac.mp4"


def build_app_preview_command(source, output, size=(886, 1920), fps=30, max_duration=30):
    width, height = size
    return [
        "ffmpeg",
        "-y",
        "-i",
        str(source),
        "-f",
        "lavfi",
        "-t",
        str(max_duration),
        "-i",
        "anullsrc=channel_layout=stereo:sample_rate=44100",
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-t",
        str(max_duration),
        "-vf",
        f"scale={width}:{height}:flags=lanczos,fps={fps},setsar=1",
        "-c:v",
        "libx264",
        "-preset",
        "slow",
        "-crf",
        "12",
        "-pix_fmt",
        "yuv420p",
        "-profile:v",
        "high",
        "-level",
        "4.0",
        "-c:a",
        "aac",
        "-b:a",
        "256k",
        "-shortest",
        "-movflags",
        "+faststart",
        str(output),
    ]


def process_app_preview(source, output_root, size=(886, 1920), fps=30, max_duration=30):
    output = app_preview_output_path(output_root, source, size=size, fps=fps, max_duration=max_duration)
    output.parent.mkdir(parents=True, exist_ok=True)
    run(build_app_preview_command(source, output, size=size, fps=fps, max_duration=max_duration))
    return output


def manifest_check_files(source, root):
    """Reconstruct selected paths from manifest fields and their declared families."""
    matches_layout = source == root
    try:
        payload = json.loads((root / "asc_upload.json").read_text(encoding="utf-8"))
        locales = payload["locales"]
        if not isinstance(locales, dict):
            raise ValueError("invalid locales")
        selected = []
        for locale, families in locales.items():
            if not isinstance(locale, str) or locale in ("", ".", "..") or Path(locale).name != locale:
                raise ValueError("invalid locale")
            if not isinstance(families, dict):
                raise ValueError("invalid families")
            for family, entries in families.items():
                if family not in ("iphone", "ipad", "mac") or not isinstance(entries, list):
                    raise ValueError("invalid family")
                directories = [root / locale / family]
                if locale == "default":
                    directories.insert(0, root / family)
                directories = [directory for directory in directories if "_framed" not in directory.relative_to(root).parts]
                if any(source == directory or (directory.parent != root and source == directory.parent)
                       for directory in directories):
                    matches_layout = True
                for entry in entries:
                    filename = entry["filename"]
                    if not isinstance(filename, str) or Path(filename).name != filename or filename in ("", ".", ".."):
                        raise ValueError("invalid filename")
                    candidates = [directory / filename for directory in directories]
                    if not candidates:
                        continue
                    # A stored path is only a hint between reconstructed candidates.
                    hint = entry.get("path")
                    hinted = []
                    bare = []
                    if isinstance(hint, str):
                        hint_path = Path(hint)
                        for candidate in candidates:
                            relative = candidate.relative_to(root)
                            anchored = (Path(root.name) / relative).parts
                            if hint_path.is_absolute():
                                if hint_path == candidate.absolute():
                                    hinted.append((len(anchored), candidate))
                            else:
                                if hint_path.parts[-len(anchored):] == anchored:
                                    hinted.append((len(anchored), candidate))
                                if hint_path == relative:
                                    bare.append(candidate)
                    if hinted:
                        longest = max(length for length, _ in hinted)
                        hinted = [candidate for length, candidate in hinted if length == longest]
                    else:
                        hinted = bare
                    if len(hinted) > 1:
                        raise ValueError(f"ambiguous default locale hint: {filename}")
                    existing = [path for path in candidates
                                if path.resolve().is_relative_to(root.resolve()) and path.is_file()]
                    # A root named "default" makes its anchored ordinary path also
                    # spell a bare locale path. Only trust that selection when the
                    # recorded bytes identify it and no alternate has those bytes.
                    if hinted and any(path != hinted[0] for path in bare):
                        digest = entry.get("sha256")
                        if (hinted[0] not in existing or not isinstance(digest, str)
                                or file_sha256(hinted[0]) != digest
                                or any(file_sha256(path) == digest for path in existing if path != hinted[0])):
                            raise ValueError(f"ambiguous default locale hint: {filename}")
                    if hinted:
                        path = hinted[0]
                    elif len(existing) == 1:
                        path = existing[0]
                    elif len(existing) > 1:
                        raise ValueError(f"ambiguous default locale screenshot: {filename}")
                    else:
                        path = candidates[0]
                    if not path.is_relative_to(source):
                        continue
                    if not path.resolve().is_relative_to(root.resolve()) or not path.resolve().is_relative_to(source.resolve()):
                        raise ValueError(f"selected path escapes export: {path}")
                    selected.append((path, family))
        missing = [path for path, _ in selected if not path.is_file()]
        if missing:
            raise ValueError("missing selected screenshot(s): " + ", ".join(map(str, missing)))
        return list(dict.fromkeys(selected)), matches_layout
    except (OSError, ValueError, TypeError, KeyError) as exc:
        error = SystemExit(f"Cannot check upload manifest: {exc}")
        error.matches_layout = matches_layout
        raise error from exc


def validate_existing_images(source):
    source = Path(source).absolute()
    # The upload layout is root/family/file or root/locale/family/file.
    manifest_root = next((root for root in (source, *list(source.parents)[:2])
                          if (root / "asc_upload.json").is_file()), None)
    selected = None
    manifest_selected = False
    if manifest_root:
        relative = source.relative_to(manifest_root)
        export_target = (source == manifest_root or "asc_out" in source.parts
                         or (len(relative.parts) == 1 and relative.parts[0] in ("iphone", "ipad", "mac", "_framed")))
        try:
            manifest_files, matches_layout = manifest_check_files(source, manifest_root)
            if manifest_files or matches_layout or export_target:
                selected = manifest_files
                manifest_selected = True
        except SystemExit as exc:
            if export_target or getattr(exc, "matches_layout", False):
                print(exc, file=sys.stderr)
                return 1
    if selected is None and "asc_out" in source.parts:
        # Explicitly selected generated roots are valid check targets; intermediates are not.
        selected = sorted(path for path in source.rglob("*")
                          if path.is_file() and path.suffix.lower() in SCREENSHOT_EXTENSIONS
                          and "_framed" not in path.relative_to(source).parts)
        if "_framed" in source.parts:
            selected = []
    elif selected is None:
        selected = [job.source for job in collect_jobs(source)]
    if not selected:
        print("No screenshots found. Use PNG, JPG, JPEG, HEIC, HEIF, TIF, or TIFF.")
        return 1
    exit_code = 0
    for kind in ("iphone", "ipad", "mac"):
        if manifest_selected:
            files = [path for path, family in selected if family == kind]
        else:
            files = [path for path in selected if classify_device_from_size(*image_size(path)) == kind]
        if not files:
            continue
        summary = validate_output_dir(source, kind=kind, files=files)
        exit_code = max(exit_code, print_validation_summary(summary))
    return exit_code


def load_config(path):
    with Path(path).open("r", encoding="utf-8") as handle:
        return json.load(handle)


def load_localizations(path):
    def unique_copy_keys(pairs):
        entry = {}
        for key, value in pairs:
            if key in entry:
                raise SystemExit(f"Duplicate copy file key {key!r} in {path}")
            entry[key] = value
        return entry

    with Path(path).open("r", encoding="utf-8") as handle:
        payload = json.load(handle, object_pairs_hook=unique_copy_keys)
    result = {}
    for locale, copy in payload.items():
        entry = {
            "title": str(copy.get("title", "")),
            "subtitle": str(copy.get("subtitle", "")),
        }
        if "scenes" in copy:
            entry["scenes"] = copy["scenes"]
        result[locale] = entry
    return result


def resolve_scene_copies(args, jobs, scoped_builds):
    """Resolve exact source-relative keys before creating any staging directory."""
    if not any(copy and "scenes" in copy for _, copy in scoped_builds):
        return scoped_builds
    source = Path(os.path.abspath(args.source))
    root = source.parent if source.is_file() else source
    sources = {}
    for job in jobs:
        path = Path(os.path.abspath(job.source))
        try:
            key = path.relative_to(root).as_posix()
        except ValueError:
            raise SystemExit(f"Source is outside the source root: {path}")
        sources.setdefault(key, []).append(path)
    resolved_builds = []
    for scoped_root, copy in scoped_builds:
        if not copy or "scenes" not in copy:
            resolved_builds.append((scoped_root, copy))
            continue
        scenes = copy["scenes"]
        if not isinstance(scenes, dict):
            raise SystemExit("Scene captions must be an object keyed by source path")
        scene_copies = {}
        for key, override in scenes.items():
            if (not isinstance(key, str) or not key or "\\" in key or "\0" in key
                    or PurePosixPath(key).is_absolute() or PurePosixPath(key).as_posix() != key
                    or any(part in (".", "..") for part in key.split("/"))):
                raise SystemExit(f"Invalid scene key: {key!r}")
            matches = sources.get(key, [])
            if len(matches) != 1:
                raise SystemExit(f"Unknown or ambiguous scene key: {key!r}")
            if (not isinstance(override, dict) or not set(override) <= {"title", "subtitle"}
                    or any(not isinstance(value, str) for value in override.values())):
                raise SystemExit(f"Invalid caption for scene: {key!r}")
            scene_copies[matches[0]] = {field: override.get(field, copy[field])
                                       for field in ("title", "subtitle")}
        resolved_builds.append((scoped_root, {**copy, "_scene_copies": scene_copies}))
    return resolved_builds


def resolve_configured_args(args, config, defaults):
    configured = {key: config.get(key, default) for key, default in defaults.items()}
    return argparse.Namespace(**{**configured, **vars(args)})


def resolve_config_paths(args, config_path):
    resolved = argparse.Namespace(**vars(args))
    config_dir = Path(config_path).expanduser().resolve().parent
    for key in ("source", "output_root", "copy_file", "preview", "design_file", "mac_app", "mac_wallpaper"):
        value = getattr(resolved, key, None)
        if not value:
            continue
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = config_dir / path
        setattr(resolved, key, path)
    dock = mac_desktop.split_list(getattr(resolved, "mac_dock", None))
    if dock is not None:
        resolved.mac_dock = [str(path if (path := Path(entry).expanduser()).is_absolute() else config_dir / path)
                             for entry in dock]
    return resolved


def resolve_localized_builds(copy_file=None, locale=None):
    if not copy_file:
        return [(None, None)]
    localizations = load_localizations(copy_file)
    if locale:
        selected = localizations.get(locale)
        if selected is None:
            raise ValueError(f"Locale not found in copy file: {locale}")
        return [(locale, selected)]
    return sorted(localizations.items())


def default_font():
    for candidate in FONT_CANDIDATES:
        path = Path(candidate)
        if path.exists():
            return str(path)
    return None


def wrap_caption(text, width):
    def wrap(limit):
        return textwrap.wrap(text, width=limit, break_long_words=False, break_on_hyphens=False)

    lines = wrap(width)
    # Balance wrapped copy: narrow the limit while the line count holds, so the
    # last line is not a single stray word.
    for limit in range(width - 1, 0, -1):
        trial = wrap(limit)
        if len(trial) != len(lines) or len(lines) < 2:
            break
        lines = trial
    return "\n".join(lines) if lines else text


def caption_image_command(text, width, pointsize, font):
    command = ["-background", "none", "-fill", "#FFFFFF", "-gravity", "center"]
    if font:
        command.extend(["-font", font])
    return command + ["-pointsize", str(pointsize), "-size", f"{width}x", f"caption:{text}"]


def measure_caption(text, width, pointsize, font):
    """Use the same ImageMagick caption settings as rendering, including font wrapping."""
    result = subprocess.run(
        ["magick", *caption_image_command(text, width, pointsize, font), "-format", "%h", "info:"],
        check=True,
        text=True,
        capture_output=True,
    )
    return int(result.stdout.strip())


def caption_layout(width, height, template, copy, measure=None):
    """Reserve disjoint caption and frame regions using actual rendered text heights."""
    if TEMPLATES[template]["gravity"] is None:
        return CaptionLayout((), 0, height)
    measure = measure or measure_caption
    margin = max(1, round(min(width, height) * 0.06))
    text_width = max(1, width - 2 * margin)
    text_gap = max(1, round(width * 0.02))
    frame_gap = max(1, round(width * 0.04))
    font = default_font()
    measured = []
    for key, wrap_width, single_factor, wrapped_factor in (
        ("title", 26, 0.055, 0.046),
        ("subtitle", 34, 0.032, 0.028),
    ):
        text = copy.get(key, "").strip()
        if not text:
            continue
        text = wrap_caption(text, wrap_width)
        pointsize = max(1, round(width * (wrapped_factor if "\n" in text else single_factor)))
        measured.append((text, pointsize, measure(text, text_width, pointsize, font)))
    if not measured:
        return CaptionLayout((), 0, height)
    block_height = sum(item[2] for item in measured) + text_gap * (len(measured) - 1)
    if block_height + 2 * margin + frame_gap >= height:
        raise ValueError("Captions leave no room for the device frame; shorten the title or subtitle.")
    top = margin if template == "title-top" else height - margin - block_height
    layers = []
    for text, pointsize, text_height in measured:
        layers.append(CaptionLayer(text, pointsize, text_width, text_height, top, font))
        top += text_height + text_gap
    if template == "title-top":
        return CaptionLayout(tuple(layers), margin + block_height + frame_gap, height - margin)
    return CaptionLayout(tuple(layers), margin, layers[0].top - frame_gap)


def overlay_text_command(width, height, template, copy, layout=None):
    layout = layout or caption_layout(width, height, template, copy)
    gravity = TEMPLATES[template]["gravity"]
    command = []
    for layer in layout.layers:
        offset = layer.top if gravity == "north" else height - layer.top - layer.height
        command.extend([
            "(", *caption_image_command(layer.text, layer.width, layer.pointsize, layer.font), ")",
            "-gravity", gravity, "-geometry", f"+0+{offset}", "-composite",
        ])
    return command


def write_review_manifest(output_root, outputs):
    if not outputs:
        return None
    root = Path(output_root)
    family_order = {"iphone": 0, "ipad": 1}
    ordered = sorted((Path(path) for path in outputs), key=lambda path: (family_order.get(path.parent.name, 99), path.name))
    items = []
    current_family = None
    slot = 0
    for path in ordered:
        family = path.parent.name
        if family != current_family:
            current_family = family
            slot = 1
        else:
            slot += 1
        items.append(
            {
                "family": family,
                "slot": slot,
                "filename": path.name,
                "path": str(path),
            }
        )
    manifest_path = root / "asc_review.json"
    replace_text_file(manifest_path, json.dumps({"items": items}, indent=2))
    return manifest_path


def require_outputs(outputs, jobs, kinds):
    if outputs:
        return
    found = ", ".join(sorted({job.device for job in jobs})) or "none"
    raise SystemExit(f"No screenshots were produced for kind(s) {', '.join(kinds)} (inputs found for: {found}); "
                     "any inputs that failed are listed above as 'Skip ...'.")



@contextmanager
def promotion_lock(stage_parent):
    """Serialize cooperating builders; the OS releases the lock when the process exits."""
    try:
        import fcntl
    except ImportError:
        fcntl = None
        try:
            import msvcrt
        except ImportError:
            raise SystemExit("Safe screenshot promotion locking is unavailable on this platform")
    lock_path = stage_parent / ".asc-screens-promotion.lock"
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(lock_path, flags, 0o600)
    except OSError as exc:
        raise SystemExit(f"Cannot safely open promotion lock {lock_path}: {exc}") from exc
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or lock_path.is_symlink():
            raise SystemExit(f"Cannot safely use promotion lock {lock_path}")
        if fcntl is not None:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        else:
            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
    finally:
        os.close(descriptor)


def staged_intermediates(stage, scoped_builds, root):
    files = []
    for scoped_root, _ in scoped_builds:
        directory = stage / Path(scoped_root).relative_to(root) / "_framed"
        if directory.is_symlink():
            raise SystemExit(f"Cannot safely publish symlinked intermediates: {directory}")
        if not directory.exists():
            continue
        for parent, dirs, names in os.walk(directory, followlinks=False):
            for name in dirs:
                path = Path(parent) / name
                if path.is_symlink():
                    raise SystemExit(f"Cannot safely publish symlinked intermediates: {path}")
            for name in names:
                path = Path(parent) / name
                if path.is_symlink() or not path.is_file():
                    raise SystemExit(f"Cannot safely publish intermediate: {path}")
                files.append(path)
    return files


def build_complete_set(args, jobs, scoped_builds, targets, background_colors, template, process=process_kind):
    """Render in isolation, then promote only a complete set; retain failed work for inspection."""
    scoped_builds = resolve_scene_copies(args, jobs, scoped_builds)
    root = Path(args.output_root)
    for scoped_root, _ in scoped_builds:
        try:
            relative = Path(scoped_root).relative_to(root)
        except ValueError:
            raise SystemExit(f"Cannot safely stage output outside {root}: {scoped_root}")
        if ".." in relative.parts:
            raise SystemExit(f"Cannot safely stage output outside {root}: {scoped_root}")
    stage_parent = root / "_framed"
    if stage_parent.is_symlink():
        raise SystemExit(f"Cannot safely stage through symlink: {stage_parent}")
    # tempfile returns an absolute path. Resolve symlink/parent components first
    # so that it returns the directory it actually created.
    stage_parent = stage_parent.resolve()
    stage_parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="incomplete-", dir=stage_parent))
    expected = {}
    outputs = []
    try:
        for scoped_root, copy in scoped_builds:
            relative = Path(scoped_root).relative_to(root)
            staged_root = stage / relative
            scoped_args = argparse.Namespace(**vars(args))
            scoped_args.output_root = staged_root
            for kind, size in targets:
                for job in jobs:
                    if job.device == kind:
                        expected[output_path_for_source(staged_root / kind, job.source)] = job.source
                outputs.extend(process(scoped_args, jobs, kind, background_colors,
                                       target_size=size, template=template, copy=copy))
        require_outputs(outputs, jobs, [kind for kind, _ in targets])
        actual = [Path(path) for path in outputs]
        missing = [source for path, source in expected.items()
                   if path not in actual or not path.is_file() or path.is_symlink()]
        staged_files = {path for directory in {path.parent for path in expected}
                        if directory.is_dir() for path in directory.iterdir()
                        if path.suffix.lower() == ".png"}
        if missing or len(actual) != len(expected) or set(actual) != set(expected) or staged_files != set(expected):
            detail = ", ".join(str(source) for source in missing) or "unexpected or duplicate output"
            raise SystemExit(f"Incomplete screenshot set: {detail}; inspect {stage}")
        final_outputs = [root / path.relative_to(stage) for path in actual]
        intermediates = staged_intermediates(stage, scoped_builds, root)
        intermediate_destinations = [root / path.relative_to(stage) for path in intermediates]
        destinations = final_outputs + intermediate_destinations + [root / "asc_review.json", root / "asc_review.html", root / "asc_upload.json"]
        if len(set(destinations)) != len(destinations):
            raise SystemExit("Cannot safely publish overlapping output paths")
        with promotion_lock(stage_parent):
            # Avoid following links or crossing a mounted/symlinked output directory during promotion.
            protected = [Path(job.source) for job in jobs]
            for name in ("config", "copy_file", "mac_app", "mac_wallpaper", "frames_bin"):
                value = getattr(args, name, None)
                if value:
                    protected.append(Path(value))
            protected_paths = {path.resolve() for path in protected}
            identities = set()
            for path in protected:
                try:
                    info = path.stat()
                except OSError:
                    continue
                identities.add((info.st_dev, info.st_ino))
            for dest in destinations:
                parent = dest.parent
                while parent != root and parent != parent.parent:
                    if parent.is_symlink() or (parent.exists() and parent.stat().st_dev != stage.stat().st_dev):
                        raise SystemExit(f"Cannot safely publish through {parent}")
                    parent = parent.parent
                if dest.resolve() in protected_paths:
                    raise SystemExit(f"Cannot overwrite source or configuration: {dest}")
                if dest.is_symlink() or (dest.exists() and (not dest.is_file() or dest.stat().st_nlink > 1
                                                           or (dest.stat().st_dev, dest.stat().st_ino) in identities)):
                    raise SystemExit(f"Cannot safely replace {dest}")
            for source, dest in zip(intermediates, intermediate_destinations):
                if (dest.parent.name == "mac" and dest.parent.parent.name == "_framed"
                        and re.fullmatch(r"desktop-\d+x\d+\.json", dest.name)):
                    mac_desktop.rewrite_replay_paths(source, stage, root)
            backup = Path(tempfile.mkdtemp(prefix="backup-", dir=stage))
            backups = {}
            for index, dest in enumerate(destinations):
                if dest.exists():
                    saved = backup / str(index)
                    shutil.copy2(dest, saved)
                    backups[dest] = saved
            touched = []
            try:
                for source, dest in zip(actual + intermediates, final_outputs + intermediate_destinations):
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    touched.append((dest, source))
                    os.replace(source, dest)
                # Record before writing because a writer may fail after touching its destination.
                for dest, writer in ((root / "asc_review.json", write_review_manifest),
                                     (root / "asc_review.html", write_contact_sheet),
                                     (root / "asc_upload.json", write_upload_manifest)):
                    touched.append((dest, None))
                    writer(root, final_outputs)
            except BaseException:
                rollback_errors = []
                for dest, source in reversed(touched):
                    # A failed atomic rename leaves its staged source in place; a
                    # post-rename interrupt does not, so that destination needs restoring.
                    if source is not None and source.exists():
                        continue
                    try:
                        if dest in backups:
                            os.replace(backups[dest], dest)
                        else:
                            dest.unlink(missing_ok=True)
                    except BaseException as exc:
                        rollback_errors.append((dest, exc))
                for dest, exc in rollback_errors:
                    print(f"Could not restore {dest}: {exc}; recovery files remain in {backup}", file=sys.stderr)
                raise
    except BaseException:
        print(f"Incomplete screenshot work retained for inspection: {stage}", file=sys.stderr)
        raise
    try:
        shutil.rmtree(stage)
    except OSError as exc:
        print(f"Could not remove completed staging directory {stage}: {exc}", file=sys.stderr)
    return final_outputs

def write_upload_manifest(output_root, outputs):
    if not outputs:
        return None
    root = Path(output_root)
    # asc-screens-ci names its run so it can tell its own manifest from another build's.
    payload = {**run_id_header(), "locales": {}}
    for path in sorted((Path(path) for path in outputs)):
        relative = path.relative_to(root)
        if len(relative.parts) == 3:
            locale, family, filename = relative.parts
        elif len(relative.parts) == 2:
            family, filename = relative.parts
            locale = "default"
        else:
            raise ValueError(f"Unexpected output path: {path}")
        family_bucket = payload["locales"].setdefault(locale, {}).setdefault(family, [])
        family_bucket.append(
            {
                "slot": len(family_bucket) + 1,
                "filename": filename,
                "path": str(path),
                # Upload preflight refuses the file if its bytes no longer match this hash.
                "sha256": file_sha256(path),
            }
        )
    manifest_path = root / "asc_upload.json"
    replace_text_file(manifest_path, json.dumps(payload, indent=2))
    return manifest_path


def write_contact_sheet(output_root, outputs):
    if not outputs:
        return None
    root = Path(output_root)
    cards = []
    for path in sorted((Path(path) for path in outputs)):
        relative = path.relative_to(root)
        if len(relative.parts) == 3:
            locale, family, filename = relative.parts
        elif len(relative.parts) == 2:
            family, filename = relative.parts
            locale = "default"
        else:
            raise ValueError(f"Unexpected output path: {path}")
        url = escape(quote(relative.as_posix(), safe="/"), quote=True)
        label = escape(filename, quote=True)
        heading = escape(f"{locale} / {family}", quote=True)
        cards.append(
            "\n".join(
                [
                    '<article class="card">',
                    f"<h2>{heading}</h2>",
                    f'<a href="{url}"><img src="{url}" alt="{label}"></a>',
                    f"<p>{label}</p>",
                    "</article>",
                ]
            )
        )
    html = "\n".join(
        [
            "<!doctype html>",
            "<html><head><meta charset=\"utf-8\"><title>asc review</title>",
            "<style>body{font-family:-apple-system,BlinkMacSystemFont,sans-serif;background:#111827;color:#f9fafb;margin:24px}main{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:16px}.card{background:#1f2937;padding:16px;border-radius:8px}img{width:100%;height:auto;background:#000;border-radius:6px}h2{font-size:14px;margin:0 0 12px}p{font-size:12px;color:#d1d5db}</style>",
            "</head><body><main>",
            *cards,
            "</main></body></html>",
        ]
    )
    contact_sheet = root / "asc_review.html"
    contact_sheet.write_text(html, encoding="utf-8")
    return contact_sheet


def prompt_for_background(default_palette):
    if not sys.stdin.isatty():
        return default_palette
    raw = input(
        "Background color(s). Use 1 to 3 hexes, comma separated. "
        f"Enter for default {','.join(default_palette)}: "
    ).strip()
    if not raw:
        return default_palette
    return resolve_background_palette(raw)


def main():
    parser = argparse.ArgumentParser(description="Make App Store Connect screenshots and creative assets locally.")
    parser.add_argument("source", nargs="?", default=".", help="Screenshot folder, or creative artwork/video file or folder.")
    parser.add_argument("--config", help="JSON config file for repeatable runs.")
    parser.add_argument("--output-root", default="asc_out", help="Output folder.")
    parser.add_argument(
        "--frames-bin",
        default=default_frames_bin(),
        help=f"Apple Frames CLI. Default: ${FRAMES_BIN_ENV} if set, otherwise `frames` on PATH.",
    )
    parser.add_argument("--background", help="1 hex color or 3 hex colors, comma or space separated.")
    parser.add_argument("--theme", choices=["teslatlas", "purple"], default="teslatlas")
    parser.add_argument("--frame-color", default="Silver")
    parser.add_argument("--kind", choices=sorted(EXPORT_TARGETS), default="all")
    parser.add_argument("--template", choices=sorted(TEMPLATES), default="plain")
    parser.add_argument("--copy-file", help="JSON file with locale -> {title, subtitle, scenes}.")
    parser.add_argument("--locale", help="Select screenshot copy locale or label a creative export.")
    parser.add_argument("--asset", choices=["screenshots", *CREATIVE_PROFILES, "creative-all"], default="screenshots",
                        help="Export header/search/universal or In-App Event artwork instead of screenshots.")
    parser.add_argument("--asset-fit", choices=["contain", "cover"], default="contain",
                        help="Preserve the source aspect ratio using padding or a centered crop.")
    parser.add_argument("--design-file", help="JSON composition with app identity, headline, colours, and a complete product image.")
    parser.add_argument("--asset-fps", type=int, choices=[30, 60], default=30)
    parser.add_argument("--asset-max-duration", type=float, default=30,
                        help="Trim creative videos to at most this many seconds (maximum 30).")
    parser.add_argument("--asset-poster-time", type=float, default=0,
                        help="Seconds into the exported video to select its poster image.")
    parser.add_argument("--preview", help="Build a Mac/iPhone app preview video from an MP4.")
    parser.add_argument("--preview-size", default="886x1920", help="Preview export size, for example 886x1920.")
    parser.add_argument("--preview-fps", type=int, default=30)
    parser.add_argument("--preview-max-duration", type=int, default=30)
    mac = parser.add_argument_group("Mac screenshots")
    mac.add_argument("--mac-style", choices=["framed", "desktop", "fill"], default="framed",
                     help="framed: the window on a Mac desktop with menu bar and Dock, shown on a MacBook Pro (default). "
                          "desktop: the same desktop without the MacBook. fill: scale the capture to the whole screenshot.")
    mac.add_argument("--mac-app", help="The app's .app bundle (name and icon) or an icon image for the Dock.")
    mac.add_argument("--mac-app-name", help="App name shown in bold in the menu bar. Default: the bundle's name.")
    mac.add_argument("--mac-menus", help="Comma-separated menu titles. Default: File,Edit,View,Window,Help.")
    mac.add_argument("--mac-wallpaper", help="Desktop wallpaper image. Default: the screenshot background colours.")
    mac.add_argument("--mac-clock", help="Menu bar clock text. Default: today's date at 9:41.")
    mac.add_argument("--mac-dock", help="Comma-separated .app bundles or icon images kept in the Dock. Default: common macOS apps.")
    parser.add_argument("--check", action="store_true", help="Validate existing screenshots or the selected creative profile.")
    parser.add_argument("--validate", action=argparse.BooleanOptionalAction, default=True)
    defaults = {}
    # Record presence before merging so an explicitly supplied default still wins.
    for action in parser._actions:
        if action.dest != "help":
            defaults[action.dest] = action.default
            action.default = argparse.SUPPRESS
    parsed = parser.parse_args()
    explicit_options = set(vars(parsed))
    config_path = getattr(parsed, "config", None)
    args = resolve_configured_args(parsed, load_config(config_path) if config_path else {}, defaults)
    if config_path:
        args = resolve_config_paths(args, config_path)

    if args.asset != "screenshots":
        if args.preview:
            parser.error("Choose --asset or --preview in one run.")
        if args.copy_file or args.template != "plain":
            parser.error("Creative exports use source artwork; caption templates and copy files apply to screenshots.")
        try:
            if args.check:
                raise SystemExit(check_creative_assets(args.source, args.asset))
            background = (parse_background_spec(args.background)[0] if args.background
                          else resolve_background_palette(theme=args.theme)[0])
            design = load_creative_design(args.design_file) if args.design_file else None
            if design is not None:
                if args.frames_bin != defaults["frames_bin"] or "frames_bin" in explicit_options:
                    design["frames_bin"] = args.frames_bin
                if args.frame_color != defaults["frame_color"] or "frame_color" in explicit_options:
                    design["frame_color"] = args.frame_color
            outputs = process_creative_assets(
                args.source, args.output_root, args.asset, fit=args.asset_fit,
                background=background, fps=args.asset_fps,
                max_duration=args.asset_max_duration, poster_time=args.asset_poster_time,
                locale=args.locale,
                design=design,
            )
        except (ValueError, OSError, RuntimeError, subprocess.CalledProcessError) as exc:
            raise SystemExit(f"Creative export failed: {exc}") from exc
        print(f"Done: {len(outputs)} creative assets; review {Path(args.output_root) / 'asc_creative_review.html'}")
        return

    if args.design_file:
        parser.error("--design-file needs a creative --asset profile, such as header or creative-all.")

    if not shutil.which("magick"):
        raise SystemExit("Need ImageMagick: brew install imagemagick")

    if args.preview:
        if not shutil.which("ffmpeg"):
            raise SystemExit("Need ffmpeg: brew install ffmpeg")
        try:
            width, height = (int(part) for part in args.preview_size.lower().split("x", 1))
        except ValueError as exc:
            raise SystemExit("Use --preview-size WIDTHxHEIGHT") from exc
        output = process_app_preview(
            args.preview,
            args.output_root,
            size=(width, height),
            fps=args.preview_fps,
            max_duration=args.preview_max_duration,
        )
        print(f"Done: {output}")
        return

    if args.check:
        raise SystemExit(validate_existing_images(args.source))

    jobs = collect_jobs(args.source)
    if not jobs:
        # Exit 1 like a zero-output build; the previous upload manifest stays untouched.
        print("No screenshots found. Use PNG, JPG, JPEG, HEIC, HEIF, TIF, or TIFF.")
        raise SystemExit(1)
    kinds = [kind for kind, _size in expand_export_targets(args.kind)]
    require_unique_output_names([job for job in jobs if job.device in kinds])
    localized_builds = resolve_localized_builds(args.copy_file, args.locale)
    scoped_builds = scope_screenshot_builds(args.output_root, localized_builds)
    preflight_screenshot_destinations(args, jobs, scoped_builds, expand_export_targets(args.kind))
    if needs_frames(jobs, kinds, mac_style(args)):
        args.frames_bin = str(require_frames_bin(args.frames_bin))
    preflight_mac_desktop(args, jobs, kinds)

    background_colors = resolve_background_palette(args.background, args.theme)
    if not args.config and "background" not in explicit_options:
        background_colors = prompt_for_background(background_colors)

    outputs = build_complete_set(args, jobs, scoped_builds, expand_export_targets(args.kind),
                                 background_colors, args.template, process=process_kind)
    print(f"Done: {len(outputs)} screenshots")


if __name__ == "__main__":
    main()
