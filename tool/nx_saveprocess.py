#!/usr/bin/env python3
"""Render a NEF with NX Studio's own converter, without the NX Studio UI.

NX Studio spawns Contents/MacOS/SaveProcess for exports. With NX Studio
1.10.1.3002, --format lzw16 matched the GUI's decoded RGB samples and ICC
profile on six full-size, as-shot Nikon Z f files without sidecars.
The 8-bit exports varied between runs. See docs/VALIDATION.md for scope.

The protocol, recovered from the arm64 binary and confirmed against a captured
invocation, is in `docs/SAVEPROCESS.md`. In short: `argv[1]` is the literal
`TCJ`, `argv[2]` is a CRLF `Key=Value` settings file inside a `.hyd` path under
`$TMPDIR/Nikon/NX Studio/RTL/`, and `SidecarFile` in that file is how develop
settings reach the converter.

This needs NX Studio installed on macOS arm64; it is not a portable renderer.
The shipped bundle is root owned, so the script copies it once into a writable
location, seeds two enum tables the SDK needs, ad-hoc signs the copy, and reuses
it afterwards.

Usage:
    python3 tool/nx_saveprocess.py SOURCE.NEF OUT.TIF [--format tiff16|lzw8|lzw16|jpeg]
                                    [--sidecar FILE.nksc] [--width N] [--height N]
                                    [--quality 1-100] [--dpi N] [--dynamic-range 0|1]
                                    [--app PATH] [--cache DIR] [--keep-settings]

Exit codes:
    0  exported
    1  a bad argument
    2  the source or the sidecar is missing
    3  NX reported a failure or wrote nothing
    4  the bundle copy or the output file could not be prepared
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional

STOCK_APP = Path("/Applications/Nikon Software/NX Studio/NX Studio.app")
DEFAULT_CACHE = Path.home() / ".cache" / "nx-saveprocess"

# A copy that keeps the `.app` suffix stalls in dyld before `main`; the same
# copy without it launches.
BUNDLE_NAME = "bundle"

# The export service uuid, read out of `libimage_export.n5m`'s mangled
# `static_uuid` template (2236569812, 37849, 17153, ...) -> 854F58D4-93D9-4301-
# B3C0-325A4D602B35. Only the leading 32 bits are indexed.
EXPORT_SERVICE_UUID = "854f58d4"

FORMATS = {
    # name: (Format, TiffOption)
    "tiff16": ("FileType_TIFF", "ColorType_RGB16"),
    "lzw8": ("FileType_TIFF_LZW", "ColorType_RGB8"),
    "lzw16": ("FileType_TIFF_LZW", "ColorType_RGB16"),
    "jpeg": ("FileType_JPEG", "ColorType_RGB8"),
}

ENUM_NAMES = [
    "FileType_TIFF",
    "FileType_TIFF_LZW",
    "FileType_JPEG",
    "FileType_NEF",
    "FileType_NRW",
    "FileType_HEIF",
    "FileType_MOV",
    "ColorType_RGB8",
    "ColorType_RGB16",
    "ColorType_CMYK",
]


class PreparationError(RuntimeError):
    """The bundle copy or its signing did not come out usable."""


@contextlib.contextmanager
def cache_lock(cache: Path):
    """Serialise preparation, so two first runs cannot clear each other's work."""
    cache.mkdir(parents=True, exist_ok=True)
    with open(cache / "lock", "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def prepare_bundle(app: Path, cache: Path) -> Path:
    """Copy the stock bundle once, sign it, and seed the enum/uuid tables.

    The copy is built, signed and seeded in a staging directory and published
    only once all of that succeeded, so an interrupted run cannot leave a half
    bundle that every later run trusts. The marker is written last for the same
    reason.
    """
    bundle = cache / BUNDLE_NAME
    binary = bundle / "Contents/MacOS/SaveProcess"
    marker = cache / "ready"
    if binary.exists() and marker.exists():
        return binary
    if not app.exists():
        raise PreparationError(f"NX Studio is not installed at {app}")
    staging = cache / "staging"
    marker.unlink(missing_ok=True)
    shutil.rmtree(staging, ignore_errors=True)
    shutil.rmtree(bundle, ignore_errors=True)
    try:
        cache.mkdir(parents=True, exist_ok=True)
        shutil.copytree(app, staging, symlinks=True)
        _sign(cache, staging / "Contents/MacOS/SaveProcess")
        _seed_tables(staging / "Contents/Resources")
    except OSError as error:
        shutil.rmtree(staging, ignore_errors=True)
        raise PreparationError(f"could not prepare the bundle: {error}") from error
    except PreparationError:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    try:
        staging.rename(bundle)
        marker.write_text("")
    except OSError as error:
        shutil.rmtree(staging, ignore_errors=True)
        raise PreparationError(f"could not publish the bundle: {error}") from error
    return binary


def _sign(cache: Path, binary: Path) -> None:
    """Ad-hoc sign, keeping the hardened runtime from rejecting the services."""
    entitlements = cache / "entitlements.plist"
    try:
        entitlements.write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
            '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0"><dict>\n'
            "<key>com.apple.security.cs.disable-library-validation</key><true/>\n"
            "</dict></plist>\n"
        )
    except OSError as error:
        raise PreparationError(f"could not write the entitlements: {error}") from error
    signed = subprocess.run(
        ["codesign", "--force", "--sign", "-", "--entitlements",
         str(entitlements), str(binary)],
        check=False,
        capture_output=True,
        text=True,
    )
    if signed.returncode != 0:
        raise PreparationError(f"codesign failed: {signed.stderr.strip()}")


