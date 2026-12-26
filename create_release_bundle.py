#!/usr/bin/env python3
"""Create a release bundle for one built distribution, inside the builder image."""

import argparse
import re
import subprocess
import tarfile
from pathlib import Path


def pyuscope_version(source_dir):
    match = re.search(
        r'(?m)^version\s*=\s*["\']([^"\']+)["\']\s*$',
        (source_dir / "pyproject.toml").read_text(),
    )
    if not match:
        raise SystemExit("Could not determine version from pyproject.toml")
    return match.group(1)


def gst_plugin_version(source_dir):
    match = re.search(
        r"AC_INIT\(\[toupcam\],\[([^\]]+)\]\)",
        (source_dir / "gst-plugin-toupcam" / "configure.ac").read_text(),
    )
    if not match:
        raise SystemExit("Could not determine version from configure.ac")
    return match.group(1)


def package_field(package, field):
    result = subprocess.run(
        ["dpkg-deb", "--field", str(package), field],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def find_output_deb(output_dir, pattern):
    matches = sorted(output_dir.glob(pattern))
    if not matches:
        raise SystemExit(f"Expected a package matching {pattern}, found none in {output_dir}")
    if len(matches) > 1:
        raise SystemExit(
            "Expected one package matching "
            + pattern
            + ", found "
            + str(len(matches))
            + ": "
            + ", ".join(str(match) for match in matches)
        )
    return matches[0]


INSTALL_SH = """#!/bin/sh
# Install the pyuscope release bundle
set -e
cd "$(dirname "$0")"
for deb in ./*.deb; do
    if [ "$(id -u)" -eq 0 ]; then
        apt-get install --reinstall -y "$deb"
    else
        sudo apt-get install --reinstall -y "$deb"
    fi
done
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--distribution", required=True)
    parser.add_argument("--architecture", required=True)
    parser.add_argument("--output-dir", default="/out", type=Path)
    parser.add_argument("--source-dir", default="/src", type=Path)
    args = parser.parse_args()

    source_dir = args.source_dir
    output_dir = args.output_dir

    version = pyuscope_version(source_dir)
    distribution = args.distribution
    architecture = args.architecture
    bundle_directory = f"pyuscope_{version}+{distribution}_{architecture}"
    versioning_tag = f"{distribution}"

    pyuscope_deb = find_output_deb(
        output_dir,
        f"pyuscope_{version}+{versioning_tag}_{architecture}.deb",
    )
    gst_plugin = gst_plugin_version(source_dir)
    # The gst plugin and SDK packages are both placed under a
    # toupcamsdk_<sdk-version> directory inside the output directory.
    candidates = sorted(
        p for p in output_dir.glob("toupcamsdk_*") if p.is_dir()
    )
    sdk_debs = sorted(
        p
        for directory in candidates
        for p in directory.glob(f"toupcamsdk_*_{architecture}.deb")
    )
    if len(sdk_debs) != 1:
        raise SystemExit(
            f"Expected exactly one Toupcam SDK package for {architecture}, found: "
            + ", ".join(str(p) for p in sdk_debs)
        )
    sdk_deb = sdk_debs[0]

    pkg_dir_name = sdk_deb.parent.name
    gst_deb = find_output_deb(
        output_dir / pkg_dir_name,
        f"gstreamer1.0-toupcam_{gst_plugin}+{distribution}_{architecture}.deb",
    )

    install_sh_path = output_dir / ".install.sh"
    readme_path = output_dir / ".readme.generated"
    install_sh_path.write_text(INSTALL_SH)
    install_sh_path.chmod(0o755)

    git_commit = package_field(pyuscope_deb, "X-Git-Commit")
    git_branch = package_field(pyuscope_deb, "X-Git-Branch")
    git_tag = package_field(pyuscope_deb, "X-Git-Tag")
    git_dirty = package_field(pyuscope_deb, "X-Git-Dirty")
    build_os = package_field(pyuscope_deb, "X-Build-OS")

    readme_lines = [
        f"# {bundle_directory}",
        "",
        "Release bundle built by the containerized Debian build.",
        "",
        f"- Distribution: {distribution}",
        f"- Architecture: {architecture}",
        f"- pyuscope version: {version}",
        f"- GStreamer plugin version: {gst_plugin}",
        f"- SDK version: {sdk_deb.parent.name}",
        f"- Built by: {build_os}",
        f"- X-Git-Branch: {git_branch}",
        f"- X-Git-Tag: {git_tag}",
        f"- X-Git-Commit: {git_commit}",
        f"- X-Git-Dirty: {git_dirty}",
        "",
        "## Packages",
        "",
        f"- {pyuscope_deb.name}",
        f"- {gst_deb.name}",
        f"- {sdk_deb.name}",
        "",
        "## Install",
        "",
        "```sh",
        "sudo apt-get install --reinstall ./*.deb",
        "```",
    ]
    readme_path.write_text("\n".join(readme_lines) + "\n")

    tar_path = output_dir / f"{bundle_directory}.tar.gz"
    tar_path.unlink(missing_ok=True)
    with tarfile.open(tar_path, "w:gz") as tar:
        tar.add(install_sh_path, arcname=f"{bundle_directory}/install.sh")
        tar.add(readme_path, arcname=f"{bundle_directory}/README.md")
        tar.add(source_dir / "VERSION.md", arcname=f"{bundle_directory}/VERSION.md")
        tar.add(pyuscope_deb, arcname=f"{bundle_directory}/{pyuscope_deb.name}")
        tar.add(gst_deb, arcname=f"{bundle_directory}/{gst_deb.name}")
        tar.add(sdk_deb, arcname=f"{bundle_directory}/{sdk_deb.name}")

    install_sh_path.unlink()
    readme_path.unlink()
    print(tar_path)


if __name__ == "__main__":
    main()
