# Third-Party Notices

This repository (`Intelligent Video Composer`) is licensed under the Apache License, Version 2.0 (see `LICENSE`).

Below are the third-party fonts bundled in this repository and the third-party runtimes, system tools, and Python packages installed when building the container images (`composer_app/Dockerfile` and `composer_template/Dockerfile`). Each licence below was verified directly from its official upstream licence file.

---

## 1. Bundled Fonts (`composer_template/fonts/`)

| Component | Version | Licence | Copyright & Official Source |
|---|---|---|---|
| **Inter** (`Inter-Variable.ttf`) | 4.001 | **SIL Open Font License 1.1 (`OFL-1.1`)** | `Copyright (c) 2016 The Inter Project Authors` — full licence text beside the font in `composer_template/fonts/Inter-OFL.txt` (`https://github.com/rsms/inter/blob/master/LICENSE.txt`) |
| **Sora** (`Sora-Variable.ttf`) | 2.000 | **SIL Open Font License 1.1 (`OFL-1.1`)** | `Copyright 2019 The Sora Project Authors` — full licence text beside the font in `composer_template/fonts/Sora-OFL.txt` (`https://github.com/google/fonts/blob/main/ofl/sora/OFL.txt`) |

---

## 2. Tools, Runtimes & Libraries Installed at Container Build Time

None of the components below are copied into this source repository; they are fetched from official Debian, NodeSource, PyPI, and Hugging Face repositories when building the container images.

| Component | Installed By | Licence | Copyright & Official Source |
|---|---|---|---|
| **Python 3.12** (`python:3.12-slim`) | `composer_app/Dockerfile`, `composer_template/Dockerfile` | **Python Software Foundation License Version 2 (`PSF-2.0`)** | `Copyright (c) 2001-2023 Python Software Foundation; All Rights Reserved` (`https://github.com/python/cpython/blob/3.12/LICENSE`) |
| **FFmpeg** (`ffmpeg` Debian package) | `composer_template/Dockerfile` | **LGPL-2.1-or-later** (upstream core); **GPL-2.0-or-later** when built with `--enable-gpl` / `libx264` as in Debian's `ffmpeg` binary | FFmpeg Project (`https://github.com/FFmpeg/FFmpeg/blob/master/LICENSE.md`). Invoked only as a separate CLI subprocess (`ffmpeg` / `ffprobe`); no FFmpeg code is linked into this repository. Portions of FFmpeg (`libavcodec/jfdctfst.c`, `jfdctint_template.c`, `jrevdct.c`) are based in part on the work of the Independent JPEG Group (IJG). |
| **Chromium** (`chromium` Debian package) | `composer_template/Dockerfile` | **BSD-3-Clause** (plus third-party components in Chromium `CREDITS`) | `Copyright 2015 The Chromium Authors` (`https://github.com/chromium/chromium/blob/main/LICENSE`) |
| **Node.js 22 LTS** (`nodejs`) | `composer_template/Dockerfile` | **MIT License** (plus bundled dependency notices in Node's `LICENSE`) | `Copyright Node.js contributors. All rights reserved.` (`https://github.com/nodejs/node/blob/v22.x/LICENSE`) |
| **Liberation Fonts** (`fonts-liberation` Debian package) | `composer_template/Dockerfile` | **SIL Open Font License 1.1 (`OFL-1.1`)** | `Copyright (c) 2010 Google Corporation` (Reserved Font Names Arimo, Tinos, Cousine); `Copyright (c) 2012 Red Hat, Inc.` (Reserved Font Name Liberation) (`https://github.com/liberationfonts/liberation-fonts/blob/main/LICENSE`) |
| **faster-whisper** (`faster-whisper==1.2.1`) | `composer_template/Dockerfile` | **MIT License** | `Copyright (c) 2023 SYSTRAN` (`https://github.com/SYSTRAN/faster-whisper/blob/master/LICENSE`) |
| **Whisper `small.en` ASR weights** (`Systran/faster-whisper-small.en`, CTranslate2 conversion of `openai/whisper-small.en`) | `composer_template/Dockerfile` | **MIT License** | `Copyright (c) 2022 OpenAI` (`https://github.com/openai/whisper/blob/main/LICENSE`); CTranslate2 conversion card (`https://huggingface.co/Systran/faster-whisper-small.en/blob/main/README.md`) |
| **CTranslate2** (`ctranslate2==4.7.1`) | `composer_template/Dockerfile` | **MIT License** | `Copyright (c) 2018- SYSTRAN; Copyright (c) 2019- The OpenNMT Authors` (`https://github.com/OpenNMT/CTranslate2/blob/master/LICENSE`) |
| **PyAV** (`av==17.0.0`) | `composer_template/Dockerfile` | **BSD-3-Clause** (wheel bundles FFmpeg shared libraries) | `Copyright retained by original committers. All rights reserved.` (`https://github.com/PyAV-Org/PyAV/blob/main/LICENSE.txt`) |
| **NumPy** (`numpy==2.4.2`) | `composer_template/Dockerfile` | **BSD-3-Clause** | `Copyright (c) 2005-2026, NumPy Developers. All rights reserved.` (`https://github.com/numpy/numpy/blob/main/LICENSE.txt`) |
| **Pillow** (`pillow==12.1.0`) | `composer_template/Dockerfile` | **MIT-CMU License** | `Copyright © 1997-2011 by Secret Labs AB; Copyright © 1995-2011 by Fredrik Lundh and contributors; Copyright © 2010 by Jeffrey 'Alex' Clark and contributors` (`https://github.com/python-pillow/Pillow/blob/main/LICENSE`) |