def _seed_tables(resources: Path) -> None:
    """Write the two enum tables the SDK reads before it will initialise."""
    try:
        enum_rows = []
        for group in range(24):
            enum_rows.append(f"{group},enum,{len(ENUM_NAMES)}")
            enum_rows.extend(f"{value},{name}" for value, name in enumerate(ENUM_NAMES))
        (resources / "enum_string.csv").write_text(
            "\n".join(["count,0", *enum_rows]) + "\n"
        )
        (resources / "uuid_string.csv").write_text(
            f"count,1\n{EXPORT_SERVICE_UUID},image_export\n"
        )
    except OSError as error:
        raise PreparationError(f"could not seed the resource tables: {error}") from error


def settings_blob(
    source: Path,
    output: Path,
    fmt: str,
    sidecar: Optional[Path],
    width: int = 0,
    height: int = 0,
    quality: int = 85,
    dpi: float = 300.0,
    dynamic_range: int = 0,
) -> str:
    """The exact key order NX Studio writes, CRLF terminated.

    `ConvertWidth`/`ConvertHeight` of 0 mean full size. `SidecarFile` is
    inserted third when present, which is where the application puts it.
    """
    format_value, color_value = FORMATS[fmt]
    rows = [
        f"InputFile={source}",
        f"OutputFile={output}",
        f"ConvertWidth={width}",
        f"ConvertHeight={height}",
        f"Format={format_value}",
        f"TiffOption={color_value}",
        f"JpegQuality={quality}",
        "NoGeoTag=0",
        "NoShootingInfo=0",
        "NoIPTCInfo=0",
        "NoColorProfile=0",
        "EmbededColorProfile=0",
        "DefaultColorSpace=/Library/Application Support/Nikon/Profiles/NKsRGB.icm",
        "ConvertTosRGB=0",
        "UsePreview=0",
        "ApplicationName=NX Studio 1.10 M",
        "DevelopColorMode=0",
        "UpScaleRawSize=0",
        f"DPI={dpi:.6f}",
        f"DynamicRange={dynamic_range}",
        "HeifOption=0",
        "IsUseRGBProfileInstead=0",
        "ChangeColorProfile=0",
        "TaskTypeSet=0",
    ]
    if sidecar is not None:
        rows.insert(2, f"SidecarFile={sidecar}")
    return "".join(row + "\r\n" for row in rows)


