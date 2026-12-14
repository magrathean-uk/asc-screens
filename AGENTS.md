# App Store screenshot tools

The deliverable is a reviewed set of screenshots for the intended app, device class, language and order. Keep source captures immutable. Write each run into a separate output directory. Preserve the review manifest alongside the selected images.

Use `asc_screens.py` for discovery, framing and validation. Mac desktop composition lives in `asc_mac_desktop.py`. The guided flow starts in `asc_gen.py`. Changes to design inputs can also affect the fingerprints in `asc_screens_ci.py`.

From the repository root, use a Python environment compatible with `pyproject.toml`. Run `python3 -m unittest discover -v`. For rendering changes on a suitable Mac, the optional visual check is `ASC_GOLDEN=1 python3 -m unittest test_asc_golden -v`. Compare the preview at the final size. Look for clipped captions, unsafe crops, unexpected transparency, substituted fonts and stale output included as input.

Keep preview generation, validation and upload separate. Report the image count, device sizes and any rendering check omitted. Never upload, reorder or replace live screenshots as a test.
