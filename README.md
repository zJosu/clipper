# Clipper

[![CI](https://github.com/zJosu/clipper/actions/workflows/ci.yml/badge.svg)](https://github.com/zJosu/clipper/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**AI tool that turns long horizontal videos into vertical clips for YouTube Shorts, TikTok and Instagram Reels.**
It transcribes the video, analyses scenes, faces and audio, asks an LLM for the best moments, scores them, reframes to 9:16,
and exports H.264/AAC MP4 with animated subtitles. It works with a local model (Ollama) or the OpenAI API.

*Leer en español: [README.es.md](README.es.md)*

![Clipper: paste a link, get scored moments, 16:9 to 9:16 with captions that follow who speaks](docs/demo.webp)

<sub>[Watch as MP4](docs/demo.mp4). Sample video: ["Duco CEO on Agentic AI: Automating Reconciliations & Killing Spreadsheets"](https://www.youtube.com/watch?v=L2zJ8Mq_t4I) by Financial IT, licensed [CC BY](https://creativecommons.org/licenses/by/3.0/). Cropped to vertical, with captions and graphics added.</sub>


https://github.com/user-attachments/assets/2993c106-02b9-4970-9b98-3a4da35a14b5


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
git clone https://github.com/zJosu/clipper.git && cd clipper
./scripts/install.sh   # Homebrew deps (uv, node, ffmpeg-full, deno, ollama), Python env, fonts and models
./scripts/start.sh     # builds the frontend if needed and opens http://localhost:3000
```

The installer can be re-run safely. About 12 GB of free disk is needed for the models. API docs (OpenAPI): http://127.0.0.1:8000/docs.

## How to use it

1. **Import** a YouTube link, drop a local file or paste several links, then declare your authorisation for the content.
2. **Choose what to analyse**: the whole video by default, or chapters / time ranges (only those parts are downloaded).
3. **Generate clips** and follow the progress per stage in **Queue**.
4. **Review** the proposed moments with their scores, source and transcript; keep the ones you like (**Library** gathers every project).
5. **Edit and export**: split or reorder segments, adjust the crop, zooms, subtitles and on-screen text, preview with FFmpeg, then export MP4 and subtitles.
   In conversations the *Smart* framing pans to whoever is speaking; **Framing → Recompute smart camera** redoes it on existing clips.

[All screens, desktop and mobile](docs/screenshots/README.md)

## Configuration

Copy `.env.example` to `.env` (variables are prefixed `CLIPPER_`): data directory, FFmpeg binaries, Ollama URL, LLM / vision / Whisper models,
concurrency limits. Generation defaults are edited in **Settings**. Ports: `CLIPPER_PORT=8100 WEB_PORT=3100 ./scripts/start.sh`.

**OpenAI instead of Ollama (optional).** Put `OPENAI_API_KEY=sk-...` in `.env` (git-ignored), restart, and choose **Settings → AI provider → OpenAI API**.
Whisper, audio and video stay on your machine; only the transcript and up to 40 small frames per video are sent. If the key fails or runs out of credit the job pauses
with **Retry** / **Continue without AI**.

More detail in [README.es.md](README.es.md) (Spanish).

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
