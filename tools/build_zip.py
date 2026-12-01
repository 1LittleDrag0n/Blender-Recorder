#!/usr/bin/env python3
"""Build the Linux add-on zip.

    python3 tools/build_zip.py 1.2.3        # or v1.2.3
    -> dist/Blender-Recorder-1.2.3-linux.zip

The version is written into the zipped copies of blender_manifest.toml and
__init__.py (bl_info); the files in the repo are left untouched.
"""

import os
import re
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Everything the add-on needs on Linux (the Windows helper is left out).
FILES = [
    "__init__.py",
    "operators.py",
    "blender_manifest.toml",
    "LICENSE",
    "README.md",
    "extras/sr_capture_linux.py",
    "video editing template/video editing template.blend",
]


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: build_zip.py <version>   e.g. 1.2.3 or v1.2.3")

    version = sys.argv[1].lstrip("vV")
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", version)
    if not m:
        sys.exit(f"version must look like 1.2.3, got {sys.argv[1]!r}")
    major, minor, patch = m.groups()

    out_dir = os.path.join(ROOT, "dist")
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, f"Blender-Recorder-{version}-linux.zip")

    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel in FILES:
            src = os.path.join(ROOT, rel)
            if not os.path.exists(src):
                sys.exit(f"missing file: {rel}")

            if rel == "blender_manifest.toml":
                text = open(src, encoding="utf-8").read()
                text, n = re.subn(r'(?m)^version\s*=\s*".*?"',
                                  f'version = "{version}"', text)
                if n != 1:
                    sys.exit("could not find version line in blender_manifest.toml")
                zf.writestr(rel, text)
            elif rel == "__init__.py":
                text = open(src, encoding="utf-8").read()
                text, n = re.subn(r'"version"\s*:\s*\([^)]*\)',
                                  f'"version": ({major}, {minor}, {patch})', text)
                if n != 1:
                    sys.exit("could not find bl_info version in __init__.py")
                zf.writestr(rel, text)
            else:
                zf.write(src, rel)

    print(out_path)


if __name__ == "__main__":
    main()
