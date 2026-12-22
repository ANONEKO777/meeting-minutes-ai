# Third-party components

meeting-minutes-ai is free software under the GNU Affero General Public License, version 3 or later. The text is in `LICENSE`. Source code: https://github.com/ANONEKO777/meeting-minutes-ai

This file lists what others wrote and this app carries. The texts of the licenses are in the app's `licenses` folder and beside the programs named below. The source that some of these licenses ask for is in the `_sources.zip` file on the page of each release.

## FFmpeg (LGPL-2.1-or-later), inside the app on Windows, macOS and Linux

The `ffmpeg` folder holds `ffmpeg` and `ffprobe`. The app starts them as separate processes to turn audio and video files into WAV.

- Copyright (c) the FFmpeg developers. The license text is in `ffmpeg/LICENSES.txt`.
- Source: https://github.com/FFmpeg/FFmpeg at commit `8dca1586f468bfcbb78ae3ed618af1361d9f140a` (n8.1.3-27-g8dca1586f4), unchanged.
- It is built without `--enable-gpl`, `--enable-nonfree` and `--enable-version3`, and links no external library. It has no video decoder and no encoder other than PCM. `ffmpeg/BUILD.txt` lists the options.
- To build it again, or with your own changes, run `scripts/release/build_tools.py`. The pin is in `installer/tools.json`. You may replace both programs with your own build. Put them in the app's `ffmpeg` folder, under the same names.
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

## The background service, inside the app on every system

The `backend` folder holds Python 3.11 and the Python packages in `uv.lock`, packed with PyInstaller (GPL-2.0-or-later with an exception that permits this use). `licenses/python-packages.txt` lists every package with its version, license, address and license text. `licenses/python-libraries-licenses.txt` has the texts for the libraries that come with Python, such as OpenSSL.

Some of these parts ask for more than a notice:

- **lxml** (BSD-3-Clause) contains GNU libiconv (LGPL-2.1-or-later). The source of both is in `lxml/` of the source archive.
- **NumPy** (BSD-3-Clause) brings libgfortran (GPL-3.0-or-later with the GCC Runtime Library Exception) and libquadmath (LGPL-2.1-or-later) into the Linux app. The source of both is in `gcc-runtime/` of the source archive.
- **opencc-purepy** (MIT) carries dictionaries of OpenCC under Apache-2.0.
- `backend/engines/nemotron.py` is ported from `nemotron-diarization.cc` of sherpa-onnx (Apache-2.0, Copyright 2026 Xiaomi Corporation and Pingfeng Luo), https://github.com/k2-fsa/sherpa-onnx. It was rewritten in Python with NumPy, and the choice of voices at the end is changed.

These libraries are separate files in the `backend/_internal` folder, except libiconv, which is linked into lxml. You may replace them with your own builds.

## The window, inside the app on every system

- `licenses/web-packages.txt` lists the packages of `app/package-lock.json` that the page contains, with their license texts.
- `licenses/rust-crates.txt` lists the Rust crates of `app/src-tauri/Cargo.lock` that the program contains, with their license texts. A few are under MPL-2.0. They are unchanged, and the list gives the address of their source.

## System libraries, inside the Linux AppImage

The AppImage carries libraries of Ubuntu 22.04, such as WebKitGTK, GTK and GStreamer. Most are under the LGPL. The background service in the AppImage and in the `.deb` also carries a few. The source archive has the Ubuntu source package of each one in `ubuntu/`, and `libraries.json` there tells which file came from which package. The copyright file of a package is inside its source.

## What the app downloads after it is installed

Models, and the programs that run them on an NVIDIA card or on Windows, are not in the installer. The app downloads them after you agree, from the addresses in `backend/manager/registry.json`, which also names the version, the license, the size and the hash of each one.
