# Universal Converter

Convert files, transcribe recordings and make scanned pages searchable on your Windows PC. You can drop a mix of files into one queue and choose a different output for each.

![Universal Converter with six files queued, including a WAV recording going to MP3 and a CSV table going to Excel](docs/queue.png)

## Run from source

GitHub’s **Download ZIP** contains the source code. For the desktop app you’ll need Windows x64, 64-bit Python 3.12 and PowerShell. Extract the ZIP and open PowerShell in the folder containing `requirements.lock`.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install --only-binary=:all: --require-hashes -r requirements.lock
.\.venv\Scripts\python -m converter gui
```

Try a JPEG first. Select **Add files**, choose PNG as the output and click **Convert**. By default the result goes into a `Converted` folder beside the original. Press **F1** for offline help.

For audio and video, run `.\.venv\Scripts\python scripts\prepare_tools.py --download` and restart the app. **Engines & models** shows which features are available. Conversions run locally. Setup and extra model downloads need an internet connection.

## Build a Windows EXE

The [build guide](docs/DEVELOPER.md#build-a-single-exe) covers the full package with FFmpeg, LibreOffice, OCR and speech models. The EXE unpacks its files on first launch and reuses them on later runs.

## Documentation

- [User guide](docs/USER_GUIDE.md) · settings, batch jobs and troubleshooting
- [Formats](docs/FORMATS.md) · supported directions and limits
- [Developer guide](docs/DEVELOPER.md) · command line, packaging and tests
- [Architecture](docs/ENGINEERING_REPORT.md) · how the app chooses engines and checks results
- [Contributing](CONTRIBUTING.md) · bugs and patches

## License

The original code and documentation are available under the [MIT License](LICENSE). External tools, libraries and models have [their own licenses](THIRD_PARTY.md).
