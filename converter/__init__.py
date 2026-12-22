"""Universal Converter. Local-first file conversion for Windows."""

import os
import sys
from pathlib import Path

__version__ = "1.0.0"


def _add_private_runtime():
    """Let isolated workers find the VC libraries already shipped with Shiboken."""
    if sys.platform != "win32" or not sys.flags.isolated:
        return None
    runtime = Path(__file__).resolve().parents[1] / "runtime"
    if Path(sys.executable).resolve().parent != runtime:
        return None
    directory = runtime / "Lib/site-packages/shiboken6"
    if directory.is_dir() and directory.resolve() == directory:
        return os.add_dll_directory(str(directory))
    return None


# Keep this handle alive for native imports throughout the process lifetime.
_runtime_handle = _add_private_runtime()
