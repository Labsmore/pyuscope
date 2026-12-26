#!/usr/bin/env python3
"""Build pyuscope Debian packages for supported distributions."""

import argparse
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent
CONTAINERFILE = ROOT / "deb.containerfile"
GST_PLUGIN_ROOT = ROOT / "gst-plugin-toupcam"
BUILD_BUNDLE = ROOT / "create_release_bundle.py"


def pyuscope_version():
    # Same source as build_deb.project_version()
    pyproject = (ROOT / "pyproject.toml").read_text()
    match = re.search(
        r"(?m)^version\s*=\s*[\"']([^\"']+)[\"']\s*$", pyproject
    )
    if not match:
        raise SystemExit("Could not determine version from pyproject.toml")
    return match.group(1)


DISTRIBUTIONS = {
    "ubuntu26.04": "ubuntu:26.04",
    "ubuntu24.04": "ubuntu:24.04",
    "ubuntu22.04": "ubuntu:22.04",
    "debian12": "debian:12",
    "debian13": "debian:13",
}


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--distribution",
        action="append",
        choices=DISTRIBUTIONS,
        dest="distributions",
        help="Build only this distribution; may be repeated (default: all)",
    )
    parser.add_argument(
        "--engine",
        choices=("auto", "podman", "docker"),
        default="auto",
        help="Container engine (default: prefer Podman, then Docker)",
    )
    parser.add_argument(
        "--rebuild-images",
        action="store_true",
        help="Rebuild cached toolchain images",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "dist",
        help="Host output directory (default: ./dist)",
    )
    return parser.parse_args()


def command(*args, cwd=None):
    printable = " ".join(os.fspath(arg) for arg in args)
    print(f"+ {printable}", flush=True)
    subprocess.run(
        [os.fspath(arg) for arg in args],
        cwd=cwd,
        check=True,
    )


def select_engines(requested):
    if requested != "auto":
        if shutil.which(requested) is None:
            raise SystemExit(f"Container engine not found: {requested}")
        return [requested]
    engines = [
        candidate
        for candidate in ("podman", "docker")
        if shutil.which(candidate)
    ]
    if not engines:
        raise SystemExit("Neither Podman nor Docker was found")
    return engines


def image_exists(engine, image):
    return (
        subprocess.run(
            [engine, "image", "inspect", image],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        ).returncode
        == 0
    )


def host_platform():
    machine = platform.machine().lower()
    platforms = {
        "amd64": "linux/amd64",
        "x86_64": "linux/amd64",
        "aarch64": "linux/arm64",
        "arm64": "linux/arm64",
        "armv7l": "linux/arm/v7",
        "armv6l": "linux/arm/v6",
        "i386": "linux/386",
        "i686": "linux/386",
    }
    try:
        return platforms[machine]
    except KeyError:
        raise SystemExit(f"Unsupported host machine architecture: {machine}")


def image_name(distribution, container_platform):
    architecture = container_platform.split("/", 1)[-1].replace("/", "-")
    return f"localhost/pyuscope-deb-builder:{distribution}-{architecture}"


def build_image(
    engine, distribution, base_image, container_platform, rebuild
):
    image = image_name(distribution, container_platform)
    if rebuild or not image_exists(engine, image):
        command(
            engine,
            "build",
            "--platform",
            container_platform,
            "--build-arg",
            f"BASE_IMAGE={base_image}",
            "--tag",
            image,
            "--file",
            CONTAINERFILE,
            ROOT,
        )
    else:
        print(f"Using cached image {image}")
    return image


def selinux_enabled():
    enforce = Path("/sys/fs/selinux/enforce")
    try:
        return enforce.read_text().strip() == "1"
    except OSError:
        return False


def volume(path, container_path, read_only, use_selinux):
    options = "ro" if read_only else "rw"
    if use_selinux:
        options += ",z"
    return f"{path}:{container_path}:{options}"


def run_container_build(
    engine,
    image,
    container_platform,
    command_args,
    output_dir,
    workdir="/src",
    env_args=(),
    extra_volumes=(),
):
    use_selinux = selinux_enabled()
    args = [
        engine,
        "run",
        "--rm",
        "--platform",
        container_platform,
        "--env",
        "HOME=/tmp",
    ]
    for extra in env_args:
        args.extend(["--env", extra])
    args.extend(["--volume", volume(ROOT, "/src", True, use_selinux)])
    args.extend(["--volume", volume(output_dir, "/out", False, use_selinux)])
    for host_path, container_path in extra_volumes:
        args.extend(["--volume", volume(host_path, container_path, False, use_selinux)])
    args.extend(["--workdir", workdir])
    if engine == "podman":
        args.extend(["--userns", "keep-id"])
    else:
        args.extend(["--user", f"{os.getuid()}:{os.getgid()}"])
    args.append(image)
    args.extend(command_args)
    command(*args)


