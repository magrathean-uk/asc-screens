<h1 align="center">asc-screens</h1>

<p align="center">A local command-line tool that turns device captures into framed, validated store screenshot sets.</p>

<p align="center">
  <a href="https://github.com/magrathean-uk/asc-screens/tree/main/docs">Documentation</a> ·
  <a href="https://github.com/magrathean-uk/asc-screens/blob/main/CHANGELOG.md">Changelog</a>
</p>

- A **Python** tool for iPhone, iPad and Mac captures. It installs from a source checkout and runs locally or in CI; there is no published package.
- Installing it registers `asc-screens`, `asc-gen`, `asc-screens-ci` and `asc-screens-campaign`.
- Needs Python 3.11 or later and ImageMagick. Device framing uses the Apple Frames CLI, previews use `ffmpeg` and Mac desktop rendering uses Swift.

## Documentation

- [Usage](docs/usage.md): requirements, every command and option, Mac screenshots, configuration, creatives, campaigns and the CI handoff
- [CI upload handoff](docs/asc-upload-ci.md)
- [Documentation index](docs/index.md), [changelog](CHANGELOG.md), [contributing](.github/CONTRIBUTING.md) and [support](.github/SUPPORT.md)

### Getting started

Create a virtual environment outside the checkout, install, then build a synthetic Mac screenshot that needs no Frames, Swift or account:

```bash
venv_dir=$(mktemp -d "${TMPDIR:-/tmp}/asc-screens-venv.XXXXXX")
python3 -m venv "$venv_dir" && . "$venv_dir/bin/activate" && python3 -m pip install -e .
work_dir=$(mktemp -d "${TMPDIR:-/tmp}/asc-screens-example.XXXXXX")
mkdir -p "$work_dir/source/mac"
magick -size 800x500 xc:'#336699' "$work_dir/source/mac/demo.png"
asc-screens "$work_dir/source" --kind mac --mac-style fill --background '#336699' --output-root "$work_dir/source/asc_out"
asc-screens --check "$work_dir/source/asc_out/mac"
```

For real captures, run `asc-screens ./source`. Output goes to `asc_out/`. See [usage](docs/usage.md).

## Features

- Frames iPhone and iPad captures onto a generated background.
- Places Mac window captures on a Mac desktop with the menu bar and Dock, shown on a framed laptop.
- Optional caption templates driven by a locale-keyed copy file.
- Validates image format, configured dimensions and PNG transparency.
- Writes an HTML contact sheet plus JSON review and upload manifests.
- Converts an MP4 to a silent, App Store-oriented preview video.
- Exports product-page header, search results, universal and In-App Event creative images and videos, with fitted copy and adaptive product layouts.
- Fingerprints design inputs and delegates upload to the external `asc` CLI.

## Security

Report vulnerabilities as described in [SECURITY.md](.github/SECURITY.md).

## Licence

MIT; see [LICENSE](LICENSE). See also the [trademark notices](docs/legal/trademarks.md) and [third-party notices](docs/legal/third-party-notices.md).

asc-screens is independent. It is not affiliated with, endorsed by or supported by Apple Inc., Apple Frames, ImageMagick Studio LLC or `appshots`.

## Credits

Device framing uses the Apple Frames CLI and image work uses ImageMagick, both installed separately.
