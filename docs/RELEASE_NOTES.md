# AutoClip Studio v1.0.0

AutoClip Studio turns YouTube videos and local recordings into ranked, reframed, captioned clips. Start with Smart Detection for local highlight selection or connect an AI provider for AI-assisted ranking. The Project workspace also accepts optional SRT subtitles and can use YouTube Most Replayed data when available.

- Generate vertical clips with face detection, active-speaker tracking, captions, and audio enhancement.
- Use local Whisper transcription or a supported cloud transcription service.
- Monitor processing in Job Queue and History and review exports in Generated Clips.
- Choose light or dark appearance in Settings.

## Installation

On Windows 11 x64, run `AutoClip-Studio-v1.0.0-Windows-x64-Setup.exe` and open AutoClip Studio from the Start menu. Setup installs for the current user and offers an optional desktop shortcut.

On Apple Silicon macOS 13 or later, open `AutoClip-Studio-v1.0.0-macOS-arm64.dmg` and drag AutoClip Studio to Applications.

Open **Settings ? Dependencies** to install the components you need. Select a Whisper model there for local transcription. On macOS, FFmpeg with libass requires Homebrew's `ffmpeg-full` when a compatible build is unavailable. For AI ranking or cloud transcription, configure the provider in **Settings**. Credentials are stored through Windows Credential Manager or macOS Keychain.

## Hardware and limitations

With compatible drivers and tools, Windows supports NVIDIA CUDA transcription and NVENC encoding. Apple Silicon supports MLX Whisper and VideoToolbox. CPU processing is available. YouTube availability and Most Replayed data depend on the source video and current site behavior. Cloud processing can incur provider charges.

## Candidate signing status

The Windows installer uses no Authenticode certificate. The macOS build uses ad-hoc signing and has no Apple notarization. Both platforms require release installation and security checks before publication.
