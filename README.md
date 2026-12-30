# Clipper

[![CI](https://github.com/zJosu/clipper/actions/workflows/ci.yml/badge.svg)](https://github.com/zJosu/clipper/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**Local-first AI tool that turns long horizontal videos into vertical clips for YouTube Shorts, TikTok and Instagram Reels.**
It transcribes the video, analyses scenes, faces and audio, asks an LLM for the best moments, scores them, reframes to 9:16,
and exports H.264/AAC MP4 with animated subtitles. Everything runs on your Mac; a cloud LLM (OpenAI) is optional.

*Leer en español: [README.es.md](README.es.md)*

![Clipper demo: paste a link, get scored moments, 16:9 to 9:16 with captions, edit and export](docs/demo.webp)

<sub>[Watch as MP4](docs/demo.mp4). Source video: ["Duco CEO on Agentic AI: Automating Reconciliations & Killing Spreadsheets"](https://www.youtube.com/watch?v=L2zJ8Mq_t4I) by Financial IT, licensed [CC BY](https://creativecommons.org/licenses/by/3.0/) (changes: cropped to vertical, captions and graphics added by Clipper).</sub>

## Features

- **Import** a YouTube link (authorised content only), a local file, or a batch of links; pick chapters or time ranges to analyse.
- **Moment selection**: word-level Whisper transcript + scene/motion/face/audio signals + LLM semantic analysis, combined into explainable 0-100 heuristic scores.
- **Smart reframing**: face/saliency-aware 9:16 crop with Kalman smoothing, and a camera that cuts to whoever is speaking (diarisation).
- **Editor**: split/reorder segments, manual framing keyframes, transitions, zoom, subtitle styles, undo, FFmpeg preview.
- **Split screen** with looping filler video, **motion graphics** (keywords + emoji, progress bar, CTA) rendered with HyperFrames.
- **Brand templates** (watermark, intro, outro), publish texts per platform, translations.
- **Rights workflow**: every import records source, licence and your authorisation; no DRM or private-video circumvention.
- **Local or cloud AI**: Ollama (`qwen3.5:9b`) by default; OpenAI API as an opt-in provider. Whisper always runs locally.

## Architecture

```mermaid
flowchart LR
  UI[Next.js UI] -- REST + WebSocket --> API[FastAPI]
  API --> JM[Persistent job queue<br/>SQLite]
  JM --> P[Stage pipeline + artifact cache]
  P --> T[Whisper MLX<br/>subprocess]
  P --> V[Scenes · faces · saliency<br/>speaker detection]
  P --> L[LLM: Ollama / OpenAI<br/>JSON-schema output]
  P --> S[Selection + scoring]
  S --> R[Reframing + subtitles]
  R --> F[FFmpeg render / export]
```

Details in [ARCHITECTURE.md](ARCHITECTURE.md) (Spanish) and [docs/technical-decisions.md](docs/technical-decisions.md).

## Quick start (macOS, Apple Silicon)

```bash
./scripts/install.sh   # Homebrew deps (uv, node, ffmpeg-full, deno, ollama), Python env, models
./scripts/start.sh     # builds the frontend if needed and opens http://localhost:3000
```

API docs (OpenAPI): http://127.0.0.1:8000/docs. About 12 GB free disk is needed for models. Configuration: copy `.env.example` to `.env`.
The full setup guide, troubleshooting table and options (ports, OpenAI provider) are in [README.es.md](README.es.md).

## Development

```bash
./scripts/check.sh         # ruff + pytest (unit) + tsc + eslint + vitest + production build
./scripts/check.sh --all   # also integration tests (real FFmpeg) and slow ones (real Whisper/Ollama)
```

Stack: Python 3.12 (FastAPI, SQLModel, pydantic), Next.js + strict TypeScript + Tailwind + shadcn/ui, FFmpeg, mlx-whisper, OpenCV, sherpa-onnx.

## Responsible use

Clipper only downloads content you declare you are authorised to use, never bypasses DRM, age/region limits or private videos, and stores the
licence and attribution for each clip. Use it with your own videos or Creative Commons / permissioned content. Scores are heuristic estimates, not virality predictions.

Test media: *Tears of Steel* and *Big Buck Bunny* by the Blender Foundation, [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/).

## License

[MIT](LICENSE)
