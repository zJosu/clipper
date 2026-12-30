# Technical decisions

Why Clipper is built the way it is. Each entry: decision, reason, trade-off.

## 1. Local-first AI (Ollama + MLX Whisper), cloud optional
- **Why**: privacy (videos and transcripts never leave the machine), zero running cost, and it fits a 16 GB MacBook (Whisper large-v3-turbo ≈ 1.6 GB, `qwen3.5:9b` ≈ 7.6 GB).
- **Trade-off**: slower analysis on long videos (4-minute windows). The OpenAI provider is behind the same interface and uses 30-minute windows, so a 1-hour video needs 2 requests instead of 17.

## 2. The LLM never invents timestamps
- The prompt contains numbered transcript segments (`[S12 03:21.4–03:27.9] text`) and keyframe captions; the model answers with **segment IDs** in a JSON-schema constrained output.
- **Why**: free-form timestamps from LLMs are unreliable. IDs make every proposed clip traceable to real transcript words and snap to sentence boundaries.

## 3. Hybrid selection: LLM ratings + measured signals
- `overall = 0.35·interest + 0.25·retention + 0.20·hook + 0.20·visual_quality`, where retention, hook and visual quality blend LLM ratings with measured signals (speech rate, silence ratio, cut pacing, opening loudness/motion, sharpness, exposure, resolution). Terms that were not measured are dropped and weights renormalised.
- **Why**: a pure-LLM ranking is opaque and unstable; measured signals make scores explainable and testable. Scores are presented as heuristic estimates, never as virality predictions.
- Near-duplicate candidates are removed by temporal IoU and lemma Jaccard similarity.

## 4. Stage pipeline with artifact cache and a persistent job queue
- Each stage (audio, transcript, scenes, visual, analysis, selection, render) writes a hashed artifact under `data/cache/<media_key>/`; changing a setting only recomputes the stages that depend on it (e.g. changing the subtitle filter does not re-run Whisper).
- Jobs are stored in SQLite, can be cancelled, resume after a restart, and a job that crashes the app twice is parked for a manual retry (avoids crash loops).
- **Why**: long videos take minutes; recomputation and lost work are the main UX cost.

## 5. Whisper in a subprocess, plus a hallucination filter
- Subprocess: cancellable, memory is returned to the OS when it ends.
- Whisper invents text on silence and music ("Thank you.", credits lines, stray symbols). `no_speech_prob` turned out to be useless with large-v3-turbo (measured ~1e-10 on both music and clear dialogue), so `services/hallucination.py` combines weaker signals per segment: decoding evidence (word probabilities, avg logprob, temperature fallback, compression ratio), lexical evidence (known hallucinations, text without letters, wrong script), context (is there confident speech nearby?) and audio evidence (overlap with silences, steady music-like loudness).
- Confident segments are never dropped, so real short utterances survive. The filter was validated over several runs because Whisper is not deterministic. Missing a doubtful phrase is preferred over subtitling text that was never said.

## 6. Shared reframing geometry between backend and frontend
- `services/reframing.py` and `frontend/src/lib/geometry.ts` implement the same crop maths, locked by shared JSON fixtures, so the live editor preview matches the FFmpeg render.
- Smart crop: per-sample (5 Hz) interest centre from faces + motion + spectral saliency, minus static HUD edges; median + 1D Kalman smoothing, dead zone and max velocity to avoid a nervous camera.

## 7. FastAPI + SQLite + WebSockets
- Single-user local app: no need for Postgres or a broker. SQLite in WAL mode gives durable state; WebSockets stream per-stage progress.

## 8. Rights workflow by design
- The import step requires an authorisation declaration, records licence/author/source, and generates an editable attribution per clip that must be reviewed before export. Licences that cannot be verified are flagged rather than assumed.

## 9. Title and credits cards are filtered out before ranking
- A first demo run on a film proposed a clip that contained the title card. Root cause: the LLM only sees the transcript and keyframe captions, and nothing in the selection stage looked at what the frame actually was; the 9:16 crop of a 16:9 title then cut the lettering.
- Fix (`services/selection.py::card_fraction`): a sample is a "card" if it is dark, static, nearly colourless and has no face. Candidates with more than 10 % card samples are dropped before scoring and counted in the log (`dropped_title_cards`). Unit tests cover the detector, dark footage that is not a card (motion or faces), and the end-to-end drop.
- Trade-off: a deliberately dark, still, colourless scene would be skipped too. Better than shipping a clip with cut-off text.
