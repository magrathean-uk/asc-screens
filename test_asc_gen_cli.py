import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace


def load_cli():
    path = Path(__file__).with_name("asc-gen.py")
    spec = importlib.util.spec_from_file_location("asc_gen_cli", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class AscGenCliTests(unittest.TestCase):
    def test_detected_kinds_preserves_iphone_ipad_order(self):
        cli = load_cli()
        jobs = [SimpleNamespace(device="mac"), SimpleNamespace(device="ipad"), SimpleNamespace(device="iphone")]

        self.assertEqual(cli.detected_kinds(jobs), ["iphone", "ipad", "mac"])

    def test_choose_kinds_uses_detected_when_blank(self):
        cli = load_cli()
        jobs = [SimpleNamespace(device="iphone"), SimpleNamespace(device="ipad"), SimpleNamespace(device="mac")]

        self.assertEqual(cli.choose_kinds("", jobs), ["iphone", "ipad", "mac"])

    def test_choose_kinds_accepts_both(self):
        cli = load_cli()

        self.assertEqual(cli.choose_kinds("both", []), ["iphone", "ipad", "mac"])

    def test_choose_kinds_accepts_short_aliases(self):
        cli = load_cli()

        self.assertEqual(cli.choose_kinds("i", []), ["iphone"])
        self.assertEqual(cli.choose_kinds("p", []), ["ipad"])
        self.assertEqual(cli.choose_kinds("m", []), ["mac"])
        self.assertEqual(cli.choose_kinds("b", []), ["iphone", "ipad", "mac"])

    def test_choose_kinds_accepts_latest_aliases(self):
        cli = load_cli()

        self.assertEqual(cli.choose_kinds("latest", []), ["iphone-latest", "ipad-latest", "mac-latest"])
        self.assertEqual(cli.choose_kinds("l", []), ["iphone-latest", "ipad-latest", "mac-latest"])

    def test_choose_validation_mode_accepts_check_only(self):
        cli = load_cli()

        self.assertEqual(cli.choose_validation_mode("check"), "check")
        self.assertEqual(cli.choose_validation_mode("c"), "check")
        self.assertEqual(cli.choose_validation_mode(""), "build")

    def test_choose_template_accepts_known_templates(self):
        cli = load_cli()

        self.assertEqual(cli.choose_template(""), "plain")
        self.assertEqual(cli.choose_template("top"), "title-top")
        self.assertEqual(cli.choose_template("bottom"), "title-bottom")

    def test_guided_build_with_no_output_fails_and_keeps_the_previous_manifest(self):
        import io
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        import asc_gen
        from asc_screens import ImageJob

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "asc_out"
            out.mkdir()
            stale = out / "asc_upload.json"
            stale.write_text("{}", encoding="utf-8")
            answers = iter([str(root), str(out)])
            with patch.object(asc_gen, "ask", lambda *args, **kwargs: next(answers)), \
                    patch.object(asc_gen, "prompt_mode", return_value="build"), \
                    patch.object(asc_gen, "prompt_asset", return_value="screenshots"), \
                    patch.object(asc_gen, "collect_jobs", return_value=[ImageJob(root / "a.png", "iphone")]), \
                    patch.object(asc_gen, "prompt_kinds", return_value=["iphone"]), \
                    patch.object(asc_gen, "prompt_background", return_value=["#101010", "#202020", "#303030"]), \
                    patch.object(asc_gen, "prompt_copy_file", return_value=None), \
                    patch.object(asc_gen, "prompt_template", return_value="plain"), \
                    patch.object(asc_gen, "needs_frames", return_value=False), \
                    patch.object(asc_gen, "preflight_mac_desktop"), \
                    patch.object(asc_gen, "process_kind", return_value=[]), \
                    patch("sys.stdout", new_callable=io.StringIO):
                with self.assertRaisesRegex(SystemExit, "No screenshots were produced"):
                    asc_gen.main()
            self.assertEqual(stale.read_text(encoding="utf-8"), "{}")

    def test_guided_preflights_all_locales_against_all_originals(self):
        import io
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        import asc_gen

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "captures"
            (source / "iphone").mkdir(parents=True)
            (source / "ipad").mkdir()
            iphone = source / "iphone" / "a.png"
            ipad = source / "ipad" / "b.png"
            iphone.write_bytes(b"iphone original")
            ipad.write_bytes(b"ipad original")
            out = root / "out"
            alias = out / "fr" / "iphone" / "a.png"
            alias.parent.mkdir(parents=True)
            alias.hardlink_to(ipad)
            manifest = out / "asc_upload.json"
            manifest.write_bytes(b"previous manifest")
            prior_final = out / "en" / "iphone" / "old.png"
            prior_final.parent.mkdir(parents=True)
            prior_final.write_bytes(b"previous final")
            copy_file = root / "copy.json"
            copy_file.write_text('{"en": {}, "fr": {}}', encoding="utf-8")
            answers = iter([str(source), str(out)])
            with patch.object(asc_gen, "ask", side_effect=lambda *a, **k: next(answers)), \
                    patch.object(asc_gen, "prompt_mode", return_value="build"), \
                    patch.object(asc_gen, "prompt_asset", return_value="screenshots"), \
                    patch.object(asc_gen, "prompt_kinds", return_value=["iphone"]), \
                    patch.object(asc_gen, "prompt_background", return_value=["#101010"]), \
                    patch.object(asc_gen, "prompt_copy_file", return_value=str(copy_file)), \
                    patch.object(asc_gen, "prompt_locale", return_value=None), \
                    patch.object(asc_gen, "prompt_template", return_value="plain"), \
                    patch.object(asc_gen, "needs_frames", return_value=False), \
                    patch.object(asc_gen, "preflight_mac_desktop"), \
                    patch.object(asc_gen, "process_kind", side_effect=AssertionError("render reached")) as render, \
                    patch.object(asc_gen, "write_review_manifest") as review, \
                    patch("sys.stdout", new_callable=io.StringIO):
                with self.assertRaisesRegex(SystemExit, "aliases original capture"):
                    asc_gen.main()
                render.assert_not_called()
                review.assert_not_called()
            self.assertEqual(prior_final.read_bytes(), b"previous final")
            self.assertEqual(iphone.read_bytes(), b"iphone original")
            self.assertEqual(ipad.read_bytes(), b"ipad original")
            self.assertEqual(alias.read_bytes(), b"ipad original")
            self.assertEqual(manifest.read_bytes(), b"previous manifest")

    def test_guided_disjoint_nested_output_builds(self):
        import io
        import json
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        import asc_gen

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "iphone").mkdir()
            original = root / "iphone" / "a.png"
            original.write_bytes(b"original")
            out = root / "asc_out"
            copy_file = root / "copy.json"
            copy_file.write_text(json.dumps({
                "en": {"title": "Default", "scenes": {"iphone/a.png": {"title": "English scene"}}},
                "fr": {"title": "Scène française"},
            }), encoding="utf-8")
            answers = iter([str(root), str(out)])
            rendered_titles = []

            def render(args, jobs, kind, *_args, copy, **_kwargs):
                scene = copy.get("_scene_copies", {}).get(original, copy)
                rendered_titles.append(scene["title"])
                final = Path(args.output_root) / kind / "a.png"
                final.parent.mkdir(parents=True)
                final.write_bytes(b"synthetic final")
                return [final]

            with patch.object(asc_gen, "ask", side_effect=lambda *a, **k: next(answers)), \
                    patch.object(asc_gen, "prompt_mode", return_value="build"), \
                    patch.object(asc_gen, "prompt_asset", return_value="screenshots"), \
                    patch.object(asc_gen, "prompt_kinds", return_value=["iphone"]), \
                    patch.object(asc_gen, "prompt_background", return_value=["#101010"]), \
                    patch.object(asc_gen, "prompt_copy_file", return_value=str(copy_file)), \
                    patch.object(asc_gen, "prompt_locale", return_value=None), \
                    patch.object(asc_gen, "prompt_template", return_value="plain"), \
                    patch.object(asc_gen, "needs_frames", return_value=False), \
                    patch.object(asc_gen, "preflight_mac_desktop"), \
                    patch.object(asc_gen, "process_kind", side_effect=render), \
                    patch("sys.stdout", new_callable=io.StringIO):
                asc_gen.main()
            self.assertEqual(rendered_titles, ["English scene", "Scène française"])
            self.assertEqual(original.read_bytes(), b"original")
            for locale in ("en", "fr"):
                self.assertEqual((out / locale / "iphone" / "a.png").read_bytes(), b"synthetic final")
            manifest = json.loads((out / "asc_upload.json").read_text(encoding="utf-8"))
            self.assertEqual(set(manifest["locales"]), {"en", "fr"})
            self.assertTrue((out / "asc_review.json").is_file())
            self.assertTrue((out / "asc_review.html").is_file())

    def test_count_by_kind(self):
        cli = load_cli()
        jobs = [SimpleNamespace(device="iphone"), SimpleNamespace(device="ipad"), SimpleNamespace(device="iphone"), SimpleNamespace(device="mac")]

        self.assertEqual(cli.count_by_kind(jobs), {"iphone": 2, "ipad": 1, "mac": 1})


if __name__ == "__main__":
    unittest.main()