def main(argv: list) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--format", choices=sorted(FORMATS), default="tiff16")
    parser.add_argument("--sidecar", type=Path, default=None)
    parser.add_argument("--width", type=int, default=0, help="output width; 0 is full size")
    parser.add_argument("--height", type=int, default=0, help="output height; 0 is full size")
    parser.add_argument("--quality", type=int, default=85, help="JPEG quality, 1-100")
    parser.add_argument("--dpi", type=float, default=300.0)
    parser.add_argument(
        "--dynamic-range", type=int, default=0, choices=(0, 1), help="wide dynamic range"
    )
    parser.add_argument("--app", type=Path, default=STOCK_APP)
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    parser.add_argument("--keep-settings", action="store_true")
    args = parser.parse_args(argv)

    source = args.source.resolve()
    if not source.is_file():
        print(f"source not found: {source}", file=sys.stderr)
        return 2
    # The helper only skips a missing sidecar silently, so a typo would render
    # the defaults and look like a successful run.
    sidecar = args.sidecar.resolve() if args.sidecar is not None else None
    if sidecar is not None and not sidecar.is_file():
        print(f"sidecar not found: {sidecar}", file=sys.stderr)
        return 2
    if args.width < 0 or args.height < 0:
        print("width and height cannot be negative", file=sys.stderr)
        return 1
    if not 1 <= args.quality <= 100:
        print("quality must be 1-100", file=sys.stderr)
        return 1
    # The value is serialised to six decimals, so anything smaller formats as zero.
    if not math.isfinite(args.dpi) or round(args.dpi, 6) <= 0:
        print("dpi must be a positive finite number", file=sys.stderr)
        return 1
    output = args.output.resolve()
    # The render is moved over the destination, so an output that *is* an input
    # would replace it. `samefile` rather than string equality: the default
    # filesystem here is case-insensitive, so `photo.NEF` and `photo.nef` are
    # one file with two spellings.
    def alias(candidate, taken):
        if taken is None or candidate is None:
            return False
        if candidate == taken:
            return True
        try:
            return os.path.samefile(candidate, taken)
        except OSError:
            return False

    for taken, what in ((source, "source"), (sidecar, "sidecar")):
        if alias(output, taken):
            print(f"output is the {what}: {output}", file=sys.stderr)
            return 1
    # The settings file is CRLF rows of trimmed `Key=Value`, so a path that is
    # not already trimmed or that carries a line break cannot survive it.
    for path, what in ((source, "source"), (sidecar, "sidecar"), (output, "output")):
        if path is None:
            continue
        text = str(path)
        if text != text.strip() or "\r" in text or "\n" in text:
            print(
                f"{what} path has leading/trailing space or a line break: {text!r}",
                file=sys.stderr,
            )
            return 1
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        with cache_lock(args.cache.resolve()):
            binary = prepare_bundle(args.app.resolve(), args.cache.resolve())
    except (PreparationError, OSError) as error:
        print(f"could not prepare the bundle: {error}", file=sys.stderr)
        return 4

    # Render beside the destination and move into place afterwards, so a stale
    # file at the destination cannot be mistaken for this run's result.
    try:
        handle, partial_name = tempfile.mkstemp(
            prefix=f".{output.name}.", suffix=".partial", dir=output.parent
        )
        os.close(handle)
    except OSError as error:
        print(f"could not reserve a partial file: {error}", file=sys.stderr)
        return 4
    partial = Path(partial_name)

    def discard() -> None:
        """Remove the partial without letting cleanup hide the real failure."""
        try:
            partial.unlink(missing_ok=True)
        except OSError:
            pass

    try:
        with tempfile.TemporaryDirectory(prefix="nx-saveprocess-") as temp:
            root = Path(temp)
            settings_dir = root / "Nikon" / "NX Studio" / "RTL"
            settings_dir.mkdir(parents=True)
            settings = settings_dir / "NkvTmp0001.hyd"
            settings.write_bytes(
                settings_blob(
                    source,
                    partial,
                    args.format,
                    sidecar,
                    args.width,
                    args.height,
                    args.quality,
                    args.dpi,
                    args.dynamic_range,
                ).encode()
            )
            # The runtime derives the settings folder from TMPDIR, so the
            # variable has to point at the tree just built, with the trailing
            # separator it expects.
            env = {**os.environ, "TMPDIR": temp + "/"}
            finished = subprocess.run(
                [str(binary), "TCJ", str(settings)],
                env=env,
                capture_output=True,
                text=True,
            )
            if args.keep_settings:
                kept = output.with_suffix(".hyd")
                # The settings can land on an input too, so the same alias test
                # applies, and the copy goes through a temporary so a failure
                # cannot truncate a file the caller still needs.
                clash = [w for t, w in ((source, "source"), (sidecar, "sidecar"))
                         if alias(kept, t)]
                if clash:
                    print(f"settings file would overwrite the {clash[0]}: {kept}",
                          file=sys.stderr)
                else:
                    # `mkstemp` creates exclusively, so the staging name cannot
                    # itself be a link to something we are copying.
                    staged = None
                    try:
                        handle, staged = tempfile.mkstemp(
                            prefix=f".{kept.name}.", suffix=".partial",
                            dir=kept.parent,
                        )
                        os.close(handle)
                        shutil.copyfile(settings, staged)
                        Path(staged).replace(kept)
                        staged = None
                        print(f"settings: {kept}", file=sys.stderr)
                    except OSError as error:
                        print(f"could not keep the settings: {error}", file=sys.stderr)
                    finally:
                        if staged is not None:
                            try:
                                Path(staged).unlink(missing_ok=True)
                            except OSError:
                                pass

        lines = finished.stdout.strip().splitlines()
        succeeded = finished.returncode == 0 and any(
            line.endswith("FINISH ERROR_NONE") for line in lines
        )
        if not succeeded:
            reason = lines[-1] if lines else finished.stderr.strip() or "no output"
            died = f"signal {-finished.returncode}" if finished.returncode < 0 else ""
            print(f"export failed: {reason} {died}".rstrip(), file=sys.stderr)
            return 3
        # The result is unlinked by the move, so a partial that is still there
        # afterwards is a failure, not a leftover to clean up.
        try:
            size = partial.stat().st_size
        except OSError:
            size = 0
        if size == 0:
            print("NX reported success but wrote nothing", file=sys.stderr)
            return 3
        partial.replace(output)
    except OSError as error:
        print(f"could not run the converter: {error}", file=sys.stderr)
        return 4
    finally:
        discard()
    print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
