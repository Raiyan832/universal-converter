# Developer guide

## Use the command line

Run PowerShell 7 in the portable folder and call `.\uconvert.exe`. In the project checkout replace that executable with `.\.venv\Scripts\python -X utf8 -m converter`. File examples assume you have supplied the corresponding local paths.

```powershell
.\uconvert.exe --version
.\uconvert.exe engines
.\uconvert.exe inspect .\lesson.mp4
.\uconvert.exe inspect .\lesson.mp4 --route transcribe:json
.\uconvert.exe convert .\lesson.mp4 -t transcribe:json --set model=base --set device=cpu --progress
.\uconvert.exe convert .\lesson.mp4 -t lecture:html --set interval=4 --progress
.\uconvert.exe convert .\page.png -t ocr:pdf --set language=eng --set deskew=true
.\uconvert.exe convert .\book.docx -t office:pdf -o .\exports
.\uconvert.exe convert .\concert.wav -t audio:flac --set full_decode=true --progress
.\uconvert.exe convert .\photo.jpg .\other.png -t image:webp --set width=1280 --jobs 2
.\uconvert.exe convert .\a.pdf .\b.pdf --combine -t pdf-merge:pdf --name Collected
.\uconvert.exe models
.\uconvert.exe models whisper base --verify
```

`engines` reports live capabilities and runs short hardware encoding trials. `inspect` probes the actual file. Its JSON includes operation keys, labels, notes and requirements, and may include private content. Add `--route` to see the type, choices and bounds for the operation on that file. Use the full `engine:target` whenever an extension has multiple meanings.

- Repeat `--set key=value`. Numbers, booleans and quoted JSON strings are parsed as JSON. Other input stays a string. For numeric-looking text use a JSON string, for example `--set 'normalize="-16"'` with native argument passing in PowerShell 7.3+. A stream number is the absolute stream index reported in the inspection.
- `--progress` writes updates to standard error. Results go to standard output as JSON. One array element per conversion includes either a path, size, elapsed time, warnings, engine and verification, or an error and category. The batch exit status is nonzero if any file fails. Successful outputs are kept.
- `--jobs` controls parallel file jobs from 1 to 8. Start at 1 for memory-intensive recognition. `--memory` is a per-job Windows memory ceiling in MiB, default 8192. `--timeout` is seconds for CLI conversion. In Preferences the time field is in minutes. Zero means no conversion deadline. Individual native operations can have their own timeouts.
- `--combine` submits a single operation with inputs in argument order. `--raw` requires a known byte layout, for example `--raw '{"format":"s16le","channels":2,"rate":48000}'`. Use only on headerless samples whose source parameters you know.
- `models whisper base --verify` verifies local files. A model kind and name without `--verify` requests an installation from the pinned catalogue. This is a network operation unless the required files are already present. Staged files have to pass digest checks before publication. The UI allows removal of managed downloads. Bundled and shared files stay separate.

## Build a single EXE

Use a short project path on Windows x64 with 64-bit Python 3.12, PowerShell and the .NET Framework C# compiler. Start in the project root. The first command downloads pinned packages, tools and models, including a compiler for the archive reader. Allow several gigabytes for the downloads, temporary files and build outputs.

```powershell
.\scripts\build.ps1 -Download -Office -Voices -Archives -Zip
.\.venv\Scripts\python -X utf8 scripts\standalone.py
```

The first command builds the portable folder and ZIP. The second checks the ZIP and its checksum, then embeds it in `dist\Windows-x64\Universal Converter.exe`. Each build needs an unused output location. For custom paths, pass `--archive` and `--output` to `standalone.py`. Only use an archive you built or verified yourself. A checksum alone cannot prove its origin.

Double-click the EXE. A progress window appears while the launcher checks and unpacks the files into a versioned folder under `%LOCALAPPDATA%\UniversalConverter\Apps`. The full build needs about 3.4 GB of free space there in addition to the EXE. Later launches reuse the prepared files. To start over, close the app and rename that version folder before reopening the EXE. Settings and history are separate.

The launcher runs as the current user. It supports `--cli` followed by the regular console arguments and `--verify` for a full file check. For interactive command-line work, use `uconvert.exe` in the portable folder. The default build is unsigned. Read the [third-party notices](../THIRD_PARTY.md) before redistributing a build.

## Source setup and build

Use a short local checkout path on Windows x64. The development build uses a full 64-bit CPython 3.12 installation with venv and pip, PowerShell and the 64-bit .NET Framework C# compiler under `%WINDIR%\Microsoft.NET\Framework64\v4.0.30319`. This is a source-tree application. A wheel install on its own would omit the external engines, models and guide.

The first build below uses the network. Start in the root of the source tree and check `python --version`. Give `-Python` an absolute path to the correct 64-bit Python executable if needed. Use a fresh destination. Windows and downloads may require substantial temporary storage.

```powershell
python scripts\source_info.py
.\scripts\build.ps1 -Download -Office -Voices -Archives -Test -Zip
.\.venv\Scripts\python -X utf8 scripts\verify_release.py dist\UniversalConverter --archive dist\UniversalConverter-win64-1.0.0.zip --report build\verified.json
```

The build creates `.venv` when needed. It installs binary wheels with hashes from both lock files, checks dependency consistency, prepares the pinned native tools and model files, optionally runs the tests, and emits the portable directory. The build does not modify the system Python or install LibreOffice system-wide. The verifier uses a trusted local build from this exact source tree. Run it with the development interpreter and PowerShell 7 (pwsh.exe) with WPF available for generating reference XPS pages. That shell is a test dependency. The application runs without it. The verifier checks the seal, version, source fingerprint, guide, lock and notices before execution. It starts the launcher on a private desktop and runs the console and Qt workflows with an isolated profile, offline caches and only Windows directories on PATH. It reads the outputs independently, rechecks the seal and compares each ZIP member if supplied. Use the full build for release verification.

