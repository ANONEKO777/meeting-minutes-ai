# Third-party components

meeting-minutes-ai is free software under the GNU Affero General Public License, version 3 or later. The text is in `LICENSE`. Source code: https://github.com/ANONEKO777/meeting-minutes-ai

This file lists what others wrote and this app carries. It covers what exists so far. The last section says what is still missing.

## FFmpeg (LGPL-2.1-or-later), inside the app on Windows, macOS and Linux

The `ffmpeg` folder holds `ffmpeg` and `ffprobe`. The app starts them as separate processes to turn audio and video files into WAV.

- Copyright (c) the FFmpeg developers. The license text is in `ffmpeg/LICENSES.txt`.
- Source: https://github.com/FFmpeg/FFmpeg at commit `8dca1586f468bfcbb78ae3ed618af1361d9f140a` (n8.1.3-27-g8dca1586f4), unchanged.
- It is built without `--enable-gpl`, `--enable-nonfree` and `--enable-version3`, and links no external library. It has no video decoder and no encoder other than PCM. `ffmpeg/BUILD.txt` lists the options.
- To build it again, or with your own changes, run `scripts/release/build_tools.py`. The pin is in `installer/tools.json`. You may replace both programs with your own build. Set `MMAI_FFMPEG_DIR` to its folder, or put it in the `ffmpeg` folder.
- The Windows programs also contain parts of the mingw-w64 runtime (permissive licenses, text in `ffmpeg/LICENSES.txt`) and of libgcc (GPL-3.0-or-later with the GCC Runtime Library Exception, which permits this use).

## whisper.cpp (MIT), inside the app on macOS and Linux

`runtimes/whispercpp-b5454-macos-metal`, `runtimes/whispercpp-b5454-linux-vulkan` and `runtimes/whispercpp-b5454-linux-cpu` hold `whisper-cli` and `whisper-server`. The Linux folders also hold the ggml libraries they load.

- Copyright (c) 2023-2026 The ggml authors.
- Source: https://github.com/ggml-org/whisper.cpp at tag `b5454`, commit `d1be6fde11ac6e0407606b4e42fe72d34add8037`, unchanged.
- Every license text is in the `LICENSES.txt` of each folder.

These parts are compiled into the programs:

| Part | License | Copyright |
| --- | --- | --- |
| cpp-httplib (`whisper-server` only) | MIT | 2025 Yuji Hirose |
| JSON for Modern C++ | MIT | 2013-2022 Niels Lohmann, and the authors named in `LICENSES.txt` |
| miniaudio | public domain or MIT-0 | David Reid |
| stb_vorbis | public domain or MIT | 2017 Sean Barrett |
| YaRN rope scaling | MIT | 2023 Jeffrey Quesnelle and Bowen Peng |
| llamafile matrix multiplication | MIT | 2024 Mozilla Foundation |
| Vulkan headers (Linux only) | Apache-2.0 or MIT | The Khronos Group Inc. |

The Linux build uses the shader compiler of the LunarG Vulkan SDK 1.4.304.0. Nothing else of the SDK is in the app. The Vulkan backend loads the system's `libvulkan.so.1`.

## Still to be added

Whoever adds a part to the app adds its notice here.

- **core:** the Python packages in `uv.lock`, the Python 3.11 runtime, and the libraries PyInstaller packs with them. NumPy's Linux wheel brings libgfortran and libquadmath. libquadmath is LGPL with no exception, so its source has to be offered too. opencc-purepy carries dictionaries of OpenCC under Apache-2.0.
- **manager:** each model and runtime the app downloads after install, with its version, license and address. On Windows that includes the official whisper.cpp build.
- **live:** any voice detection model that is packed inside the app.
- **ui:** the packages in `app/package-lock.json` that end up in the page, such as React (MIT) and Lucide (ISC, with a Feather part under MIT), and any font.
- **shell and capture:** the Rust crates in `Cargo.lock`, and the system libraries an AppImage copies from Ubuntu, such as WebKitGTK and GTK. Most of those are LGPL, so their source has to be offered too.
