# Third-party notices

AutoClip Studio uses these separately installed open-source packages. Their licenses remain with their authors:

- PySide6 / Qt for Python — LGPLv3/GPLv3/commercial components
- FFmpeg — LGPL/GPL depending on the downloaded build configuration
- faster-whisper and CTranslate2 — MIT
- yt-dlp — Unlicense
- OpenCV — Apache-2.0
- Requests — Apache-2.0
- keyring — MIT
- platformdirs — MIT
- pywin32 — PSF license
- Deno — MIT, with third-party notices in the bundled license
- Bundled Poppins UI typography under the SIL Open Font License 1.1 (`autoclip_studio/assets/fonts/poppins/OFL.txt`)
- Packaged yt-dlp Windows executable and its embedded dependencies — see the [yt-dlp release and license information](https://github.com/yt-dlp/yt-dlp/blob/master/LICENSE)

The bundled FFmpeg build retains its license and build information. The [Windows build distributor](https://www.gyan.dev/ffmpeg/builds/) provides build details and source references.

The Speech-to-Text integration runs a separately installed Purfview Faster-Whisper-XXL executable through its CLI and retains files supplied with standalone imports. Subtitle Edit and WhisperX were architectural references. Their application source and alignment runtime are absent from the distribution. [Purfview](https://github.com/Purfview/whisper-standalone-win) · [Subtitle Edit](https://github.com/SubtitleEdit/subtitleedit) · [WhisperX](https://github.com/m-bain/whisperX)

Architecture patterns were reviewed from `Anil-matcha/AI-Youtube-Shorts-Generator` (MIT). No source files were copied into this project. The OpenShorts repository was temporarily unavailable and the Rayneth article could not be retrieved during the implementation audit on 2026-11-25.

## OpenReel Video caption quality checks

The native Python caption diagnostics adapt the cue checks from OpenReel Video's `packages/core/src/captions/caption-qc.ts` at commit `b8f00fd2f1aa3b40baaf5730eb34ca7ca1cd396f`. The Python port works with AutoClip's normalized cue model and applies advisory defaults for short-form captions. [Pinned OpenReel source](https://github.com/Augani/openreel-video/blob/b8f00fd2f1aa3b40baaf5730eb34ca7ca1cd396f/packages/core/src/captions/caption-qc.ts)

```text
MIT License

Copyright (c) 2024-2026 Augustus Otu and Contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