- `-Archives` builds the private archive reader with an isolated LLVM toolchain from SHA-256 pinned downloads. No administrator install is needed. To cache the sources and compiler separately, run `.\.venv\Scripts\python scripts\prepare_archive.py --download --fetch-only`. To use them offline, omit `--download --fetch-only`. The build takes several minutes the first time. Native build logs stay in `build/native`. The compiler, sources and upstream test files stay outside the distributed application.
- `-Office` adds the private LibreOffice tree. Without it, the app can discover a compatible system installation. `-Voices` adds the multilingual Kokoro pack. Without it, Windows voices can still work. OCR packs, multilingual Whisper Base, and speaker models are prepared independently.
- `-Environment build\venv-clean` chooses another environment. Omit `-Download` for an offline build with the required wheels already installed and native/model assets available locally. `-Destination build\candidate` changes the folder name. ZIP names follow the destination name and version.
- `scripts/build.py` checks installed runtime package records, copies the private interpreter and packages, compiles separate console and desktop launchers and writes `build-info.json`, `dependencies.json` and `SHA256SUMS.txt`. The package keeps the application, standard library and common image modules as source with checked-hash bytecode. Use the same Python 3.12 build for packaging and release verification. The verifier regenerates and compares every cache before launch. The optional ZIP is read back for CRC integrity. The external SHA-256 file covers the ZIP. Repeating the procedure reproduces a configuration. Source timestamps, generated launchers, installation paths and ZIP timestamps can change binary hashes.
- The checkout may be developed without assembling a portable folder. The commands below create a complete isolated environment from a clean source tree, including optional assets.

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install --disable-pip-version-check --only-binary=:all: --require-hashes -r requirements.lock -r requirements-dev.lock
.\.venv\Scripts\python -m pip check
.\.venv\Scripts\python -X utf8 scripts\prepare_tools.py --download --office
.\.venv\Scripts\python -X utf8 scripts\prepare_archive.py --download
.\.venv\Scripts\python -X utf8 scripts\prepare_models.py --neural diarization kokoro
.\.venv\Scripts\python -X utf8 -m converter gui
```

## Verify and export a source checkpoint

Run `python scripts/source_archive.py` from a clean Git checkout. It writes the committed source files to a ZIP in `dist` and a SHA-256 checksum alongside it. Use `--output` to choose a different unused ZIP path. The exporter checks paths and verifies every file against its committed Git object. The ZIP excludes Git history and local build products. After extraction, run `python scripts/source_info.py` to check the source layout. Exporting a new snapshot requires Git.

## Regression testing and recovery

```powershell
.\.venv\Scripts\python scripts\source_info.py
.\.venv\Scripts\python -X utf8 scripts\qa.py --label full --no-skips
.\.venv\Scripts\python -X utf8 scripts\qa.py --label pages -- tests/test_pages.py
```

The runner creates an isolated profile under `build/qa` and records the source fingerprint before and after pytest. Reports, logs and JUnit XML stay in the ignored build folder. Use `--no-skips` on a fully provisioned machine. If a run was interrupted after writing complete XML, confirm the process has stopped and use `python scripts/qa.py --recover RUN_ID`. Recovery cannot reconstruct the original exit code.

Fixtures are generated in temporary directories. Integration tests use installed native components. The desktop group uses real Qt controls on the Windows platform without requiring a user-visible window. Set `UCONVERT_CAPTURE=1` to keep test-window captures in `build/ui`. Do not use a personal folder as the test profile. Keep captures, user files, runtime caches and downloaded models out of commits.

## Architecture and changes

1. `converter/detect.py` reads signatures, package members, text and media streams into an `Info`. Treat file extensions as hints. Add new signatures with malformed and renamed test cases. Register only meaningful operations for each input.
2. `converter/discovery.py` gathers engine, hardware, format and model capabilities. `converter/registry.py` combines adapters. An adapter exposes `ENGINES`, `routes(info, tools)`, `fields(info, route, tools)` and `execute(context)`. Multi-input adapters also expose `combine`. Keep settings typed. Add a missing requirement or loss note if a proposed route needs it.
3. `converter/client.py` starts an isolated worker for inspection, preview and conversion. `converter/worker.py` rechecks source facts, operation and settings. A `Context` has a private work directory, selected sources, typed settings, output path, progress callback, metrics and warnings. Never construct a shell command from file contents.
4. Write only to the assigned work area. `converter/verify.py` checks the output before publication. Extend verification for new containers. Use an independent reader and content assertions in tests. Special attention belongs on empty results, suffix-only changes, metadata, page count, data types, sample rate, stream timing and original hashes.
5. Both clients call the same code. Keep model loads, file probing and native operations off the GUI thread. `converter/ui/jobs.py` owns the queue. `converter/journal.py` manages SQLite. The default data root is `%LOCALAPPDATA%\UniversalConverter` or `UCONVERT_HOME` when specified before startup. Never persist private recognition prompts.
6. Re-run affected tests, inspect the UI where relevant, amend the user and format guides and document any changes to behavior. Re-check notices and dependency hashes before shipping new code or models. Rebuild to an unused path and verify the resulting copy.

The application includes worker lifetime and memory controls on Windows. Native engines still run under the user's account. Treat shell integration, any external services and new active document readers as separate trust decisions. Keep all untrusted data paths separate from executable search paths and injected model catalogues.
