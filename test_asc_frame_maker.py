import io
import unittest
import json
import os
import shutil
from html.parser import HTMLParser
import subprocess
from pathlib import Path
from subprocess import CalledProcessError
from tempfile import TemporaryDirectory
from argparse import Namespace
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

from asc_creative import RUN_ID_ENV
from asc_screens import (
    APP_STORE_IPHONE_TARGETS,
    APP_STORE_MAC_TARGETS,
    app_preview_output_path,
    background_command,
    build_app_preview_command,
    caption_layout,
    classify_device_from_size,
    collect_jobs,
    derive_background_palette,
    expand_export_targets,
    default_frames_bin,
    find_frames_bin,
    fit_inside,
    expand_background_palette,
    list_pngs,
    load_config,
    load_localizations,
    composite,
    title_from_source,
    wrap_caption,
    overlay_text_command,
    output_path_for_source,
    resolve_background_palette,
    resolve_configured_args,
    resolve_config_paths,
    frame_inputs,
    ImageJob,
    process_app_preview,
    process_kind,
    process_mac,
    duplicate_output_names,
    needs_frames,
    require_frames_bin,
    target_for_kind,
    validate_output_dir,
    validate_screenshot_file,
    write_contact_sheet,
    write_review_manifest,
    write_upload_manifest,
)