def build_distribution(
    engine,
    distribution,
    image,
    output_dir,
    cache_dir,
    container_platform,
):
    distribution_cache_dir = cache_dir / distribution
    distribution_cache_dir.mkdir(parents=True, exist_ok=True)
    run_container_build(
        engine,
        image,
        container_platform,
        ["./build_deb.py", "--distribution-tag", distribution, "--output-dir", "/out"],
        output_dir,
        workdir="/src",
        env_args=("UV_CACHE_DIR=/uv-cache", "UV_LINK_MODE=copy"),
        extra_volumes=((distribution_cache_dir, "/uv-cache"),),
    )


def build_sdk_package(
    engine,
    image,
    container_platform,
    output_dir,
    architecture,
):
    run_container_build(
        engine,
        image,
        container_platform,
        [
            "python3",
            "build_toupcamsdk_deb.py",
            "--architecture",
            architecture,
            "--output-dir",
            "/out",
        ],
        output_dir,
        workdir="/src/gst-plugin-toupcam",
    )


def build_gst_package(engine, distribution, rebuild_images, output_dir):
    args = [
        sys.executable,
        GST_PLUGIN_ROOT / "build_distribution_debs.py",
        "--engine",
        engine,
        "--distribution",
        distribution,
        "--output-dir",
        os.fspath(output_dir),
    ]
    if rebuild_images:
        args.append("--rebuild-images")
    command(*args, cwd=GST_PLUGIN_ROOT)


def create_release_bundle(
    engine,
    image,
    container_platform,
    output_dir,
    distribution,
    version,
    architecture,
):
    run_container_build(
        engine,
        image,
        container_platform,
        [
            "python3",
            "create_release_bundle.py",
            "--distribution",
            distribution,
            "--architecture",
            architecture,
            "--output-dir",
            "/out",
        ],
        output_dir,
        workdir="/src",
    )
    return output_dir / f"pyuscope_{version}+{distribution}_{architecture}.tar.gz"


def built_architecture(output_dir, distribution, pyuscope_version_str):
    """Derive the target architecture from the already-built pyuscope .deb."""
    matches = sorted(
        output_dir.glob(f"pyuscope_{pyuscope_version_str}+{distribution}_*.deb")
    )
    if not matches:
        raise SystemExit(f"Could not find the built pyuscope package in {output_dir}")
    if len(matches) > 1:
        raise SystemExit(
            "Found multiple candidates for the pyuscope package: "
            + ", ".join(os.fspath(match) for match in matches)
        )
    # pyuscope_<version>+<distribution>_<architecture>.deb
    try:
        suffix = matches[0].stem.split("+", 1)[1]
        return suffix.rsplit("_", 1)[1]
    except IndexError:
        raise SystemExit(f"Could not determine architecture from {matches[0]}")


def main():
    args = parse_args()
    engines = select_engines(args.engine)
    container_platform = host_platform()
    distributions = args.distributions or list(DISTRIBUTIONS)
    output_dir = args.output_dir.expanduser().resolve()
    cache_dir = ROOT / ".deb-build-cache" / "uv"
    output_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    print(f"Container engines: {', '.join(engines)}")
    print(f"Container platform: {container_platform}")
    print(f"Output directory: {output_dir}")

    bundles = []
    sdk_built = False
    for distribution in distributions:
        print(f"\n=== Building {distribution} ===", flush=True)
        image = None
        engine = None
        for engine_index, engine in enumerate(engines):
            try:
                image = build_image(
                    engine,
                    distribution,
                    DISTRIBUTIONS[distribution],
                    container_platform,
                    args.rebuild_images,
                )
                build_distribution(
                    engine,
                    distribution,
                    image,
                    output_dir,
                    cache_dir,
                    container_platform,
                )
                break
            except subprocess.CalledProcessError:
                if engine_index + 1 == len(engines):
                    raise
                print(
                    f"\n{engine} failed; retrying {distribution} with "
                    f"{engines[engine_index + 1]}",
                    flush=True,
                )
                image = None
        if image is None:
            raise RuntimeError(f"Failed to build image/build for {distribution}")

        architecture = built_architecture(output_dir, distribution, pyuscope_version())

        if not sdk_built:
            print(
                "\n=== Building Toupcam SDK package (inside the builder image) ===",
                flush=True,
            )
            build_sdk_package(engine, image, container_platform, output_dir, architecture)
            sdk_built = True

        print(f"\n=== Building GStreamer package for {distribution} ===", flush=True)
        build_gst_package(engine, distribution, args.rebuild_images, output_dir)

        bundles.append(
            create_release_bundle(
                engine,
                image,
                container_platform,
                output_dir,
                distribution,
                pyuscope_version(),
                architecture,
            )
        )

    print("\nBuilt packages:")
    for package in sorted(
        output_dir.glob(f"pyuscope_{pyuscope_version()}+*.deb")
    ):
        print(package)
    print("\nBuilt release bundles:")
    for bundle in bundles:
        print(bundle)


if __name__ == "__main__":
    main()
