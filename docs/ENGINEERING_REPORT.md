# Universal Converter architecture

The desktop and command-line clients share content detection, a conversion catalogue and local workers. The [format guide](FORMATS.md) describes individual routes and the [user guide](USER_GUIDE.md) covers quality settings and recovery.

## Conversion workflow

### Identify content first

The detector combines headers, package directory structure, OLE records, image readers, text sampling and FFprobe stream metadata. For example, a DNG named .jpg still offers camera development, and an IT score named .mod still exposes subsong selection. Raw samples require an explicit byte layout. An engine status page records available readers, writers, language models, installed voices and short hardware encoding trials. The operation catalogue combines those facts with the actual input and a list of implemented, validated mappings. Shared settings reject unknown parameters and invalid combinations. No generic shortcut reports success by renaming bytes.

### Choose a purpose and verify the result

| Component | Role and reason for selection |
| --- | --- |
| CPython 3.12, PySide6 Essentials, SQLite | Native file dialogs, shaped text, keyboard navigation and a local history database. A small set of process and launcher modules contains Windows-specific behavior. |
| FFmpeg, FFprobe, libopenmpt and PyAV | One media graph handles mapping, decode, filters, remux and encode. Native tracker rendering and timed subtitle picture decoding extend that graph. Optional FluidSynth can use an existing SoundFont. The simple MIDI synthesizer is an approximation. |
| Faster Whisper, CTranslate2, Silero VAD, Sherpa ONNX | Local CPU quantization and optional GPU speech inference. Sherpa provides separate speaker and neural narration functions. Model checksums precede use. |
| Tesseract, PDFium, pypdf, ReportLab and fontTools | Page reading, text extraction, vector geometry, text layers, page reconstruction and static XPS glyph outlines have different requirements. Tesseract operates on a rendered view. |
| LibreOffice, Pandoc, Qt text layout and specialized readers | The native Office engine preserves more page structure in tested office documents. Pandoc is used for reflow and markup. Dedicated readers handle formats including legacy Palm text, TCR, HWPX, structured mail and attachments. |
| Pillow, pillow-heif, LibRaw via rawpy, resvg, NumPy and FFmpeg still codecs | Common images, inert SVG, camera development, animation, 16-bit and floating-point paths. Numeric tests compare values because a correct thumbnail can mask loss of precision. |
| openpyxl, Calamine, Arrow, structured text readers and spreadsheet adapters | Separate tables of values from a workbook and from a nested document. Stream large compatible routes. Preserve formulas and formatting only on routes able to represent them. |
| Standard archive libraries, py7zr and the private libarchive build | Repack regular entries, calculate inventories and read additional historical families. The native build enables selected readers. Sensitive names and entry types are checked before writing. |

Every inspection, preview and conversion uses a disposable worker. The Qt event loop owns the queue and receives progress separately. On Windows, Job Objects cap memory and allow cancellation of descendants. Engine commands use explicit argument lists. A temporary candidate is checked before publication with a non-replacing operation. A cross-volume publication can stage an additional copy. Duplicate names acquire numeric suffixes. Input changes detected through size and modification time cause rejection. The test harness additionally compares source digests.

The result verifier is format-aware. It can re-open pages, validate archive checksums, inspect audio and video streams, decode samples, read subtitle timings or compare table counts. For media, the verifier checks container families and requested codecs. Longer outputs use a bounded decode by default. A complete decode can be requested before publication. Damaged-media recovery is an explicit input option with warnings. Full sample comparisons and external read-back belong to the test suite. No structural check guarantees identical meaning.

### Privacy and recovery

History contains file paths and selected options when enabled. Private prompts and pronunciation dictionaries are excluded from the saved job settings. A failed local database opens a session-only alternative and preserves the original file for recovery. Temporary media and recognized content are processed locally. The transcript format can contain recognized private speech and on-screen content. Keep it and any HTML previews private. The editor links audio only from the live conversion session or a recording chosen explicitly by the user.

Controls include local path checks, archive expansion and pixel budgets, isolated Office profiles, macro and active-resource checks, restricted external engine inputs and bounded native workers. Unsupported embedded files are never launched as part of conversion. Mail and PDF attachment packages give extracted entries an inert .data suffix. Data may still be unsafe to open after renaming. Embedded fonts, decoders, legacy binary filters and compressed data remain risks. Keep dependencies current and use an isolated environment for high-risk inputs. A process boundary alone does not restrict all filesystem or network access.

## Testing a build

Follow the [developer guide](DEVELOPER.md) to run the tests, then use `scripts/verify_release.py` on a portable build produced from the same sources. The verifier checks the package manifest, bundled documentation and representative conversions. Record the selected engines and any skipped tests when comparing builds.

## Practical limits

- **Installation.** Only Windows x64 has been exercised. No clean-machine, non-Windows, ARM, screen-reader, printer, multi-monitor or broad driver certification has been completed. Core CPU routes operate without NVIDIA. Local graphics driver and CUDA dependencies can change acceleration availability. Windows sound-device output still requires checking on the intended machine.
- **Format reach.** Individual camera models, vintage word processors, encrypted or rights-managed books, disc menus, professional HDR mastering, unusual codecs and damaged media are not covered universally. The application does not remove DRM. Newer Kindle data, several binary drawing and publisher formats, EPS execution and arbitrary embedded programs are excluded.
- **Quality.** Fonts, positioning, complex tables, unsupported fields, macros, embedded objects, nonstandard formula caches, mathematical notation and high-dynamic-range data can be lost. Keep originals and inspect important output pages, totals, channels and metadata. Confidence is a review aid. Handwriting, overlapping speech, translations, speaker turns and short on-screen messages require independent checks.
- **Resources.** Some adapters need a complete document or decoded page in memory. Long speech stages mono PCM and reads bounded windows near quiet seams. Speaker clustering has a two-hour limit. Use a short temporary path and reserve space for working files, inputs and exports. The [format guide](FORMATS.md) documents size and expansion limits.
- **Distribution.** Checksums confirm integrity against a trusted copy. They do not establish publisher identity. Before distributing a Windows binary, review the terms of each bundled component and provide corresponding source where required. Test the build on a clean PC and plan for signing and updates. See the [notices](../THIRD_PARTY.md).