class AscFrameMakerTests(unittest.TestCase):
    def test_interrupted_build_stages_inside_effective_symlinked_output_root(self):
        import asc_screens

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            child = root / "actual" / "child"
            child.mkdir(parents=True)
            link = root / "link"
            link.symlink_to(child, target_is_directory=True)
            output = link / ".." / "out"
            args = Namespace(output_root=output, mac_style="fill")
            capture = root / "capture.png"
            capture.write_bytes(b"original")
            jobs = [ImageJob(capture, "mac")]
            builds = [(output, None)]
            targets = [("mac", (2880, 1800))]

            def interrupt_render(scoped_args, *_args, **_kwargs):
                stage = Path(scoped_args.output_root)
                stage.mkdir(parents=True, exist_ok=True)
                (stage / "fixture.txt").write_text("started", encoding="utf-8")
                raise KeyboardInterrupt

            asc_screens.preflight_screenshot_destinations(args, jobs, builds, targets)
            with self.assertRaises(KeyboardInterrupt):
                asc_screens.build_complete_set(args, jobs, builds, targets, [], "plain", process=interrupt_render)
            self.assertFalse((root / "out").exists())
            staged_files = list((root / "actual" / "out" / "_framed").glob("incomplete-*/fixture.txt"))
            self.assertEqual(len(staged_files), 1)
            self.assertEqual(staged_files[0].read_text(encoding="utf-8"), "started")
            self.assertEqual(capture.read_bytes(), b"original")

            def finish_render(scoped_args, *_args, **_kwargs):
                staged_final = Path(scoped_args.output_root) / "mac" / "capture.png"
                staged_final.parent.mkdir(parents=True)
                staged_final.write_bytes(b"published")
                return [staged_final]

            published = asc_screens.build_complete_set(args, jobs, builds, targets, [], "plain", process=finish_render)
            self.assertFalse((root / "out").exists())
            final = output / "mac" / "capture.png"
            self.assertEqual(published, [final])
            self.assertEqual(final.read_bytes(), b"published")
            upload = json.loads((output / "asc_upload.json").read_text(encoding="utf-8"))
            self.assertEqual(upload["locales"]["default"]["mac"][0]["path"], str(final))
            self.assertTrue((output / "asc_review.html").is_file())
            self.assertTrue((output / "asc_review.json").is_file())

    def test_target_for_kind(self):
        self.assertEqual(target_for_kind("iphone"), (1320, 2868))
        self.assertEqual(target_for_kind("ipad"), (2064, 2752))
        self.assertEqual(target_for_kind("mac"), (2880, 1800))

    def test_iphone_target_uses_largest_app_store_size(self):
        portrait_targets = [size for size in APP_STORE_IPHONE_TARGETS if size[1] > size[0]]
        largest = max(portrait_targets, key=lambda size: size[0] * size[1])
        self.assertEqual(target_for_kind("iphone"), largest)

    def test_iphone_dimensions_from_apple_table_checked_2026_12_01(self):
        # https://developer.apple.com/help/app-store-connect/reference/app-information/screenshot-specifications
        for portrait in ((1179, 2556), (1206, 2622), (1260, 2736)):
            for size in (portrait, portrait[::-1]):
                with self.subTest(size=size):
                    report = validate_screenshot_file(Path("fixture.png"), "iphone",
                                                      size_reader=lambda _: size, alpha_reader=lambda _: False)
                    self.assertTrue(report.ok, report.problems)

    def test_mac_target_uses_largest_app_store_size(self):
        largest = max(APP_STORE_MAC_TARGETS, key=lambda size: size[0] * size[1])
        self.assertEqual(target_for_kind("mac"), largest)

    def test_fit_inside_preserves_aspect_ratio(self):
        self.assertEqual(fit_inside((1470, 3000), (1110, 2530)), (1110, 2265))
        self.assertEqual(fit_inside((2300, 3000), (1840, 2400)), (1840, 2400))

    def test_fit_inside_never_upscales(self):
        self.assertEqual(fit_inside((100, 200), (1000, 1000)), (100, 200))

    def test_output_path_for_source_is_png(self):
        output = output_path_for_source(Path("asc_out/iphone"), Path("01-home.jpg"))

        self.assertEqual(output, Path("asc_out/iphone/01-home.png"))

    def test_title_from_source_strips_ipad_suffix(self):
        self.assertEqual(title_from_source(Path("01-home-ipad.png")), "01-home")
        self.assertEqual(title_from_source(Path("01-home.png")), "01-home")

    def test_classify_device_from_size(self):
        self.assertEqual(classify_device_from_size(1284, 2778), "iphone")
        self.assertEqual(classify_device_from_size(1320, 2868), "iphone")
        self.assertEqual(classify_device_from_size(2064, 2752), "ipad")
        self.assertEqual(classify_device_from_size(2880, 1800), "mac")
        self.assertEqual(classify_device_from_size(3456, 2234), "mac")

    def test_validate_png_reports_wrong_size(self):
        report = validate_screenshot_file(Path("bad.png"), "iphone", size_reader=lambda _: (1080, 1920))

        self.assertFalse(report.ok)
        self.assertEqual(report.detected_size, (1080, 1920))
        self.assertTrue(any("size" in problem.lower() for problem in report.problems))

    def test_validate_png_rejects_alpha_channel(self):
        report = validate_screenshot_file(
            Path("bad.png"),
            "iphone",
            size_reader=lambda _: (1320, 2868),
            alpha_reader=lambda _: True,
        )

        self.assertFalse(report.ok)
        self.assertTrue(any("transparency" in problem.lower() for problem in report.problems))

    def test_validate_directory_counts_failures(self):
        reports = {
            Path("ok.png"): validate_screenshot_file(Path("ok.png"), "iphone", size_reader=lambda _: (1320, 2868), alpha_reader=lambda _: False),
            Path("bad.png"): validate_screenshot_file(Path("bad.png"), "iphone", size_reader=lambda _: (1080, 1920), alpha_reader=lambda _: False),
        }

        summary = validate_output_dir(
            Path("asc_out/iphone"),
            kind="iphone",
            files=[Path("ok.png"), Path("bad.png")],
            validator=lambda path, kind: reports[path],
        )

        self.assertEqual(summary.total, 2)
        self.assertEqual(summary.passed, 1)
        self.assertEqual(summary.failed, 1)

    def test_staged_outputs_are_validated_and_failure_prevents_publication(self):
        import asc_screens

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            sources = [root / "source" / f"0{i}.png" for i in (1, 2)]
            for source in sources:
                source.parent.mkdir(exist_ok=True)
                source.write_bytes(b"capture")
            out = root / "asc_out"
            out.mkdir()
            manifest = out / "asc_upload.json"
            manifest.write_bytes(b"old manifest")
            args = Namespace(output_root=out, frames_bin="frames", frame_color="Silver", validate=True)
            jobs = [ImageJob(source, "iphone") for source in sources]
            def composite_stub(kind, source, frame, output_dir, colors, **kwargs):
                output_dir.mkdir(parents=True, exist_ok=True)
                output = output_dir / source.name
                output.write_bytes(b"output")
                return output
            report = lambda path, kind: asc_screens.ValidationReport(path, False, ("invalid",), (1, 1))
            with patch("asc_screens.frame_inputs", return_value=[(p, p) for p in sources]), \
                    patch("asc_screens.composite", side_effect=composite_stub), \
                    patch("asc_screens.validate_screenshot_file", side_effect=report), \
                    patch("sys.stdout", new_callable=io.StringIO) as stdout:
                with self.assertRaises(SystemExit):
                    asc_screens.build_complete_set(args, jobs, [(out, {})], [("iphone", None)], [], "plain")
            self.assertIn("Validated 2 screenshot(s): 0 ok, 2 failed", stdout.getvalue())
            self.assertEqual(manifest.read_bytes(), b"old manifest")
            self.assertFalse((out / "iphone").exists())

    def test_explicit_generated_check_uses_manifest_and_reports_missing(self):
        import asc_screens

        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "asc_out"
            family = root / "iphone"
            family.mkdir(parents=True)
            for name in ("01.png", "02.png", "stale.png"):
                (family / name).write_bytes(b"fixture")
            (family / "_framed").mkdir()
            (family / "_framed" / "intermediate.png").touch()
            (root / "asc_upload.json").write_text(json.dumps({"locales": {"default": {"iphone": [
                {"filename": "01.png", "path": "/outside/not-used.png"}, {"filename": "02.png"}]}}}))
            seen = []
            def validator(path, kind):
                seen.append(path)
                return asc_screens.ValidationReport(path, True, (), (1320, 2868))
            with patch("asc_screens.image_size", return_value=(1320, 2868)), \
                    patch("asc_screens.validate_output_dir", side_effect=lambda directory, kind, files: asc_screens.ValidationSummary(
                        len(files), len(files), 0, tuple(validator(p, kind) for p in files))):
                self.assertEqual(asc_screens.validate_existing_images(family), 0)
                self.assertEqual(seen, [family / "01.png", family / "02.png"])
                (family / "02.png").unlink()
                with patch("sys.stderr", new_callable=io.StringIO) as stderr:
                    self.assertEqual(asc_screens.validate_existing_images(family), 1)
                    self.assertIn("02.png", stderr.getvalue())

    def test_explicit_generated_check_without_manifest_excludes_intermediates(self):
        import asc_screens
        with TemporaryDirectory() as tmp:
            family = Path(tmp) / "asc_out" / "iphone"
            framed = family / "_framed"
            framed.mkdir(parents=True)
            for path in (family / "01.png", family / "02.png", framed / "extra.png"):
                path.touch()
            with patch("asc_screens.image_size", return_value=(1320, 2868)), \
                    patch("asc_screens.validate_output_dir", return_value=asc_screens.ValidationSummary(2, 2, 0, ())) as validate:
                self.assertEqual(asc_screens.validate_existing_images(family), 0)
                self.assertEqual(validate.call_args.kwargs["files"], [family / "01.png", family / "02.png"])

    def test_manifest_check_rejects_escaping_filename(self):
        import asc_screens
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "asc_out"
            root.mkdir()
            (root / "asc_upload.json").write_text(json.dumps({"locales": {"default": {"iphone": [
                {"filename": "../outside.png"}]}}}))
            with patch("sys.stderr", new_callable=io.StringIO) as stderr:
                self.assertEqual(asc_screens.validate_existing_images(root), 1)
                self.assertIn("invalid filename", stderr.getvalue())

    def test_raw_subtree_ignores_unrelated_ancestor_manifest(self):
        import asc_screens
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "out"
            raw = root / "captures"
            raw.mkdir(parents=True)
            capture = raw / "shot.png"
            capture.touch()
            (root / "asc_upload.json").write_text(json.dumps({"locales": {"default": {"iphone": [
                {"filename": "final.png"}]}}}))
            with patch("asc_screens.image_size", return_value=(1320, 2868)), \
                    patch("asc_screens.validate_output_dir", return_value=asc_screens.ValidationSummary(1, 1, 0, ())) as validate:
                self.assertEqual(asc_screens.validate_existing_images(raw), 0)
                self.assertEqual(validate.call_args.kwargs["files"], [capture])

    def test_manifest_check_ignores_intermediates_and_duplicate_entries(self):
        import asc_screens
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "asc_out"
            (root / "iphone").mkdir(parents=True)
            (root / "iphone" / "final.png").touch()
            (root / "_framed" / "iphone").mkdir(parents=True)
            (root / "_framed" / "iphone" / "extra.png").touch()
            (root / "asc_upload.json").write_text(json.dumps({"locales": {
                "default": {"iphone": [{"filename": "final.png"}, {"filename": "final.png"}]},
                "_framed": {"iphone": [{"filename": "extra.png"}]}}}))
            with patch("asc_screens.image_size", return_value=(1320, 2868)), \
                    patch("asc_screens.validate_output_dir", return_value=asc_screens.ValidationSummary(1, 1, 0, ())) as validate:
                self.assertEqual(asc_screens.validate_existing_images(root), 0)
                self.assertEqual(validate.call_args.kwargs["files"], [root / "iphone" / "final.png"])

    def test_manifest_family_controls_validation_including_landscape_ipad(self):
        import asc_screens
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "out"
            for family in ("iphone", "ipad"):
                (root / family).mkdir(parents=True)
                (root / family / "shot.png").touch()
            (root / "asc_upload.json").write_text(json.dumps({"locales": {"default": {
                "iphone": [{"filename": "shot.png"}], "ipad": [{"filename": "shot.png"}]}}}))
            sizes = {"iphone": (2064, 2752), "ipad": (2752, 2064)}
            def validate(directory, kind, files):
                reports = tuple(asc_screens.validate_screenshot_file(p, kind, size_reader=lambda _: sizes[kind],
                                                                     alpha_reader=lambda _: False) for p in files)
                passed = sum(report.ok for report in reports)
                return asc_screens.ValidationSummary(len(reports), passed, len(reports) - passed, reports)
            with patch("asc_screens.validate_output_dir", side_effect=validate), \
                    patch("sys.stdout", new_callable=io.StringIO) as output:
                self.assertEqual(asc_screens.validate_existing_images(root), 1)
                self.assertIn("FAIL", output.getvalue())
                self.assertIn("OK", output.getvalue())

    def test_default_locale_directory_is_reconstructed_safely(self):
        import asc_screens
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "out"
            family = root / "default" / "iphone"
            family.mkdir(parents=True)
            (family / "shot.png").touch()
            (root / "asc_upload.json").write_text(json.dumps({"locales": {"default": {"iphone": [
                {"filename": "shot.png", "path": "/elsewhere/shot.png"}]}}}))
            with patch("asc_screens.validate_output_dir", return_value=asc_screens.ValidationSummary(1, 1, 0, ())) as validate:
                self.assertEqual(asc_screens.validate_existing_images(root), 0)
                self.assertEqual(validate.call_args.kwargs["files"], [family / "shot.png"])

    def test_default_manifest_hint_never_selects_stale_alternate(self):
        import asc_screens
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "out"
            stale = root / "iphone" / "shot.png"
            actual = root / "default" / "iphone" / "shot.png"
            for path in (stale, actual):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            (root / "asc_upload.json").write_text(json.dumps({"locales": {"default": {"iphone": [
                {"filename": "shot.png", "path": str(actual)}]}}}))
            with patch("asc_screens.validate_output_dir", return_value=asc_screens.ValidationSummary(1, 1, 0, ())) as validate:
                self.assertEqual(asc_screens.validate_existing_images(stale.parent), 1)
                validate.assert_not_called()
                self.assertEqual(asc_screens.validate_existing_images(actual.parent), 0)
                self.assertEqual(validate.call_args.kwargs["files"], [actual])

    def test_relative_default_hint_survives_cwd_change_and_missing_actual(self):
        import asc_screens
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "build" / "asc_out"
            stale = root / "iphone" / "shot.png"
            actual = root / "default" / "iphone" / "shot.png"
            stale.parent.mkdir(parents=True)
            stale.touch()
            actual.parent.mkdir(parents=True)
            (root / "asc_upload.json").write_text(json.dumps({"locales": {"default": {"iphone": [
                {"filename": "shot.png", "path": "asc_out/default/iphone/shot.png"}]}}}))
            cwd = os.getcwd()
            try:
                os.chdir(tmp)
                with patch("asc_screens.validate_output_dir") as validate, \
                        patch("sys.stderr", new_callable=io.StringIO) as stderr:
                    self.assertEqual(asc_screens.validate_existing_images(root), 1)
                    self.assertIn(str(actual), stderr.getvalue())
                    self.assertEqual(asc_screens.validate_existing_images(stale.parent), 1)
                    validate.assert_not_called()
            finally:
                os.chdir(cwd)

    def test_native_relative_default_root_hints_select_actual_layout(self):
        import asc_screens
        for localized in (False, True):
            with self.subTest(localized=localized), TemporaryDirectory() as tmp:
                cwd = os.getcwd()
                try:
                    os.chdir(tmp)
                    root = Path("default")
                    actual = root / ("default/iphone" if localized else "iphone") / "shot.png"
                    stale = root / ("iphone" if localized else "default/iphone") / "shot.png"
                    for path, contents in ((actual, b"actual"), (stale, b"stale")):
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(contents)
                    write_upload_manifest(root, [actual])
                    absolute_root = root.resolve()
                    os.chdir(cwd)
                    with patch("asc_screens.validate_output_dir", return_value=asc_screens.ValidationSummary(1, 1, 0, ())) as validate:
                        self.assertEqual(asc_screens.validate_existing_images(absolute_root), 0)
                        self.assertEqual(validate.call_args.kwargs["files"], [absolute_root / actual.relative_to(root)])
                        self.assertEqual(asc_screens.validate_existing_images(absolute_root / stale.parent.relative_to(root)), 1)
                    self.assertEqual((absolute_root / actual.relative_to(root)).read_bytes(), b"actual")
                    self.assertEqual((absolute_root / stale.relative_to(root)).read_bytes(), b"stale")
                finally:
                    os.chdir(cwd)

    def test_native_default_root_ambiguous_or_missing_actual_fails_closed(self):
        import asc_screens
        with TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            try:
                os.chdir(tmp)
                root = Path("default")
                actual = root / "iphone" / "shot.png"
                stale = root / "default" / "iphone" / "shot.png"
                for path in (actual, stale):
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b"same")
                write_upload_manifest(root, [actual])
                absolute_root = root.resolve()
                os.chdir(cwd)
                with patch("asc_screens.validate_output_dir") as validate, patch("sys.stderr", new_callable=io.StringIO):
                    self.assertEqual(asc_screens.validate_existing_images(absolute_root), 1)
                    (absolute_root / "iphone" / "shot.png").unlink()
                    self.assertEqual(asc_screens.validate_existing_images(absolute_root), 1)
                    validate.assert_not_called()
            finally:
                os.chdir(cwd)

    def test_nested_raw_family_ignores_unrelated_manifest(self):
        import asc_screens
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "out"
            raw = root / "captures" / "iphone"
            raw.mkdir(parents=True)
            (raw / "shot.png").touch()
            (root / "asc_upload.json").write_text(json.dumps({"locales": {"default": {"iphone": [
                {"filename": "other.png"}]}}}))
            with patch("asc_screens.image_size", return_value=(1320, 2868)), \
                    patch("asc_screens.validate_output_dir", return_value=asc_screens.ValidationSummary(1, 1, 0, ())) as validate:
                self.assertEqual(asc_screens.validate_existing_images(raw), 0)
                self.assertEqual(validate.call_args.kwargs["files"], [raw / "shot.png"])

    def test_explicit_family_symlink_outside_manifest_root_is_rejected(self):
        import asc_screens
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "out"
            sibling = Path(tmp) / "sibling"
            root.mkdir()
            sibling.mkdir()
            (sibling / "shot.png").touch()
            (root / "iphone").symlink_to(sibling, target_is_directory=True)
            (root / "asc_upload.json").write_text(json.dumps({"locales": {"default": {"iphone": [
                {"filename": "shot.png"}]}}}))
            with patch("sys.stderr", new_callable=io.StringIO):
                self.assertEqual(asc_screens.validate_existing_images(root / "iphone"), 1)

    def test_empty_explicit_generated_check_returns_one(self):
        import asc_screens
        with TemporaryDirectory() as tmp:
            family = Path(tmp) / "asc_out" / "iphone"
            family.mkdir(parents=True)
            self.assertEqual(asc_screens.validate_existing_images(family), 1)

    def test_expand_kind_selection_for_iphone_latest(self):
        self.assertEqual(expand_export_targets("iphone-latest"), [("iphone", (1320, 2868))])

    def test_expand_kind_selection_for_iphone_medium(self):
        self.assertEqual(expand_export_targets("iphone-medium"), [("iphone", (1206, 2622))])
        self.assertEqual(expand_export_targets("iphone"), [("iphone", (1320, 2868))])

    def test_cli_passes_medium_selection_to_builder(self):
        import asc_screens

        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.png"
            source.touch()
            argv = ["asc-screens", str(source), "--kind", "iphone-medium", "--background", "#101010",
                    "--output-root", str(Path(tmp) / "out")]
            with patch("sys.argv", argv), patch("asc_screens.collect_jobs", return_value=[ImageJob(source, "iphone")]), \
                    patch("asc_screens.shutil.which", return_value="/usr/bin/magick"), \
                    patch("asc_screens.require_frames_bin", return_value=Path("frames")), \
                    patch("asc_screens.build_complete_set", return_value=[Path("out/iphone/source.png")]) as build:
                asc_screens.main()
        self.assertEqual(build.call_args.args[3], [("iphone", (1206, 2622))])

    def test_medium_composite_scales_frame_and_caption_geometry(self):
        copy = {"title": "A short title", "subtitle": ""}
        def measure(text, width, pointsize, font):
            return pointsize

        with TemporaryDirectory() as tmp, patch("asc_screens.image_size", return_value=(2000, 4000)), \
                patch("asc_screens.measure_caption", side_effect=measure), \
                patch("asc_screens.background_command", return_value=[]) as background, \
                patch("asc_screens.run") as run_mock:
            output = composite("iphone", Path("source.png"), Path("frame.png"), Path(tmp) / "iphone",
                               ["#000000"] * 3, target_size=(1206, 2622), template="title-top", copy=copy)
        self.assertEqual(output, Path(tmp) / "iphone" / "source.png")
        background.assert_called_once_with(1206, 2622, ["#000000"] * 3)
        command = run_mock.call_args.args[0]
        frame = command[command.index("frame.png"):]
        width, height = map(int, frame[frame.index("-resize") + 1].rstrip("!").split("x"))
        layout = caption_layout(1206, 2622, "title-top", copy, measure=measure)
        top = int(frame[frame.index("-geometry") + 1].split("+")[-1])
        self.assertEqual((width, height), fit_inside((2000, 4000), (987, 2240)))
        self.assertGreaterEqual(top, layout.frame_top)
        self.assertLessEqual(top + height, layout.frame_bottom)
        large = caption_layout(1320, 2868, "title-top", copy, measure=measure)
        self.assertAlmostEqual(layout.layers[0].pointsize / large.layers[0].pointsize, 1206 / 1320, delta=0.02)

    def test_expand_kind_selection_for_all_latest(self):
        self.assertEqual(
            expand_export_targets("all-latest"),
            [("iphone", (1320, 2868)), ("ipad", (2064, 2752)), ("mac", (2880, 1800))],
        )

    def test_expand_kind_selection_for_mac(self):
        self.assertEqual(expand_export_targets("mac"), [("mac", (2880, 1800))])

    def test_default_frames_bin_is_path_lookup_without_environment(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ASC_SCREENS_FRAMES_BIN", None)
            self.assertEqual(default_frames_bin(), "frames")

    def test_default_frames_bin_uses_environment(self):
        with patch.dict(os.environ, {"ASC_SCREENS_FRAMES_BIN": "/opt/apple-frames/bin/frames"}):
            self.assertEqual(default_frames_bin(), "/opt/apple-frames/bin/frames")

    def test_find_frames_bin_prefers_existing_explicit_path(self):
        with TemporaryDirectory() as tmp:
            frames = Path(tmp) / "frames"
            frames.touch()

            with patch("asc_screens.shutil.which", return_value="/usr/bin/frames"):
                self.assertEqual(find_frames_bin(str(frames)), frames)

    def test_find_frames_bin_falls_back_to_path_lookup(self):
        with patch("asc_screens.shutil.which", return_value="/usr/local/bin/frames"):
            self.assertEqual(find_frames_bin("/no/such/dir/frames"), Path("/usr/local/bin/frames"))
            self.assertEqual(find_frames_bin("frames"), Path("/usr/local/bin/frames"))

    def test_find_frames_bin_reads_environment_default(self):
        with TemporaryDirectory() as tmp:
            frames = Path(tmp) / "frames"
            frames.touch()

            with patch.dict(os.environ, {"ASC_SCREENS_FRAMES_BIN": str(frames)}):
                self.assertEqual(find_frames_bin(), frames)

    def test_require_frames_bin_exits_when_missing(self):
        with patch("asc_screens.shutil.which", return_value=None):
            with self.assertRaises(SystemExit) as raised:
                require_frames_bin("frames")

        self.assertIn("ASC_SCREENS_FRAMES_BIN", str(raised.exception))

    def test_load_config_reads_json_file(self):
        with TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "asc-screens.json"
            config_path.write_text(json.dumps({"source": "./shots", "output_root": "build/asc"}), encoding="utf-8")

            config = load_config(config_path)

        self.assertEqual(config["source"], "./shots")
        self.assertEqual(config["output_root"], "build/asc")

    def test_resolve_configured_args_uses_config_for_defaulted_values(self):
        args = Namespace(kind="all", config="asc-screens.json", validate=True)
        defaults = {
            "source": ".",
            "output_root": "asc_out",
            "frames_bin": "/opt/apple-frames/bin/frames",
            "background": None,
            "theme": "teslatlas",
            "frame_color": "Silver",
            "kind": "all",
            "check": False,
            "validate": True,
            "config": None,
        }

        resolved = resolve_configured_args(
            args,
            {"source": "./shots", "output_root": "build/asc", "kind": "iphone-latest", "check": True,
             "validate": False},
            defaults,
        )

        self.assertEqual(resolved.source, "./shots")
        self.assertEqual(resolved.output_root, "build/asc")
        self.assertEqual(resolved.kind, "all")
        self.assertTrue(resolved.check)
        self.assertTrue(resolved.validate)

    def test_cli_explicit_default_values_override_config(self):
        import asc_screens

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "asc-screens.json"
            config.write_text(json.dumps({"source": "configured", "kind": "mac", "validate": False}),
                              encoding="utf-8")
            capture = root / "01.png"
            with patch("sys.argv", ["asc-screens", ".", "--config", str(config), "--kind=all", "--validate"]), \
                    patch("asc_screens.shutil.which", return_value="magick"), \
                    patch("asc_screens.collect_jobs", return_value=[ImageJob(capture, "iphone")]) as collect, \
                    patch("asc_screens.preflight_screenshot_destinations"), \
                    patch("asc_screens.needs_frames", return_value=False), \
                    patch("asc_screens.preflight_mac_desktop"), \
                    patch("asc_screens.build_complete_set", return_value=[]) as build:
                asc_screens.main()
            collect.assert_called_once_with(root.resolve())
            args, _, _, targets, *_ = build.call_args.args
            self.assertTrue(args.validate)
            self.assertEqual(targets, expand_export_targets("all"))

    def test_resolve_config_paths_uses_config_directory(self):
        args = Namespace(
            source="shots",
            output_root="build/asc",
            copy_file="copy.json",
        )

        resolved = resolve_config_paths(args, Path("/tmp/spec/asc-screens.json"))

        self.assertEqual(resolved.source, Path("/tmp/spec/shots").resolve())
        self.assertEqual(resolved.output_root, Path("/tmp/spec/build/asc").resolve())
        self.assertEqual(resolved.copy_file, Path("/tmp/spec/copy.json").resolve())

    def test_write_review_manifest_lists_outputs_in_order(self):
        with TemporaryDirectory() as tmp:
            output_root = Path(tmp)
            outputs = [
                output_root / "iphone" / "02-home.png",
                output_root / "iphone" / "01-login.png",
                output_root / "ipad" / "03-settings.png",
            ]
            for output in outputs:
                output.parent.mkdir(parents=True, exist_ok=True)
                output.touch()

            manifest_path = write_review_manifest(output_root, outputs)
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        self.assertEqual(manifest["items"][0]["slot"], 1)
        self.assertEqual(manifest["items"][0]["family"], "iphone")
        self.assertEqual(manifest["items"][0]["filename"], "01-login.png")
        self.assertEqual(manifest["items"][2]["family"], "ipad")

    def test_write_review_manifest_skips_when_no_outputs(self):
        with TemporaryDirectory() as tmp:
            self.assertIsNone(write_review_manifest(Path(tmp), []))

    def test_write_contact_sheet_creates_html_preview(self):
        with TemporaryDirectory() as tmp:
            output_root = Path(tmp)
            outputs = [
                output_root / "en-GB" / "iphone" / "01-login.png",
                output_root / "en-GB" / "iphone" / "02-home.png",
            ]
            for output in outputs:
                output.parent.mkdir(parents=True, exist_ok=True)
                output.touch()

            contact_sheet = write_contact_sheet(output_root, outputs)
            html = contact_sheet.read_text(encoding="utf-8")

        self.assertIn("01-login.png", html)
        self.assertIn("en-GB", html)
        self.assertIn("iphone", html)

    def test_contact_sheet_escapes_labels_and_links_to_moved_images(self):
        class CardParser(HTMLParser):
            def __init__(self):
                super().__init__(convert_charrefs=True)
                self.cards = []
                self.current = None
                self.text_tag = None

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == "article":
                    self.current = {"headings": [], "paragraphs": [], "links": [], "images": []}
                    self.cards.append(self.current)
                elif self.current is not None:
                    if tag in ("h2", "p"):
                        self.text_tag = tag
                    elif tag == "a":
                        self.current["links"].append(attrs)
                    elif tag == "img":
                        self.current["images"].append(attrs)
                    else:
                        raise AssertionError(f"Unexpected card element: {tag}")

            def handle_endtag(self, tag):
                if tag in ("h2", "p"):
                    self.text_tag = None
                elif tag == "article":
                    self.current = None

            def handle_data(self, data):
                if self.current is not None and self.text_tag:
                    key = "headings" if self.text_tag == "h2" else "paragraphs"
                    self.current[key].append(data)

        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "review"
            locale = "en&é" if os.name == "nt" else 'en<&"é'
            filename = "02 100% #&é.png" if os.name == "nt" else '02 100% #?&"é.png'
            paths = [
                root / locale / "iphone" / filename,
                root / locale / "iphone" / "01-first.png",
            ]
            for index, path in enumerate(paths):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(f"fixture-{index}".encode())
            original_bytes = {path.name: path.read_bytes() for path in paths}
            write_contact_sheet(root, paths)
            moved = Path(tmp) / "moved"
            root.rename(moved)
            parser = CardParser()
            parser.feed((moved / "asc_review.html").read_text(encoding="utf-8"))

            self.assertEqual(len(parser.cards), 2)
            for card, path in zip(parser.cards, sorted(paths)):
                self.assertEqual(card["headings"], [f"{locale} / iphone"])
                self.assertEqual(card["paragraphs"], [path.name])
                self.assertEqual(len(card["links"]), 1)
                self.assertEqual(len(card["images"]), 1)
                url = card["links"][0]["href"]
                self.assertEqual(card["images"][0], {"src": url, "alt": path.name})
                parsed = urlsplit(url)
                self.assertFalse(parsed.scheme or parsed.netloc or parsed.query or parsed.fragment)
                self.assertEqual((moved / unquote(parsed.path)).read_bytes(), original_bytes[path.name])
            self.assertIn("%25", parser.cards[1]["links"][0]["href"])
            self.assertIn("%23", parser.cards[1]["links"][0]["href"])
            if "?" in filename:
                self.assertIn("%3F", parser.cards[1]["links"][0]["href"])

    def test_load_localizations_reads_locale_copy(self):
        with TemporaryDirectory() as tmp:
            copy_path = Path(tmp) / "copy.json"
            copy_path.write_text(
                json.dumps(
                    {
                        "en-GB": {"title": "Fast EV planning", "subtitle": "Route, charge, arrive"},
                        "de-DE": {"title": "Schnelle EV Planung", "subtitle": "Route, laden, ankommen"},
                    }
                ),
                encoding="utf-8",
            )

            localizations = load_localizations(copy_path)

        self.assertEqual(localizations["en-GB"]["title"], "Fast EV planning")
        self.assertEqual(localizations["de-DE"]["subtitle"], "Route, laden, ankommen")

    def test_scene_copy_uses_one_ordered_build_for_each_iphone_preset(self):
        import asc_screens

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            source.mkdir()
            jobs = []
            for i in range(1, 8):
                path = source / f"{i:02}.png"
                path.write_bytes(f"capture {i}".encode())
                jobs.append(ImageJob(path, "iphone"))
            originals = [job.source.read_bytes() for job in jobs]
            for preset in ("iphone", "iphone-medium"):
                out = root / preset
                args = Namespace(source=source, output_root=out, frames_bin="frames", frame_color="Silver", validate=False)
                copy = {"title": "Default", "subtitle": "Shared", "scenes": {
                    "01.png": {"title": "First"}, "02.png": {"title": "Second", "subtitle": "Detail"}}}
                seen = []
                def fake_composite(kind, capture, frame, output_dir, colors, **kwargs):
                    seen.append((capture.name, kwargs["copy"]["title"], kwargs["copy"]["subtitle"], kwargs["target_size"]))
                    output_dir.mkdir(parents=True, exist_ok=True)
                    output = output_dir / capture.name
                    output.write_bytes(b"synthetic output")
                    return output
                with patch("asc_screens.frame_inputs", return_value=[(job.source, job.source) for job in jobs]), \
                        patch("asc_screens.composite", side_effect=fake_composite), \
                        patch("asc_screens.write_review_manifest"), patch("asc_screens.write_contact_sheet"), \
                        patch("asc_screens.write_upload_manifest"):
                    outputs = asc_screens.build_complete_set(args, jobs, [(out / "en-GB", copy)],
                                                            expand_export_targets(preset), [], "title-top")
                self.assertEqual([item[0] for item in seen], [job.source.name for job in jobs])
                self.assertEqual([item[1:3] for item in seen], [("First", "Shared"), ("Second", "Detail")] + [("Default", "Shared")] * 5)
                self.assertEqual([item[3] for item in seen], [expand_export_targets(preset)[0][1]] * 7)
                self.assertEqual(len(outputs), 7)
            self.assertEqual([job.source.read_bytes() for job in jobs], originals)

    def test_scene_keys_are_refused_before_staging(self):
        import asc_screens

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            source.mkdir()
            capture = source / "01.png"
            capture.write_bytes(b"original")
            output = root / "out"
            args = Namespace(source=source, output_root=output)
            for scenes, jobs in (({"missing.png": {}}, [ImageJob(capture, "iphone")]),
                                 ({"./01.png": {}}, [ImageJob(capture, "iphone")]),
                                 ({"../01.png": {}}, [ImageJob(capture, "iphone")]),
                                 ({"01.png": {"title": 3}}, [ImageJob(capture, "iphone")]),
                                 ({"01.png": {}}, [ImageJob(capture, "iphone")] * 2)):
                with self.subTest(scenes=scenes, jobs=len(jobs)):
                    copy = {"title": "Default", "subtitle": "", "scenes": scenes}
                    with self.assertRaises(SystemExit):
                        asc_screens.build_complete_set(args, jobs, [(output / "en-GB", copy)], [("iphone", None)], [], "title-top")
                    self.assertFalse(output.exists())
                    self.assertEqual(capture.read_bytes(), b"original")

    def test_legacy_locale_copy_is_used_for_each_source(self):
        args = Namespace(output_root="unused", frames_bin="frames", frame_color="Silver", validate=False)
        captures = [Path("01.png"), Path("02.png")]
        copy = {"title": "Same", "subtitle": "Copy"}
        with patch("asc_screens.frame_inputs", return_value=[(p, p) for p in captures]), \
                patch("asc_screens.composite", return_value=Path("out.png")) as render:
            process_kind(args, [], "iphone", [], template="title-top", copy=copy)
        self.assertEqual([call.kwargs["copy"] for call in render.call_args_list], [copy, copy])

    def test_duplicate_scene_key_is_refused_before_rendering_or_publication(self):
        import asc_screens

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            (source / "iphone").mkdir(parents=True)
            capture = source / "iphone" / "01.png"
            capture.write_bytes(b"original")
            output = root / "out"
            output.mkdir()
            manifest = output / "asc_upload.json"
            manifest.write_bytes(b"previous manifest")
            copy = root / "copy.json"
            copy.write_text('{"en-GB":{"scenes":{"iphone/01.png":{"title":"First"},'
                            '"iphone/01.png":{"title":"Second"}}}}', encoding="utf-8")
            with patch("sys.argv", ["asc-screens", str(source), "--copy-file", str(copy),
                                    "--kind", "iphone", "--output-root", str(output)]), \
                    patch("asc_screens.shutil.which", return_value="magick"), \
                    patch("asc_screens.require_frames_bin") as frames, \
                    patch("asc_screens.build_complete_set") as build:
                with self.assertRaisesRegex(SystemExit, "Duplicate copy file key 'iphone/01.png'"):
                    asc_screens.main()
            frames.assert_not_called()
            build.assert_not_called()
            self.assertEqual(capture.read_bytes(), b"original")
            self.assertEqual(manifest.read_bytes(), b"previous manifest")

    def test_overlay_text_command_uses_bottom_template(self):
        with patch("asc_screens.measure_caption", return_value=90):
            command = overlay_text_command(1320, 2868, "title-bottom", {"title": "Fast EV planning", "subtitle": "Route, charge, arrive"})

        self.assertIn("-gravity", command)
        self.assertIn("south", command)
        self.assertTrue(any("Fast EV planning" in part for part in command))
        self.assertTrue(any("Route, charge, arrive" in part for part in command))

    @patch("asc_screens.run")
    @patch("asc_screens.measure_caption", return_value=90)
    @patch("asc_screens.background_command", return_value=[])
    @patch("asc_screens.image_size", return_value=(100, 200))
    @patch("asc_screens.fit_inside", return_value=(100, 200))
    def test_composite_uses_filename_title_when_copy_missing(self, _fit_inside, _image_size, _background_command, _measure_caption, run_mock):
        with TemporaryDirectory() as tmp:
            composite("iphone", Path("launch-screen-ipad.png"), Path("frame.png"), Path(tmp), ["#000000", "#111111", "#222222"], template="title-top")

        command = run_mock.call_args.args[0]
        self.assertIn("caption:launch-screen", command)

    @unittest.skipUnless(shutil.which("magick"), "ImageMagick is required")
    def test_composite_treats_percent_patterns_in_final_path_as_literal(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            frame = root / "frame.png"
            subprocess.run(["magick", "-size", "1x1", "xc:black", str(frame)], check=True)
            victim = root / "original.png"
            victim.write_bytes(b"original capture")
            transformed_dir = root / "output00"
            transformed_dir.mkdir()
            os.link(victim, transformed_dir / "capture00.png")
            output_dir = root / "output%02d"
            output = composite("iphone", Path("capture%02d.png"), frame, output_dir,
                               ["#000000"] * 3, target_size=(1, 1))
            self.assertEqual(victim.read_bytes(), b"original capture")
            self.assertTrue(output.is_file())
            self.assertEqual(output, output_dir / "capture%02d.png")

    @unittest.skipUnless(shutil.which("magick"), "ImageMagick is required")
    def test_mac_fill_writes_one_final_for_a_multipage_capture(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "capture.tiff"
            subprocess.run(["magick", "-size", "1x1", "xc:red", "xc:blue", str(source)], check=True)
            victim = root / "original.png"
            victim.write_bytes(b"original capture")
            output_dir = root / "out" / "mac"
            output_dir.mkdir(parents=True)
            os.link(victim, output_dir / "capture-0.png")
            args = Namespace(output_root=root / "out", mac_style="fill", validate=False)
            outputs = process_mac(args, [ImageJob(source, "mac")], target_size=(1, 1))
            self.assertEqual(victim.read_bytes(), b"original capture")
            self.assertEqual(outputs, [output_dir / "capture.png"])
            self.assertTrue(outputs[0].is_file())
            self.assertFalse((output_dir / "capture-1.png").exists())

    def test_captioned_composites_keep_wrapped_text_and_frames_disjoint(self):
        copy = {
            "title": "Your whole server fleet at a glance",
            "subtitle": "Live health, storage and alerts across all your servers",
        }

        def measured_height(text, width, pointsize, font):
            return round(pointsize * 1.2 * (text.count("\n") + 1))

        for kind, size, framed_size in (
            ("iphone", (1320, 2868), (1500, 3100)),
            ("ipad", (2064, 2752), (2300, 3000)),
        ):
            for template in ("title-top", "title-bottom"):
                with self.subTest(kind=kind, template=template):
                    layout = caption_layout(*size, template, copy, measure=measured_height)
                    self.assertTrue(all("\n" in layer.text for layer in layout.layers))
                    self.assertGreater(layout.layers[0].top, 0)
                    self.assertLess(layout.layers[-1].top + layout.layers[-1].height, size[1])
                    self.assertLess(layout.layers[0].top + layout.layers[0].height, layout.layers[1].top)
                    with TemporaryDirectory() as tmp:
                        with patch("asc_screens.image_size", return_value=framed_size), patch(
                            "asc_screens.measure_caption", side_effect=measured_height
                        ), patch("asc_screens.run") as run_mock:
                            composite(kind, Path("source.png"), Path("frame.png"), Path(tmp), ["#000000"] * 3, template=template, copy=copy)
                    command = run_mock.call_args.args[0]
                    frame_command = command[command.index("frame.png"):]
                    frame_top = int(frame_command[frame_command.index("-geometry") + 1].split("+")[-1])
                    frame_height = int(frame_command[frame_command.index("-resize") + 1].rstrip("!").split("x")[1])
                    self.assertGreater(frame_height, size[1] // 2)
                    self.assertGreaterEqual(frame_top, layout.frame_top)
                    self.assertLessEqual(frame_top + frame_height, layout.frame_bottom)
                    if template == "title-top":
                        self.assertLess(layout.layers[-1].top + layout.layers[-1].height, frame_top)
                    else:
                        self.assertLess(frame_top + frame_height, layout.layers[0].top)

    def test_caption_layout_reserves_actual_height_beyond_explicit_wraps(self):
        with patch("asc_screens.measure_caption", return_value=330) as measure:
            layout = caption_layout(1320, 2868, "title-top", {"title": "Wide glyphs"})

        measure.assert_called_once()
        self.assertEqual(layout.layers[0].height, 330)
        self.assertGreater(layout.frame_top, layout.layers[0].top + 330)

    def test_empty_source_exits_1_and_keeps_the_previous_upload_manifest(self):
        import asc_screens

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "empty").mkdir()
            out = root / "out"
            out.mkdir()
            stale = out / "asc_upload.json"
            stale.write_text("{}", encoding="utf-8")
            argv = ["asc-screens", str(root / "empty"), "--background", "#101010,#202020,#303030", "--output-root", str(out)]
            with patch("sys.argv", argv), patch("asc_screens.shutil.which", return_value="/usr/bin/magick"), \
                    patch("sys.stdout", new_callable=io.StringIO):
                with self.assertRaises(SystemExit) as raised:
                    asc_screens.main()
            self.assertEqual(raised.exception.code, 1)
            self.assertEqual(stale.read_text(encoding="utf-8"), "{}")

    def test_zero_output_message_names_the_requested_and_found_kinds(self):
        from asc_screens import ImageJob, require_outputs

        with self.assertRaises(SystemExit) as raised:
            require_outputs([], [ImageJob(Path("a.png"), "iphone")], ["mac"])
        self.assertIn("kind(s) mac", str(raised.exception))
        self.assertIn("found for: iphone", str(raised.exception))

    def test_changelog_claims_match_caption_wrapping_and_mac_default(self):
        # Two long words that cannot share a line still wrap one per line, so the release note
        # must not promise that a one-word last line never happens.
        self.assertEqual(wrap_caption("Multiplatform compatibility", 26), "Multiplatform\ncompatibility")
        changelog = (Path(__file__).parent / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertNotIn("no longer leaves a one-word last line", changelog)
        self.assertIn("reduces one-word last lines where the words fit", changelog)
        # The default Mac style is framed; only `fill` exports without a frame.
        self.assertNotIn("configured Mac target without a frame", changelog)
        self.assertIn("`--mac-style fill` adds no frame", changelog)

    def test_wrap_caption_balances_lines_instead_of_leaving_a_one_word_last_line(self):
        # Found in the e2e render: "Review, trim and export Tesla clips" wrapped
        # at 34 columns left "clips" alone on the second line of every screenshot.
        wrapped = wrap_caption("Review, trim and export Tesla clips", 34)
        lines = wrapped.split("\n")
        self.assertEqual(len(lines), 2)
        self.assertGreater(len(lines[1].split()), 1)
        self.assertLessEqual(max(map(len, lines)), 34)
        self.assertEqual(" ".join(lines), "Review, trim and export Tesla clips")
        self.assertEqual(wrap_caption("Short copy", 34), "Short copy")

    def test_caption_layout_rejects_text_that_leaves_no_frame_space(self):
        with self.assertRaisesRegex(ValueError, "shorten the title or subtitle"):
            caption_layout(1320, 2868, "title-top", {"title": "Huge copy"}, measure=lambda *args: 2800)

    def test_process_kind_reports_caption_layout_failure(self):
        args = Namespace(output_root="unused", frames_bin="frames", frame_color="Silver", validate=False)
        with patch("asc_screens.frame_inputs", return_value=[(Path("source.png"), Path("frame.png"))]), patch(
            "asc_screens.composite", side_effect=ValueError("shorten the title or subtitle")
        ):
            with self.assertRaisesRegex(SystemExit, "Cannot compose source.png: shorten the title or subtitle"):
                process_kind(args, [], "iphone", ["#000000"] * 3)

    def test_plain_and_empty_copy_preserve_frame_region_without_measurement(self):
        with patch("asc_screens.measure_caption") as measure:
            plain = caption_layout(1320, 2868, "plain", {"title": "Ignored"})
            empty = caption_layout(2064, 2752, "title-bottom", {"title": "", "subtitle": ""})

        measure.assert_not_called()
        self.assertEqual((plain.layers, plain.frame_top, plain.frame_bottom), ((), 0, 2868))
        self.assertEqual((empty.layers, empty.frame_top, empty.frame_bottom), ((), 0, 2752))

    def test_write_upload_manifest_groups_by_locale_and_family(self):
        with TemporaryDirectory() as tmp:
            output_root = Path(tmp)
            outputs = [
                output_root / "en-GB" / "iphone" / "01-login.png",
                output_root / "en-GB" / "iphone" / "02-home.png",
                output_root / "de-DE" / "ipad" / "01-login.png",
            ]
            for output in outputs:
                output.parent.mkdir(parents=True, exist_ok=True)
                output.touch()

            manifest_path = write_upload_manifest(output_root, outputs)
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        self.assertEqual(manifest["locales"]["en-GB"]["iphone"][0]["slot"], 1)
        self.assertEqual(manifest["locales"]["en-GB"]["iphone"][1]["filename"], "02-home.png")
        self.assertEqual(manifest["locales"]["de-DE"]["ipad"][0]["filename"], "01-login.png")

    def test_teslatlas_background_is_imagemagick_command(self):
        command = background_command(1284, 2778, resolve_background_palette(theme="teslatlas"))
        self.assertEqual(command[:3], ["-size", "1284x2778", "xc:#060914"])
        self.assertIn("-sparse-color", command)

    def test_single_color_background_becomes_three_colors(self):
        palette = resolve_background_palette("#FF8800")
        self.assertEqual(len(palette), 3)
        self.assertTrue(all(color.startswith("#") and len(color) == 7 for color in palette))

    def test_two_color_background_becomes_three_colors(self):
        palette = resolve_background_palette("#FF8800,#0088FF")
        self.assertEqual(len(palette), 3)
        self.assertEqual(palette[0], "#FF8800")
        self.assertEqual(palette[2], "#0088FF")

    def test_expand_background_palette_handles_two_colors(self):
        self.assertEqual(expand_background_palette(["#111111", "#999999"]), ["#111111", "#555555", "#999999"])

    def test_background_derivation_changes_hue(self):
        palette = derive_background_palette("#FF8800")
        self.assertEqual(len(palette), 3)
        self.assertNotEqual(palette[0], palette[1])

    def test_list_pngs_accepts_uppercase_extension(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            upper = root / "A.PNG"
            lower = root / "b.png"
            other = root / "notes.txt"
            upper.touch()
            lower.touch()
            other.touch()

            self.assertEqual(list_pngs(root), [upper, lower])

    def test_list_pngs_accepts_common_screenshot_extensions(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            jpg = root / "shot.JPG"
            jpeg = root / "shot.jpeg"
            heic = root / "shot.HEIC"
            text = root / "notes.txt"
            jpg.touch()
            jpeg.touch()
            heic.touch()
            text.touch()

            self.assertEqual(list_pngs(root), [heic, jpg, jpeg])

    def test_collect_jobs_finds_device_folders_in_subdirs(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            iphone = root / "set-a" / "iphone"
            ipad = root / "set-b" / "nested" / "ipad"
            mac = root / "set-c" / "mac"
            iphone.mkdir(parents=True)
            ipad.mkdir(parents=True)
            mac.mkdir(parents=True)
            phone_shot = iphone / "phone.PNG"
            pad_shot = ipad / "pad.png"
            mac_shot = mac / "mac.png"
            phone_shot.touch()
            pad_shot.touch()
            mac_shot.touch()

            jobs = collect_jobs(root)

            self.assertEqual([(job.source, job.device) for job in jobs], [(phone_shot, "iphone"), (pad_shot, "ipad"), (mac_shot, "mac")])

    def test_collect_jobs_ignores_generated_output_folders(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_dir = root / "raw" / "iphone"
            output_dir = root / "asc_out" / "iphone"
            framed_dir = root / "asc_out" / "_framed" / "iphone"
            source_dir.mkdir(parents=True)
            output_dir.mkdir(parents=True)
            framed_dir.mkdir(parents=True)
            source = source_dir / "source.png"
            generated = output_dir / "generated.png"
            framed = framed_dir / "source_framed.png"
            source.touch()
            generated.touch()
            framed.touch()

            jobs = collect_jobs(root)

            self.assertEqual([(job.source, job.device) for job in jobs], [(source, "iphone")])

    def test_frame_inputs_skips_files_that_fail_to_frame(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            good = root / "good.png"
            bad = root / "bad.png"
            out = root / "framed"
            good.touch()
            bad.touch()

            def fake_run(cmd):
                source = Path(cmd[-1])
                if source == bad:
                    raise CalledProcessError(1, cmd, stderr="bad image")
                (out / f"{source.stem}_framed.png").touch()

            jobs = [ImageJob(good, "iphone"), ImageJob(bad, "iphone")]
            with patch("asc_screens.run", side_effect=fake_run):
                framed = frame_inputs("iphone", jobs, out, Path("frames"), "Silver")

            self.assertEqual(framed, [(good, out / "good_framed.png")])

    def test_process_kind_skips_composite_failures(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            good = root / "good.png"
            bad = root / "bad.png"
            good_frame = root / "good_framed.png"
            bad_frame = root / "bad_framed.png"
            output = root / "out" / "iphone" / "good.png"
            args = Namespace(output_root=root / "out", frames_bin="frames", frame_color="Silver", validate=False)
            jobs = [ImageJob(good, "iphone"), ImageJob(bad, "iphone")]

            def fake_composite(kind, source, framed, output_dir, background_colors):
                if source == bad:
                    raise CalledProcessError(1, ["magick"], stderr="bad composite")
                return output

            with patch("asc_screens.frame_inputs", return_value=[(good, good_frame), (bad, bad_frame)]):
                with patch("asc_screens.composite", side_effect=fake_composite):
                    outputs = process_kind(args, jobs, "iphone", ["#000000", "#111111", "#222222"])

            self.assertEqual(outputs, [output])

    def test_frames_are_needed_for_iphone_ipad_and_framed_mac_jobs(self):
        mac_only = [ImageJob(Path("a.png"), "mac")]
        mixed = [*mac_only, ImageJob(Path("b.png"), "iphone")]
        self.assertFalse(needs_frames(mac_only, ["iphone", "ipad", "mac"], "desktop"))
        self.assertFalse(needs_frames(mixed, ["mac"], "fill"))
        self.assertTrue(needs_frames(mixed, ["iphone", "mac"], "desktop"))
        self.assertTrue(needs_frames(mac_only, ["mac"], "framed"))

    def test_duplicate_output_names_are_reported_per_device(self):
        jobs = [
            ImageJob(Path("set-a/iphone/01.png"), "iphone"),
            ImageJob(Path("set-b/iphone/01.jpg"), "iphone"),
            ImageJob(Path("set-a/ipad/01.png"), "ipad"),
        ]
        self.assertEqual(duplicate_output_names(jobs), [(Path("set-a/iphone/01.png"), Path("set-b/iphone/01.jpg"))])

    def test_mac_only_build_with_background_needs_no_frames_or_prompt(self):
        import asc_screens

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "mac").mkdir()
            (root / "mac" / "01.png").touch()
            (root / "asc_out" / "mac").mkdir(parents=True)
            final = root / "asc_out" / "mac" / "01.png"
            final.write_bytes(b"previous final")

            def render(args, jobs, kind, *_args, **_kwargs):
                staged = Path(args.output_root) / kind / "01.png"
                staged.parent.mkdir(parents=True)
                staged.write_bytes(b"new final")
                return [staged]

            argv = ["asc-screens", str(root), "--kind", "mac", "--background", "#101010,#202020,#303030", "--mac-style", "fill",
                    "--output-root", str(root / "asc_out")]
            with patch("sys.argv", argv), \
                    patch("asc_screens.shutil.which", return_value="/usr/bin/magick"), \
                    patch("asc_screens.require_frames_bin", side_effect=AssertionError("frames checked")), \
                    patch("asc_screens.prompt_for_background", side_effect=AssertionError("prompted")), \
                    patch("asc_screens.process_kind", side_effect=render) as process_kind_mock:
                asc_screens.main()
            self.assertEqual(final.read_bytes(), b"new final")

        self.assertEqual(process_kind_mock.call_args.args[2], "mac")
        self.assertEqual(process_kind_mock.call_args.args[3][0], "#101010")

    def test_direct_build_refuses_final_over_original_before_rendering(self):
        import asc_screens

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "iphone").mkdir()
            original = root / "iphone" / "01.png"
            original.write_bytes(b"original capture")
            manifest = root / "asc_upload.json"
            manifest.write_bytes(b"previous manifest")
            argv = ["asc-screens", str(root), "--kind", "iphone", "--background", "#101010",
                    "--output-root", str(root)]
            with patch("sys.argv", argv), \
                    patch("asc_screens.shutil.which", return_value="/usr/bin/magick"), \
                    patch("asc_screens.require_frames_bin", return_value=Path("frames")), \
                    patch("asc_screens.frame_inputs", side_effect=AssertionError("renderer called")):
                with self.assertRaises(SystemExit) as raised:
                    asc_screens.main()
            self.assertIn("original", str(raised.exception).lower())
            self.assertEqual(original.read_bytes(), b"original capture")
            self.assertEqual(manifest.read_bytes(), b"previous manifest")
            self.assertFalse((root / "_framed").exists())

    def test_direct_localized_mac_final_refuses_symlink_and_hardlink_aliases(self):
        import asc_screens

        for alias in ("symlink", "hardlink"):
            with self.subTest(alias=alias), TemporaryDirectory() as tmp:
                root = Path(tmp)
                source = root / "capture.png"
                source.write_bytes(b"original capture")
                output = root / "out" / "en-GB" / "mac" / "capture.png"
                output.parent.mkdir(parents=True)
                if alias == "symlink":
                    output.symlink_to(source)
                else:
                    os.link(source, output)
                argv = ["asc-screens", str(root), "--kind", "mac", "--mac-style", "fill",
                        "--background", "#101010", "--output-root", str(root / "out")]
                with patch("sys.argv", argv), \
                        patch("asc_screens.shutil.which", return_value="/usr/bin/magick"), \
                        patch("asc_screens.collect_jobs", return_value=[ImageJob(source, "mac")]), \
                        patch("asc_screens.resolve_localized_builds", return_value=[("en-GB", {})]), \
                        patch("asc_screens.process_kind", side_effect=AssertionError("renderer called")):
                    with self.assertRaisesRegex(SystemExit, "original capture"):
                        asc_screens.main()
                self.assertEqual(source.read_bytes(), b"original capture")
                self.assertEqual(output.read_bytes(), b"original capture")

    def test_direct_build_refuses_locale_outside_output_root_before_rendering(self):
        import asc_screens

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "capture.png"
            source.write_bytes(b"original capture")
            copy_file = root / "copy.json"
            copy_bytes = b'{"../escaped": {"title": "Hello"}}'
            copy_file.write_bytes(copy_bytes)
            out = root / "out"
            argv = ["asc-screens", str(root), "--kind", "mac", "--mac-style", "fill",
                    "--background", "#101010", "--output-root", str(out), "--copy-file", str(copy_file)]
            with patch("sys.argv", argv), \
                    patch("asc_screens.shutil.which", return_value="magick"), \
                    patch("asc_screens.collect_jobs", return_value=[ImageJob(source, "mac")]), \
                    patch("asc_screens.process_kind", side_effect=AssertionError("renderer called")):
                with self.assertRaises(SystemExit):
                    asc_screens.main()
            self.assertEqual(source.read_bytes(), b"original capture")
            self.assertEqual(copy_file.read_bytes(), copy_bytes)
            self.assertFalse(out.exists())
            self.assertFalse((root / "escaped").exists())

    def test_direct_build_refuses_framed_intermediate_over_an_original(self):
        import asc_screens

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "01.png"
            source.write_bytes(b"first capture")
            out = root / "out"
            original = out / "_framed" / "iphone" / "01_framed.png"
            original.parent.mkdir(parents=True)
            original.write_bytes(b"second capture")
            prior = out / "asc_upload.json"
            prior.write_bytes(b"previous manifest")
            jobs = [ImageJob(source, "iphone"), ImageJob(original, "ipad")]
            argv = ["asc-screens", str(root), "--kind", "iphone", "--background", "#101010",
                    "--output-root", str(out)]
            with patch("sys.argv", argv), \
                    patch("asc_screens.shutil.which", return_value="magick"), \
                    patch("asc_screens.collect_jobs", return_value=jobs), \
                    patch("asc_screens.require_frames_bin", return_value=Path("frames")), \
                    patch("asc_screens.frame_inputs", side_effect=AssertionError("renderer called")):
                with self.assertRaises(SystemExit):
                    asc_screens.main()
            self.assertEqual(source.read_bytes(), b"first capture")
            self.assertEqual(original.read_bytes(), b"second capture")
            self.assertEqual(prior.read_bytes(), b"previous manifest")
            self.assertFalse((out / "iphone").exists())

    def test_direct_build_refuses_review_alias_of_copy_input_before_rendering(self):
        import asc_screens

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "capture.png"
            source.write_bytes(b"original capture")
            copy_file = root / "copy.json"
            copy_bytes = b'{"en-GB": {"title": "Hello"}}'
            copy_file.write_bytes(copy_bytes)
            out = root / "out"
            out.mkdir()
            (out / "asc_review.html").symlink_to(copy_file)
            prior = out / "asc_upload.json"
            prior.write_bytes(b"previous manifest")
            argv = ["asc-screens", str(root), "--kind", "mac", "--mac-style", "fill",
                    "--background", "#101010", "--output-root", str(out), "--copy-file", str(copy_file)]
            with patch("sys.argv", argv), \
                    patch("asc_screens.shutil.which", return_value="magick"), \
                    patch("asc_screens.collect_jobs", return_value=[ImageJob(source, "mac")]), \
                    patch("asc_screens.process_kind", side_effect=AssertionError("renderer called")):
                with self.assertRaises(SystemExit):
                    asc_screens.main()
            self.assertEqual(source.read_bytes(), b"original capture")
            self.assertEqual(copy_file.read_bytes(), copy_bytes)
            self.assertEqual(prior.read_bytes(), b"previous manifest")
            self.assertFalse((out / "en-GB").exists())

    def test_preflight_rejects_reserved_and_colliding_locales(self):
        from argparse import Namespace
        from asc_screens import preflight_screenshot_destinations

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "capture.png"
            source.write_bytes(b"original")
            out = root / "out"
            args = Namespace(output_root=out, mac_style="fill")
            for locales in (("asc_review.json",), ("en-GB", "EN-gb"), ("../escape",)):
                with self.subTest(locales=locales), self.assertRaises(SystemExit):
                    preflight_screenshot_destinations(args, [ImageJob(source, "mac")],
                        [(out / locale, {}) for locale in locales], [("mac", (1280, 800))])
            self.assertEqual(source.read_bytes(), b"original")
            self.assertFalse(out.exists())

    def test_preflight_validates_raw_locale_before_joining(self):
        import asc_screens

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "capture.png"
            source.write_bytes(b"original")
            out = root / "out"
            argv = ["asc-screens", str(root), "--kind", "mac", "--mac-style", "fill",
                    "--background", "#101010", "--output-root", str(out)]
            for locale in (str(out / "inside"), "en/.", "en\\GB", "C:foo", "x\0y"):
                with self.subTest(locale=locale), patch("sys.argv", argv), \
                        patch("asc_screens.shutil.which", return_value="magick"), \
                        patch("asc_screens.collect_jobs", return_value=[ImageJob(source, "mac")]), \
                        patch("asc_screens.resolve_localized_builds", return_value=[(locale, {})]), \
                        patch("asc_screens.process_kind", side_effect=AssertionError("renderer called")):
                    with self.assertRaisesRegex(SystemExit, "Unsafe locale"):
                        asc_screens.main()
                self.assertFalse(out.exists())
                self.assertEqual(source.read_bytes(), b"original")
            self.assertEqual(asc_screens.scope_screenshot_builds(out, [("en-GB (test)%02d", {})]),
                             [(out / "en-GB (test)%02d", {})])

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires FIFO support")
    def test_preflight_rejects_special_file_before_render(self):
        from argparse import Namespace
        from asc_screens import preflight_screenshot_destinations

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "capture.png"
            source.write_bytes(b"original")
            out = root / "out"
            (out / "mac").mkdir(parents=True)
            os.mkfifo(out / "mac" / "capture.png")
            with self.assertRaisesRegex(SystemExit, "Cannot safely use output path"):
                preflight_screenshot_destinations(Namespace(output_root=out, mac_style="fill"),
                    [ImageJob(source, "mac")], [(out, None)], [("mac", (1280, 800))])
            self.assertEqual(source.read_bytes(), b"original")
            self.assertFalse((out / "_framed").exists())

    def test_wallpaper_uses_literal_output_and_root_symlink_is_allowed(self):
        from argparse import Namespace
        from asc_screens import mac_wallpaper_command, preflight_screenshot_destinations

        output = Path("staging-%02d/wallpaper.png")
        command = mac_wallpaper_command(Namespace(wallpaper=None), 100, 100, None, output)
        self.assertEqual(command[-3:], ["-define", "filename:literal=true", f"PNG24:{output}"])
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "capture.png"
            source.write_bytes(b"original")
            (root / "actual").mkdir()
            out = root / "linked"
            out.symlink_to(root / "actual", target_is_directory=True)
            preflight_screenshot_destinations(Namespace(output_root=out, mac_style="fill"),
                [ImageJob(source, "mac")], [(out, None)], [("mac", (1280, 800))])
            self.assertEqual(source.read_bytes(), b"original")

    def test_preflight_protects_mac_support_namespace_and_allows_punctuation(self):
        from argparse import Namespace
        from asc_screens import preflight_screenshot_destinations

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "capture.png"
            source.write_bytes(b"original")
            copy = root / "copy.json"
            copy.write_bytes(b"copy")
            out = root / "out"
            work = out / "en-GB (test)" / "_framed" / "mac"
            work.mkdir(parents=True)
            (work / "desktop-2880x1800.json").symlink_to(copy)
            args = Namespace(output_root=out, mac_style="desktop", copy_file=copy)
            scoped = [(out / "en-GB (test)", {})]
            with self.assertRaises(SystemExit):
                preflight_screenshot_destinations(args, [ImageJob(source, "mac")], scoped,
                                                   [("mac", (2880, 1800))])
            self.assertEqual(source.read_bytes(), b"original")
            self.assertEqual(copy.read_bytes(), b"copy")
            (work / "desktop-2880x1800.json").unlink()
            preflight_screenshot_destinations(args, [ImageJob(source, "mac")], scoped,
                                               [("mac", (2880, 1800))])

    def test_preflight_rejects_unicode_normalised_collisions(self):
        from argparse import Namespace
        from asc_screens import preflight_screenshot_destinations, require_unique_output_names

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "capture.png"
            source.write_bytes(b"original")
            out = root / "out"
            args = Namespace(output_root=out, mac_style="fill")
            with self.assertRaisesRegex(SystemExit, "Colliding locale"):
                preflight_screenshot_destinations(args, [ImageJob(source, "mac")],
                    [(out / "é", {}), (out / "e\u0301", {})], [("mac", (1280, 800))])
            with self.assertRaises(SystemExit):
                require_unique_output_names([ImageJob(root / "é.png", "mac"),
                                             ImageJob(root / "e\u0301.jpg", "mac")])
            self.assertFalse(out.exists())
            self.assertEqual(source.read_bytes(), b"original")

    def test_preflight_protects_path_resolved_frames_executable(self):
        from argparse import Namespace
        from asc_screens import preflight_screenshot_destinations

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "capture.png"
            source.write_bytes(b"original")
            bin_dir = root / "bin"
            bin_dir.mkdir()
            frames = bin_dir / "frames"
            frames.write_bytes(b"executable")
            frames.chmod(0o755)
            out = root / "out"
            out.mkdir()
            os.link(frames, out / "asc_review.json")
            args = Namespace(output_root=out, frames_bin="frames", mac_style="fill")
            with patch.dict(os.environ, {"PATH": str(bin_dir)}), self.assertRaises(SystemExit):
                preflight_screenshot_destinations(args, [ImageJob(source, "iphone")],
                                                   [(out, None)], [("iphone", (1320, 2868))])
            self.assertEqual(frames.read_bytes(), b"executable")
            self.assertEqual(source.read_bytes(), b"original")
            self.assertFalse((out / "_framed").exists())

    def test_mac_preflight_ignores_unrelated_stale_symlink_and_unused_frames_token(self):
        from argparse import Namespace
        from asc_screens import preflight_screenshot_destinations

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "capture.png"
            source.write_bytes(b"original")
            out = root / "frames"
            work = out / "_framed" / "mac"
            work.mkdir(parents=True)
            (work / "stale.png").symlink_to(source)
            with patch("asc_screens.find_frames_bin", side_effect=AssertionError("Frames not needed")):
                preflight_screenshot_destinations(
                    Namespace(output_root=out, frames_bin=str(out), mac_style="fill"),
                    [ImageJob(source, "mac")], [(out, None)], [("mac", (2880, 1800))])
            with patch("asc_screens.find_frames_bin", side_effect=AssertionError("Frames not needed")):
                preflight_screenshot_destinations(
                    Namespace(output_root=out, frames_bin=str(out), mac_style="desktop"),
                    [ImageJob(source, "mac")], [(out, None)], [("mac", (2880, 1800))])
            self.assertEqual(source.read_bytes(), b"original")

    def test_mac_preflight_rejects_wrong_types_for_known_destinations(self):
        from argparse import Namespace
        from asc_mac_desktop import MACBOOK_SCREEN, renderer_script_path, renderer_spec_path
        from asc_screens import mac_raw_path, mac_wallpaper_path, preflight_screenshot_destinations

        for style in ("desktop", "framed"):
            for blocked in ("wallpaper", "raw", "script", "spec", "screens"):
                if blocked == "screens" and style != "framed":
                    continue
                with self.subTest(style=style, blocked=blocked), TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    source = root / "capture.png"
                    source.write_bytes(b"original")
                    out = root / "out"
                    work = out / "en-GB" / "_framed" / "mac"
                    work.mkdir(parents=True)
                    size = MACBOOK_SCREEN if style == "framed" else (2880, 1800)
                    paths = {"wallpaper": mac_wallpaper_path(work, size),
                             "raw": mac_raw_path(work, source),
                             "script": renderer_script_path(work),
                             "spec": renderer_spec_path(work, *size),
                             "screens": work / "screens"}
                    target = paths[blocked]
                    if blocked == "screens":
                        target.write_bytes(b"existing file")
                    else:
                        target.mkdir()
                    prior = out / "asc_upload.json"
                    prior.write_bytes(b"previous manifest")
                    with self.assertRaises(SystemExit):
                        preflight_screenshot_destinations(
                            Namespace(output_root=out, mac_style=style), [ImageJob(source, "mac")],
                            [(out / "en-GB", {})], [("mac", (2880, 1800))])
                    self.assertEqual(source.read_bytes(), b"original")
                    self.assertEqual(prior.read_bytes(), b"previous manifest")
                    self.assertFalse((out / "_framed").exists())

    def test_zero_output_build_fails_and_keeps_the_previous_upload_manifest(self):
        import asc_screens

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "iphone").mkdir()
            (root / "iphone" / "01.png").touch()
            out = root / "out"
            (out / "ipad").mkdir(parents=True)
            stale = out / "asc_upload.json"
            stale.write_text('{"locales": {"default": {"ipad": [{"filename": "01.png"}]}}}', encoding="utf-8")
            argv = ["asc-screens", str(root), "--kind", "iphone", "--background", "#101010,#202020,#303030",
                    "--output-root", str(out)]
            with patch("sys.argv", argv), \
                    patch("asc_screens.shutil.which", return_value="/usr/bin/magick"), \
                    patch("asc_screens.require_frames_bin", return_value=Path("frames")), \
                    patch("asc_screens.frame_inputs", return_value=[]), \
                    patch("sys.stderr", new_callable=io.StringIO) as stderr:
                with self.assertRaises(SystemExit) as raised:
                    asc_screens.main()

            self.assertNotIn(raised.exception.code, (0, None))
            self.assertIn("No screenshots were produced", str(raised.exception.code) + stderr.getvalue())
            self.assertIn('"ipad"', stale.read_text(encoding="utf-8"))

    def test_upload_manifest_records_the_run_id_only_when_one_is_given(self):
        from asc_screens import write_upload_manifest

        with TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "iphone").mkdir()
            shot = out / "iphone" / "01.png"
            shot.touch()
            with patch.dict("os.environ", {RUN_ID_ENV: "run-a"}):
                write_upload_manifest(out, [shot])
            self.assertEqual(json.loads((out / "asc_upload.json").read_text(encoding="utf-8"))["run_id"], "run-a")
            with patch.dict("os.environ", {}, clear=False) as env:
                env.pop(RUN_ID_ENV, None)
                write_upload_manifest(out, [shot])
            self.assertNotIn("run_id", json.loads((out / "asc_upload.json").read_text(encoding="utf-8")))

    def test_creative_upload_manifest_records_the_run_id(self):
        from asc_creative import _write_creative_reviews

        with TemporaryDirectory() as tmp:
            out = Path(tmp)
            with patch.dict("os.environ", {RUN_ID_ENV: "run-a"}):
                _write_creative_reviews(out, [])
            self.assertEqual(json.loads((out / "asc_upload.json").read_text(encoding="utf-8"))["run_id"], "run-a")

    @patch("asc_screens.run")
    def test_process_mac_scales_exact_without_framing_or_text(self, run_mock):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "desktop.png"
            source.touch()
            args = Namespace(output_root=root / "out", validate=False, mac_style="fill")

            outputs = process_mac(args, [ImageJob(source, "mac")], target_size=(2880, 1800))

        self.assertEqual(len(outputs), 1)
        command = run_mock.call_args.args[0]
        self.assertIn("-resize", command)
        self.assertIn("2880x1800!", command)
        self.assertNotIn("-composite", command)
        self.assertNotIn("caption:", " ".join(command))

    def test_app_preview_command_uses_app_store_safe_video_settings(self):
        command = build_app_preview_command(Path("in.mp4"), Path("out.mp4"), size=(886, 1920), fps=30, max_duration=30)

        self.assertIn("scale=886:1920:flags=lanczos,fps=30,setsar=1", command)
        self.assertIn("-level", command)
        self.assertIn("4.0", command)
        self.assertIn("-t", command)
        self.assertIn("30", command)
        self.assertIn("anullsrc=channel_layout=stereo:sample_rate=44100", command)
        self.assertIn("-c:a", command)
        self.assertIn("aac", command)
        self.assertIn("256k", command)

    def test_app_preview_output_path_names_constraints(self):
        output = app_preview_output_path(Path("asc_out"), Path("Screen Recording.mp4"), (886, 1920), 30)

        self.assertEqual(output, Path("asc_out/video/Screen Recording_886x1920_30fps_30s_level40_silent-aac.mp4"))

    @patch("asc_screens.run")
    def test_process_app_preview_runs_ffmpeg_command(self, run_mock):
        output = process_app_preview(Path("source.mp4"), Path("asc_out"), size=(886, 1920), fps=30, max_duration=30)

        self.assertEqual(output, Path("asc_out/video/source_886x1920_30fps_30s_level40_silent-aac.mp4"))
        self.assertEqual(run_mock.call_args.args[0][0], "ffmpeg")


if __name__ == "__main__":
    unittest.main()
