# asc-screens

<!-- clean-development-policy:v6 -->

asc-screens is a local command-line workflow that generates, validates, frames and uploads App Store Connect screenshots. Screenshot generation, validation, framing and preview creation run locally. Uploads use the external `asc` CLI through `asc-screens-ci`, with `--replace` and separately configured account authentication.

## Code map

- `asc_screens.py` discovers images, builds screenshots and previews, validates output, and writes review and upload manifests.
- `asc_mac_desktop.py` lays out Mac desktop screenshots (menu bar, Dock, centred window) and embeds the Swift/AppKit renderer that draws them.
- `asc_gen.py` is the interactive wrapper. `asc-gen.py` and `asc_frame_maker.py` are entry-point shims.
- `asc_screens_ci.py` fingerprints declared design inputs and delegates authenticated upload to `asc`.
- `pyproject.toml` defines the package metadata and the `asc-screens`, `asc-gen`, `asc-screens-ci`, and `asc-screens-campaign` commands.

## Device and output behaviour

The direct and guided flows support iPhone, iPad and Mac. Caption templates apply to framed iPhone and iPad output. Mac screenshots place the window capture on a Mac desktop with the menu bar and Dock, shown on an Apple Frames MacBook Pro M5 16 in Silver (`--mac-style framed`, the default; needs Swift and Apple Frames), the desktop alone (`desktop`) or the capture scaled to fill (`fill`). The CI default device map covers iPhone, iPad and Mac (`DESKTOP`, with `platform` `MAC_OS`).

Generated artefacts include output screenshots, frame intermediates, review manifests, preview files and `.asc-screens-cache/`. Source discovery excludes paths containing `asc_out` or `_framed`. Explicit export checks can select a final output directory and exclude framing intermediates.

## Dependencies and command references

ImageMagick supplies validation and rendering, Apple Frames supplies device framing, and FFmpeg supports `--preview`. The upload handoff also depends on `asc` and account access.

```bash
python3 -m py_compile asc_screens.py asc_frame_maker.py asc_gen.py asc_screens_ci.py asc_mac_desktop.py
python3 -m unittest discover -v
ASC_GOLDEN=1 python3 -m unittest test_asc_golden -v  # opt-in golden-image render check, local only
asc-screens --check ./existing-screenshots
python3 asc_screens.py --check ./existing-screenshots
```

`.github/CONTRIBUTING.md` describes commands and manual acceptance checks. Rendering and uploading have additional input, external-tool and account dependencies beyond the local Python checks. `README.md` describes the user workflow; `docs/asc-upload-ci.md` describes the upload handoff.

Public repo: no GitHub Releases; versions are annotated `vX.Y.Z` tags (plus `build-*` tags). Passover and decisions live in `~/dev/records/asc-screens/`, not in this repo.
