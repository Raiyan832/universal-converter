# Contributing

For a bug report, include the input and output formats, what you expected, what happened and how to reproduce it. Mention your Windows version and the engine listed under **Engines & models**. A short example with invented data is ideal. Keep private files, transcripts, local paths and unedited logs out of public issues.

For a patch, start with the [developer setup](docs/DEVELOPER.md#source-setup-and-build). Keep the change focused. For a new conversion route, generate a small sample and open the result with an independent reader. Document any loss of formatting, precision or metadata in the [format guide](docs/FORMATS.md).

From the project folder, run the checks relevant to your change. For example, after changing the source exporter run

```powershell
.\.venv\Scripts\python -m pytest -q tests/test_continuity.py
```

Include the results in your pull request and mention any skipped checks. Keep downloaded engines, model weights and build outputs out of Git.
