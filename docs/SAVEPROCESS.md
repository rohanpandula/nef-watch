# Driving NX Studio's own converter (`SaveProcess`)

`tool/nx_saveprocess.py` runs NX Studio’s own export helper on Apple Silicon.
With NX Studio 1.10.1.3002, full-size 16-bit LZW exports matched the GUI on
[six as-shot Z f files](VALIDATION.md#16-bit-nx-studio-comparison), including
the embedded ICC profiles. This standalone tool leaves the watcher unchanged.

```bash
python3 tool/nx_saveprocess.py DSC_0001.NEF output.tif --format lzw16
```

The default format is uncompressed 16-bit TIFF. Use `--format lzw16` for
the tested settings. Choose a new output path because a successful export
replaces an existing file. Use a dedicated directory for `--cache` if you
override the default. Preparation can remove its `bundle` and `staging`
subdirectories.

## Why the helper, rather than the SDK

The SDK route renders with `kNkfl_RawParameterSet_AsShot` and lands within
roughly 1.7/255 of NX Studio but never exactly on it
([VALIDATION.md](VALIDATION.md)). The helper is the code the application calls
*after* it has resolved the settings the sidecar and the export options carry,
so the same converter runs on those. Anything the SDK does differently from the
application on those settings is bypassed rather than re-implemented; settings
the application resolves elsewhere are not covered.

## Protocol

Recovered from the arm64 slice of `Contents/MacOS/SaveProcess` in the shipping
bundle and confirmed against a captured invocation:

- `argc` must be 3 and `argv[1]` must be the literal `TCJ`, or the helper
  returns `0x1331` before reading anything. `argv[2]` is the settings file.
- The settings file is CRLF-separated `Key=Value` lines. It is split on the
  first `=` and both halves are trimmed. An empty `InputFile` or `OutputFile`
  aborts the same way. The key order the application writes is fixed and starts
  `InputFile`, `OutputFile`, `ConvertWidth`, `ConvertHeight`, `Format`,
  `TiffOption`, `JpegQuality`; `SidecarFile` is inserted third when present.
- `Format` takes `FileType_TIFF`, `FileType_TIFF_LZW`, `FileType_JPEG`,
  `FileType_HEIF`; `TiffOption` carries the *colour* type, `ColorType_RGB8` or
  `ColorType_RGB16`.
- The parser only looks for the substring `.hyd` in the settings path, which
  selects this branch. The layout that works, and the one the application uses,
  is the project temp folder the Nkv runtime derives from `TMPDIR`:
  `$TMPDIR/Nikon/NX Studio/RTL/`. Without that folder the SDK initialiser fails
  with code 6.
- `Contents/Resources/enum_string.csv` and `uuid_string.csv` are loaded at
  startup and are absent from the shipping bundle. Both start with `count,N`;
  enum rows are `<group>,enum,<count>` then `<value>,<name>`; uuid rows are
  `<hex32>,<name>`, where the number is only the leading 32 bits of the service
  uuid.
- A bundle **copy** is required, because the shipped one is root owned, and the
  copy must not keep the `.app` suffix: with it, the copy stalls in `dyld`
  before `main`; without it, it launches. The copy is re-signed ad hoc with
  `com.apple.security.cs.disable-library-validation`, or the hardened runtime
  rejects the service plugins.
- Progress is reported on stdout as `SAVEPROCESS TCJ <pid> PROGRESS <n> 100`
  and `FINISH ERROR_NONE`. `main` always returns 0, so **the exit status is not
  the result** — the `FINISH` line is.

## Develop settings

Settings travel in the sidecar NX writes when saving with adjustments stored
beside the file (`<parent>/NKSC_PARAM/<file name>.nksc`, `NIKONADJ\t` header).
`SidecarFile` in the settings file points at one. A `.nka` from "Save All
Adjustments" is a different, partial serialization and is rejected with
`ERROR_NotSupported`.

Plain settings in the sidecar are honoured: raising
`nikon::ExposureSettings` `Gain` to 1 brightens the render and to 100 saturates
it, so the file is genuinely being read.

The **Picture Control** was not reached this way. `nikon::PictureControl`
carries an NCP profile base64 in `Export/ExportData` and again in
`Custom/CustomData`, selected by the `SelectedPictureControl` and `PictureControl`
scalars. On the test frame, setting either scalar to another value changed
nothing, and deleting both profiles changed nothing either — the render stayed
byte-identical with the blob gone.

The likeliest reading is that the blob and the file's recorded control described
the same profile, so removing the blob only fell back to that same control. That
is **not established**: no experiment here changed the recorded control and
re-rendered, and no second, known-different profile was tried. So treat "editing
these keys does not select a look" as the finding, and the blob-versus-recorded
question as open. Choosing a look reliably still means the application's Picture
Control menu, which writes the blob into the sidecar on save.

## Export options

`--width`/`--height` (0 is full size), `--quality`, `--dpi` and
`--dynamic-range` all take effect and were each checked by reading the result
back; a 1200×800 request at `--dpi 72` comes back 800×1200 tagged 72 dpi.

## Checking a render

Export the same NEF from the application as a full-size 16-bit LZW TIFF
with the same color profile and adjustments. Install the dependencies from
`requirements.txt`, then put the GUI file first in the comparison.

```bash
python3 tool/nx_saveprocess.py DSC_0001.NEF helper.tif --format lzw16
python3 tool/validate_tiffs.py gui=export.tif helper=helper.tif
```

With the original six private NEFs, run this regression test from the repo
root. It creates a temporary cache and compares each rendered image against
the recorded GUI hashes. Without the environment variable the test skips.

```bash
NEF_WATCH_NX_FIXTURES=/path/to/nefs python3 -m unittest discover -s tests -p test_nx_reference.py -v
```

Use `--format lzw8` only when you need 8-bit output. The 8-bit helper
exports varied between runs, even with the same inputs and settings.

## Caveats

- The helper inherits the application's defaults for anything the sidecar does
  not set, so a reference is only meaningful for a file whose recorded settings
  are the ones you mean to test.
- Two keys are worth watching: `DevelopColorMode=0` and `TaskTypeSet=0` are the
  values the application writes for a normal export, and were not varied.
- The bundle copy is cached under `~/.cache/nx-saveprocess` and validated by a
  marker written after signing. Delete that directory to force a rebuild after
  an NX Studio update.
