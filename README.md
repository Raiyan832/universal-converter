# Universal Converter

A Windows desktop application for converting local files, recognizing scanned pages, transcribing recordings and making narrated audio or slides. It shares its conversion engines and settings with a command-line client. You can process a mixed folder in one queue, choose an operation per file and check the resulting files before opening them.

## Build from source

See the [developer guide](docs/DEVELOPER.md) for Windows x64 setup with Python 3.12, dependency locks, tests and packaging. The source ZIP includes the code and reproducible test fixtures. Native tools, model weights and the portable application are separate downloads or build outputs.

## Run the portable application

1. Use a trusted copy of the Windows x64 ZIP. Compare its SHA-256 digest with the accompanying checksum before extraction.
2. Extract the **whole folder** to a short local path you control. Choose a path without a percent sign for maximum compatibility with native tools. The extracted app takes about 2.96 GB. Allow extra space for the ZIP, working files and exports. Video, OCR and long recordings can need several additional gigabytes.
3. Open **Universal Converter.exe** inside the extracted folder. You can also drop files on the launcher. No system Python, separate Office installation or account is needed with the full build.
4. Drop files onto **Convert**, select a row and choose an output by task or extension. Check the settings and destination. Select **Convert**. The default is a new `Converted` folder beside each original. Name collisions produce numbered files.
5. Press **F1** for offline help. In **Engines & models**, check which codecs and packs are available on this computer. Optional model installation uses the network only when requested.

The build targets a modern 64-bit Windows PC with .NET Framework 4.x, a CPU supported by the included native libraries and standard Windows fonts. Hardware acceleration depends on the GPU and driver. CPU conversion is available. The default build is unsigned. Verify where a copy came from before opening it. Checksums alone do not establish the publisher's identity.

### Check a download in PowerShell

Run in the folder containing the ZIP and its `.sha256` file. This checks for a mismatch. Windows Explorer can extract a matching archive.

```powershell
$file = 'UniversalConverter-win64-1.0.0.zip'
$expected = ((Get-Content -LiteralPath "$file.sha256" -Raw) -split '\s+')[0]
if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $expected) { throw 'Checksum mismatch' }
```

## Choose the operation that fits the file

| I need to… | Start with |
| --- | --- |
| Keep page appearance | Office PDF, Office page images, or a PDF page operation |
| Edit paragraphs | Document reflow, or OCR if a scan has no selectable text |
| Keep worksheet formulas | Office export or the preserve-sheets operation. A CSV stores one table of values |
| Keep an original audio stream | Remux if supported, or copy compatible audio during a video conversion |
| Review speech against slides | Lecture to editable JSON, then Transcripts or an HTML timeline |
| Create an audiobook | Narrate to M4B with chapter markers |
| Repeat a conversion | Saved presets, History, or the command line |

Recognition may mishear words or misread numbers. Page layout, macros, annotations, colors, data types and metadata can change. Use the operation notes and review valuable outputs. Keep originals. A validated export passed its structural checks, which cannot guarantee perfect fidelity.

## Local data and maintenance

The app processes files locally. It stores settings and optional job history, including file paths, under `%LOCALAPPDATA%\UniversalConverter` by default. Previews are local. You can disable history and clear recorded jobs separately. Recognition hints and pronunciation dictionaries are excluded from saved job specifications. Exported transcripts, images and metadata can contain private material. Review before sharing.

Use a trusted local destination. Conversion workers and resource limits reduce the impact of damaged or hostile data, but workers still run as your Windows user. Do not run the converter as administrator. Keep native libraries current and isolate high-risk files in a separate environment. The app does not unlock protected content.

To update, close the app and extract a new trusted build into a fresh folder. To remove the app, close it and remove its folder after moving out any exports. The **Data folder** button in Preferences locates settings and managed models. Keep that folder if you want to reuse them. Shared caches and separately installed tools have their own lifecycle.

## More information

- [User guide](docs/USER_GUIDE.md) covers the desktop and troubleshooting.
- [Format guide](docs/FORMATS.md) explains conversions, dependencies and tested examples.
- [Developer guide](docs/DEVELOPER.md) covers command-line use, setup, tests and packaging.
- [Engineering report](docs/ENGINEERING_REPORT.md) explains engine selection, verification and known limitations.
- [Third-party notices](THIRD_PARTY.md) identifies components and the bundled license files.
