# PyInstaller: `python -m backend.main` as a folder with one program in it. scripts/release/
# build_app.py runs this. A folder starts faster than a single file, which unpacks itself each time.
import json
import sys
from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
    copy_metadata,
)

root = Path(SPECPATH).parent
icon = version = None

if sys.platform == "win32":
    # What the task manager and the file properties say.
    from PyInstaller.utils.win32 import versioninfo as info

    app = json.loads((root / "app/src-tauri/tauri.conf.json").read_text(encoding="utf-8"))
    numbers = (*map(int, app["version"].split(".")), 0)
    texts = {
        "ProductName": app["productName"],
        "FileDescription": f"{app['productName']} (background service)",
        "ProductVersion": app["version"],
        "FileVersion": app["version"],
    }
    table = info.StringTable("040904B0", [info.StringStruct(*pair) for pair in texts.items()])
    version = info.VSVersionInfo(
        ffi=info.FixedFileInfo(filevers=numbers, prodvers=numbers),
        kids=[
            info.StringFileInfo([table]),
            info.VarFileInfo([info.VarStruct("Translation", [0x409, 1200])]),
        ],
    )
    icon = str(root / "app/src-tauri/icons/icon.ico")

analysis = Analysis(
    [str(root / "backend" / "main.py")],
    pathex=[str(root)],
    binaries=collect_dynamic_libs("onnxruntime"),
    datas=[
        *collect_data_files("backend"),
        *collect_data_files("docx"),
        *collect_data_files("opencc_purepy"),
        *copy_metadata("meeting-minutes-ai"),
    ],
    # The backend imports onnxruntime by name while it runs, and uvicorn picks its parts so.
    hiddenimports=[
        *collect_submodules("backend"),
        *collect_submodules("uvicorn"),
        "onnxruntime",
    ],
    # The last three link libraries under licenses of their own, and nothing here uses them.
    excludes=[
        "httpx",
        "pyright",
        "pytest",
        "ruff",
        "tkinter",
        "onnxruntime.quantization",
        "onnxruntime.tools",
        "onnxruntime.transformers",
        "readline",
        "_dbm",
        "_gdbm",
    ],
)
program = EXE(
    PYZ(analysis.pure),
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="backend",
    console=True,
    upx=False,
    icon=icon,
    version=version,
)
COLLECT(program, analysis.binaries, analysis.datas, name="backend", upx=False)
