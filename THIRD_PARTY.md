# Third-party software and data

The [MIT license](LICENSE) covers the original Universal Converter code and documentation. A Windows build combines separately licensed components. Each component retains its own copyright and terms. No commercial Qt entitlement is claimed. No third-party service, publisher or model author endorses this application.

## Find the records

- In the portable folder, `dependencies.json` lists each Python distribution, version, upstream package page, wheel SHA-256 and license information. Resolve `notice_files` under `runtime/Lib/site-packages` and `additional_notices` at the application root. A wheel's declared license may describe only its Python wrapper.
- `licenses/` includes the [GPLv2](licenses/GPL-2.0.txt), [GPLv3](licenses/GPL-3.0.txt), [LGPLv2.1](licenses/LGPL-2.1.txt), [LGPLv3](licenses/LGPL-3.0.txt) and [Apache 2.0](licenses/Apache-2.0.txt) texts and separate engine and model notices. Preserve all upstream copyright, attribution and warranty texts alongside the files.
- In the source project, [requirements.lock](requirements.lock) identifies the Windows wheels. The build scripts and JSON catalogues under `converter/assets` identify separate downloads and checksums. The development lock is for testing and packaging. Optional engines and models can differ between installations.

## Desktop and interpreter

[CPython 3.12.10](https://www.python.org/downloads/release/python-31210/) includes its license and incorporated software notices in `runtime/LICENSE.txt`. The launchers use the system .NET Framework. Windows speech synthesis, fonts, the Windows runtime and installed hardware drivers remain subject to their providers' terms. The app does not redistribute Windows voices or fonts as separate packs.

The desktop uses dynamically loaded **Qt 6.12.1**, PySide6 Essentials and Shiboken6 under the open-source option. See the [Qt for Python license page](https://doc.qt.io/qtforpython-6/licenses.html), [LGPL guidance](https://www.qt.io/development/open-source-lgpl-obligations), [Qt source](https://download.qt.io/official_releases/qt/6.12/6.12.1/single/) and [bindings source](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/). Qt modules, plugins and bundled dependencies can carry different terms. See the component sources and notices. The commercial reference in the wheel is one of the upstream alternatives.

Users may modify and replace the LGPL libraries and debug those changes, including through reverse engineering as permitted by their licenses. Close the app, make a working copy and place compatible x64 CPython 3.12 bindings, DLLs and plugins in the corresponding folders under `runtime/Lib/site-packages`. Preserve matching interfaces and dependency versions. The launchers do not enforce the original Qt hashes. A changed installation will differ from its original file manifest. Rebuild or verify the changed version separately.

## Media, imaging and archives

| Component | Terms and source information |
| --- | --- |
| FFmpeg and FFprobe | The [Gyan 9.0.2 full build](https://github.com/GyanD/codexffmpeg/releases/tag/9.0.2) reports GPLv3. See `licenses/FFmpeg-LICENSE.txt` and `licenses/FFmpeg-README.txt` for its configuration and [source revision](https://github.com/FFmpeg/FFmpeg/commit/946fcce07b). Review [FFmpeg's guidance](https://ffmpeg.org/legal.html) and every enabled library. |
| PyAV | [PyAV 19.1.0](https://pypi.org/project/av/19.1.0/) includes a second set of FFmpeg DLLs in `av.libs` used by the speech stack. The packaged avcodec reports FFmpeg 9.1 under LGPL version 3 or later. See the [PyAV project](https://github.com/PyAV-Org/PyAV) and [FFmpeg sources](https://ffmpeg.org/download.html). |
| Pillow, HEIF, camera RAW and SVG | Keep the wheel licenses. **pillow-heif 1.9.0 declares its binary wheels GPLv2** in `pillow_heif-1.9.0.dist-info/licenses/LICENSES_bundled.txt`. This includes [libheif](https://github.com/strukturag/libheif), [libde265](https://github.com/strukturag/libde265), [x265 4.3](https://github.com/Multicorewareinc/x265/tree/4.3) and runtime notices. The wrapper metadata alone omits this distinction. rawpy includes `LICENSE.LibRaw`. resvg-py includes its MIT text. |
| Fixed-page documents | [fontTools 4.69.1](https://github.com/fonttools/fonttools/tree/4.69.1) reads glyph outlines and path geometry. Its wheel includes the MIT license. Embedded document fonts remain inside the conversion process. No standalone fonts are distributed with the XPS reader. |
| Archives | py7zr, pybcj, pyppmd, multivolumefile and inflate64 include LGPL notices. The optional private reader uses [libarchive 3.8.11](https://github.com/libarchive/libarchive/releases/tag/v3.8.11) and [zlib 1.4](https://zlib.net/). Keep `tools/libarchive/COPYING.txt`, `ZLIB.txt` and `build.json`. Recipe uc1 adds one change to check a stored RAR4 member's CRC before the sequential reader reaches EOF. The exact change, compiler options and pinned inputs are in `scripts/prepare_archive.py` in the source project. |

## Documents and structured data

[LibreOffice](https://www.libreoffice.org/about-us/licenses/) 26.8.3.1 is based on MPL 2.0 with additional components under their own terms. The private Office tree omits the bundled extension directory. Keep `tools/LibreOffice/LICENSE.html`, `license.txt`, `NOTICE`, `CREDITS.fodt` and the component notices. See [LibreOffice source code](https://www.libreoffice.org/download/source-code/). The program starts the Office engine in a separate process using a private profile.

[Pandoc 3.9](https://github.com/jgm/pandoc/releases/tag/3.9) is a separate executable supplied by pypandoc-binary. Read `pypandoc/files/COPYRIGHT.txt` for GPL version 2 or later and the exceptions. The Python package's MIT field does not cover the executable.

PDFium, pypdfium2, pypdf, pdfplumber, pdfminer.six, ReportLab, Apache Arrow, the spreadsheet packages, XML parsers and their dependencies carry additional terms. Consult each distribution's index, including pypdfium2's `BUILD_LICENSES`, PyArrow's notices, and the `LICENCE` files for openpyxl and et-xmlfile.

## Speech, language and recognition

| Component | Origin and applicable notices |
| --- | --- |
| Transcription | [Whisper](https://github.com/openai/whisper), [faster-whisper](https://github.com/SYSTRAN/faster-whisper) and [CTranslate2](https://github.com/OpenNMT/CTranslate2) use MIT notices. The full build uses [the multilingual Base conversion](https://huggingface.co/Systran/faster-whisper-base/tree/ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66). See [Whisper](licenses/Whisper.txt), [CTranslate2](licenses/CTranslate2.txt), [Silero VAD](licenses/Silero-VAD.txt) and [the Tokenizers license](https://github.com/huggingface/tokenizers/blob/v0.23.3/LICENSE). |
| Native runtimes | Keep ONNX Runtime and dependency notices. The CTranslate2 wheel also includes Intel OpenMP and an NVIDIA cuDNN 9.10.2.21 DLL. Review the [NVIDIA SDK terms for 9.10.2](https://docs.nvidia.com/deeplearning/cudnn/backend/v9.10.2/reference/eula.html) and runtime notices independently. A compatible local driver and libraries are needed for optional CUDA inference. |
| OCR | [Tesseract](https://github.com/tesseract-ocr/tesseract) with [tesserocr](https://pypi.org/project/tesserocr/2.13.0/). The wheel has multiple component notices for Leptonica and related software. Language and orientation data come from [tessdata_fast](https://github.com/tesseract-ocr/tessdata_fast/tree/87416418657359cb625c412a48b6e1d6d41c29bd) under [Apache 2.0](licenses/tessdata_fast.txt). |
| Speakers | [Sherpa-ONNX](https://github.com/k2-fsa/sherpa-onnx) uses a [pyannote segmentation model](https://huggingface.co/pyannote/segmentation-3.0) and a [3D-Speaker](https://github.com/modelscope/3D-Speaker) embedding model. See [runtime](licenses/sherpa-onnx.txt), [segmentation](licenses/speaker-segmentation.txt) and [3D-Speaker](licenses/3D-Speaker.txt) notices. Review the model cards and source data terms separately. |
| Narration | [Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M) has [Apache-licensed weights](licenses/Kokoro.txt). The multilingual pack from the [Sherpa release](https://github.com/k2-fsa/sherpa-onnx/releases/tag/tts-models) also includes voice vectors, pronunciation resources, dictionaries, transducers and [eSpeak NG data](https://github.com/espeak-ng/espeak-ng). Preserve its LICENSE and README, review the [eSpeak NG GPL terms](https://github.com/espeak-ng/espeak-ng/blob/master/COPYING) and check each resource before further distribution. |

## Before sharing a build

Building an EXE or a portable ZIP does not establish the right to redistribute its contents. The source project includes the application code and build recipes. It does not include complete corresponding source for every third-party binary. Upstream links are provenance references. For a public or commercial release, obtain the exact corresponding sources, modifications, configuration, tools and dependency notices required for that distribution. Arrange compliant source access, preserve replacement and debugging rights, and review license compatibility, model and dataset terms, Microsoft and other runtime permissions and codec patent issues in the relevant jurisdictions. In particular, review the HEIF wheel, bundled multimedia libraries, accelerator runtimes and voice data. Substitute, rebuild or omit components whose terms cannot be satisfied. Optional user-installed software and downloaded models have their own terms.
