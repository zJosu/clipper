# ClipStudio AI (proyecto Clipper) — Arquitectura

Aplicación web **local** que convierte vídeos horizontales (YouTube autorizado o archivo local) en clips verticales
para Shorts / TikTok / Reels. Todo se ejecuta en el Mac (Apple Silicon): sin APIs de pago.

## 1. Entorno inspeccionado (2026-12-06)

| Componente | Estado | Decisión |
|---|---|---|
| macOS 26.6 · Apple M5 · 16 GB RAM · 629 GB libres | OK | Concurrencia limitada (1 job pesado, 2 procesos FFmpeg) |
| Python del sistema 3.15 | Demasiado nuevo para numba/llvmlite | **uv** con **Python 3.12** fijado para el backend |
| Node 26 / npm 11 | OK | Next.js 16 (App Router), Tailwind v4, shadcn/ui |
| FFmpeg 9.1 (Homebrew `ffmpeg`) | Sin libass, sin drawtext | Se instala **`ffmpeg-full`** (keg-only, con libass). `FFMPEG_BIN` lo prefiere si existe |
| VideoToolbox (`h264_videotoolbox`) | Disponible | Codificador por defecto; fallback `libx264` |
| yt-dlp 2026.x | OK | Usado como librería Python dentro del venv (versión fijada) |
| Ollama | No instalado → instalado vía brew | LLM local de texto + modelo de visión opcional |

## 2. Estructura del repositorio

```
Clipper/
├── ARCHITECTURE.md · PROGRESS.md · README.md · .env.example
├── scripts/            install.sh · dev.sh · start.sh · fetch_test_media.sh · check.sh
├── backend/            FastAPI (Python 3.12, uv)
│   ├── pyproject.toml
│   ├── assets/fonts/   Fuentes OFL (Inter, Montserrat, Bebas Neue…) compartidas con el frontend
│   ├── app/
│   │   ├── main.py             create_app(), lifespan (DB, recuperación de jobs, worker)
│   │   ├── config.py           Settings (pydantic-settings, prefijo CLIPPER_)
│   │   ├── logging_setup.py    Logging estructurado JSON (stdlib)
│   │   ├── db.py               Motor SQLite (SQLModel), WAL, sesiones
│   │   ├── models/             Tablas SQLModel (Project, Job, Clip, AppSetting)
│   │   ├── schemas/            Contratos Pydantic: API + E/S de cada etapa del pipeline
│   │   ├── core/               errors · ffmpeg (runner con progreso/cancelación) · paths · cache · capabilities · events
│   │   ├── services/           Un servicio por responsabilidad (ver §4)
│   │   ├── pipeline/           Definición de etapas y orquestador
│   │   └── api/                Routers REST + WebSocket
│   └── tests/ unit/ · integration/
├── frontend/           Next.js + TypeScript estricto + Tailwind + shadcn/ui + lucide-react
└── data/               (ignorado por git) clipper.db, media, cache, exports, tmp
```

## 3. Almacenamiento (`CLIPPER_DATA_DIR`, por defecto `./data`)

```
data/
├── clipper.db                         SQLite (WAL)
├── uploads/<upload_id>/<filename>     Subidas locales en curso / completadas
├── media/<project_id>/source.<ext>    Vídeo importado (máxima calidad disponible)
├── media/<project_id>/thumbnail.jpg   Miniatura de la fuente
├── cache/<media_key>/                 Artefactos reutilizables (clave = hash de identidad del medio)
│   ├── audio_16k.wav                  Audio mono 16 kHz para ASR/análisis
│   ├── whisper_raw.<hash(model+lang)>.json   Salida cruda de Whisper (cambiar el filtro no re-transcribe)
│   ├── transcript.<hash>.json
│   ├── scenes.<hash>.json · visual.<hash>.json · audio_signals.<hash>.json · waveform.<hash>.json
│   ├── keyframes_<ancho>q<calidad>/ · vision_captions.<hash>.json   (p. ej. keyframes_384q5/)
│   └── analysis.<hash>.json   Candidatos: instrucciones, ajustes (incl. idioma de salida), modelo LLM y
│                              huella de contenido de transcripción/captions
├── projects/<project_id>/clips/<clip_id>/ preview.mp4 · thumb.jpg · subs.ass · subs.srt
├── exports/<project_id>/<slug>__<clip_id>.mp4 (+ .srt, .ass, .attribution.txt, .json)
└── tmp/<job_id>/                      Temporales por job; se borran al terminar/cancelar
```

`media_key` = `yt-<video_id>` para YouTube o `sha256(primeros 8 MB + últimos 1 MB + tamaño)` para locales. Así se evita
repetir descargas, transcripciones y análisis aunque se cree otro proyecto del mismo vídeo.

Cada artefacto de caché incluye un campo `version` y los parámetros que lo generaron; si no coinciden se recalcula.
Las escrituras son atómicas (`*.tmp` + `os.replace`).

## 4. Servicios del backend

| Servicio | Módulo | Responsabilidad |
|---|---|---|
| MetadataExtractor | `services/metadata.py` | yt-dlp `extract_info(download=False)` / ffprobe → `SourceMetadata` |
| RightsService | `services/rights.py` | Evalúa licencia y requisitos de autorización → `RightsAssessment`; genera atribución |
| VideoImporter | `services/importer.py` | Descarga autorizada (yt-dlp, progreso real por bytes) o copia de archivo local; comprobación de espacio |
| AudioExtractor | `services/audio.py` | WAV 16 kHz mono, señales de audio (RMS, picos, silencios), forma de onda |
| TranscriptionService | `services/transcription.py` | mlx-whisper en **subproceso** (cancelable, memoria aislada), timestamps por palabra |
| HallucinationFilter | `services/hallucination.py` | Descarta segmentos inventados por Whisper (créditos, «Thank you.», música) combinando confianza de decodificación, frases típicas, escritura, contexto y audio |
| SceneDetectionService | `services/scenes.py` | PySceneDetect (ContentDetector) sobre proxy de baja resolución |
| VisualAnalysisService | `services/visual.py` | OpenCV: movimiento, nitidez, brillo, color, caras, saliencia, centroides de interés (para Smart Crop) |
| VisionCaptionService | `services/vision.py` | (opcional) describe keyframes con un VLM de Ollama para vídeos sin diálogo |
| LLMClient | `services/llm.py` | Cliente HTTP Ollama (`/api/chat`, `format` = JSON Schema), detección de modelos |
| SemanticAnalysisService | `services/semantic.py` | Ventanas de transcripción + pistas visuales → candidatos con puntuaciones del LLM |
| ClipSelectionService | `services/selection.py` | Fusión, ajuste de límites a frases/escenas, deduplicado, puntuación final, top-N |
| ReframingService | `services/reframing.py` | Center / Smart / Manual / Fit / Split → `ReframePlan` con pista de recorte suavizada |
| SubtitleService | `services/subtitles.py` | Agrupación en cues, presets, ASS (karaoke/resaltado), SRT, traducción vía LLM |
| RenderingService | `services/rendering.py` | Construye el filtergraph FFmpeg (una sola función para preview y export) |
| ExportService | `services/export.py` | Render final MP4 H.264/AAC + sidecars + atribución; lotes |
| JobManager | `services/jobs.py` | Cola persistente, concurrencia, progreso, cancelación, recuperación tras reinicio (máx. 2 reanudaciones automáticas seguidas tras una caída) |

Regla: los servicios no conocen FastAPI ni la base de datos (salvo JobManager). Reciben/devuelven modelos de
`app/schemas` y rutas de archivo. El pipeline los orquesta.

## 5. Pipeline por etapas

Cada etapa implementa `Stage` (`pipeline/base.py`): `key`, `label`, `async run(ctx: PipelineContext) -> None`.
Lee entradas de `ctx` (rutas y modelos cargados de caché) y escribe sus salidas en la caché + `ctx`.
Las etapas informan progreso real con `ctx.progress(fraction, message)` (fracción 0–1 medida en unidades reales:
bytes, `out_time` de FFmpeg, frames de mel de Whisper, frames analizados, ventanas de LLM, clips renderizados).

| # | key | Etiqueta UI | Entrada → Salida |
|---|---|---|---|
| 1 | `metadata` | Fetching metadata | URL/archivo → `SourceMetadata`, `RightsAssessment` (bloquea si no hay autorización registrada) |
| 2 | `import` | Importing video | → `media/<id>/source.*`, `MediaInfo` (ffprobe) |
| 3 | `audio` | Extracting audio | → `audio_16k.wav`, `AudioSignals`, `Waveform` (omite si no hay pista de audio) |
| 4 | `transcribe` | Transcribing | → `Transcript` (omite si no hay audio; vídeo sin diálogo = transcripción vacía, no error) |
| 5 | `scenes` | Detecting scenes | → `SceneList`, `VisualSignals` (una pasada sobre proxy 320 px) |
| 6 | `analyze` | Analyzing content | → `list[ClipCandidate]` (LLM + candidatos audiovisuales) |
| 7 | `select` | Selecting clips | → `list[ClipProposal]` persistidos como `Clip` + `ReframePlan` inicial |
| 8 | `previews` | Rendering previews | → preview 540×960 (o proporcional) + miniatura por clip, render FFmpeg real |

Progreso global mostrado = (etapas completadas + fracción de la actual) / nº de etapas. Nunca valores simulados.

**Cancelación:** `JobManager.cancel(job_id)` marca `cancel_requested`, cancela la tarea asyncio y mata el grupo de
procesos hijos (FFmpeg, subproceso Whisper, descarga). Los temporales del job se eliminan.

**Reinicio de la app:** al arrancar, los jobs `running` pasan a `interrupted`. Si `CLIPPER_AUTO_RESUME=true` se
vuelven a encolar; como cada etapa comprueba su caché primero, se reanuda desde la primera etapa sin completar.

**Errores recuperables:** p. ej. modelo LLM no instalado → la etapa `analyze` falla con `code=llm_unavailable` y
`recoverable=true`; la UI ofrece *Retry* (tras instalar el modelo) o *Continue without LLM* (selección basada solo
en señales audiovisuales, marcada explícitamente como `selection_mode="signals_only"` en cada clip).

## 6. Motor de IA

1. **Línea temporal unificada.** Se construye un documento de texto por ventana (≈ 4 min, solape 30 s) con:
   segmentos de transcripción numerados `[S12 03:21.4–03:27.9] texto`, cortes de escena, picos de audio/movimiento
   y, si hay VLM, descripciones de keyframes `[V7 03:40] persecución en coche, explosión`.
2. **LLM (Ollama, JSON Schema).** Para cada ventana devuelve momentos referenciando **IDs de segmento/keyframe**
   (nunca timestamps libres → sin alucinaciones de tiempo), con título, descripción, justificación, categoría,
   `interest`, `hook`, `standalone`, `matches_instructions` (0–100). Las instrucciones del usuario se inyectan como
   criterio prioritario, y también como filtro negativo (p. ej. “ignora promociones”).
3. **Candidatos audiovisuales.** Para material sin diálogo: ventanas centradas en picos combinados de movimiento,
   densidad de cortes, sonoridad y saliencia (y captions VLM si existen). Puntuados sin LLM.
4. **Selección (`ClipSelectionService`).**
   - Ajuste de límites: inicio en comienzo de frase (palabra tras pausa/puntuación), fin tras puntuación final o
     pausa ≥ 300 ms; si no hay diálogo, se ajusta al corte de escena más próximo. Respeta min/max.
   - Puntuaciones (heurísticas, 0–100): `interest` (LLM), `hook` (LLM + energía de los 3 primeros s + forma de la
     primera frase), `retention` (autonomía del fragmento, ritmo de habla, silencios, cortes por minuto),
     `visual_quality` (nitidez, exposición, movimiento, resolución) y `overall` ponderado
     (0.35·interest + 0.25·retention + 0.2·hook + 0.2·visual; con instrucciones, se mezcla `matches_instructions`).
   - Deduplicado: IoU temporal > 0.35 o similitud de texto (Jaccard de lemas) > 0.6 → se queda el mejor.
   - Filtro por `min_score` y nº de clips (`auto` = según duración y puntuaciones, máx. 12).
   - La UI presenta las puntuaciones como **estimaciones heurísticas**, no garantías de viralidad.

## 7. Reencuadre

Geometría compartida backend/frontend (`services/reframing.py` ⇄ `frontend/src/lib/geometry.ts`), con tests que
fijan los mismos casos en ambos lados para que la vista previa en vivo coincida con FFmpeg.

- **Center:** ventana de recorte centrada con la relación de aspecto destino.
- **Smart:** por muestra (5 Hz) se calcula un centro de interés = combinación de caras (si hay), energía de
  movimiento, mapa de saliencia espectral y penalización de HUD estático (bordes de la UI del juego que no se
  mueven). Suavizado: mediana + filtro de Kalman 1D, zona muerta (5 % del ancho) y velocidad máxima → keyframes.
  En FFmpeg: `crop` con `x` como expresión lineal a trozos de `t` (o `sendcmd` si hay muchos keyframes).
- **Manual:** keyframes definidos en el editor arrastrando el encuadre (posición normalizada 0–1).
- **Fit:** vídeo completo escalado sobre fondo desenfocado (`gblur`) del propio vídeo.
- **Split:** dos regiones (p. ej. facecam/persona arriba y acción abajo), cada una con su recorte, `vstack`.

## 8. Subtítulos

- Whisper con `word_timestamps=True` → palabras con tiempos. Cues de 1–N palabras (preset), sin cruzar pausas
  largas ni puntuación final, duración 0.4–2.5 s.
- **ASS** generado por nosotros (estilos, contorno, sombra, caja, resaltado de palabra activa mediante eventos por
  palabra, mayúsculas, posición vertical en % con márgenes de zona segura). **SRT** para exportación.
- Quemado con el filtro `subtitles` de libass con `fontsdir=backend/assets/fonts` → mismas fuentes que la vista
  previa web (`@font-face` servido por el backend).
- Traducción opcional: LLM local traduce por cue conservando tiempos (resaltado por palabra desactivado en ese caso).
- Presets: *Bold Pop*, *Clean*, *Karaoke Violet*, *Boxed*, *Minimal*. Zonas seguras: el contenido clave evita el
  10 % superior, el 25 % inferior y el 12 % derecho (iconos de TikTok/Reels/Shorts). El editor muestra la guía.

## 9. Render / exportación

Una función `build_render_command(spec: RenderSpec)` produce el comando FFmpeg tanto para preview (540 px de
ancho, `-preset veryfast`/VideoToolbox) como para exportación (720p/1080p/4K). Cadena: `trim` preciso (`-ss` antes
de `-i` + `-ss` fino) → eliminación de silencios opcional (segmentos `trim/atrim` + `concat`) → reencuadre →
escala → subtítulos ASS → volumen → `loudnorm` (I=-14 LUFS, TP=-1.5) → `h264_videotoolbox` (fallback `libx264`)
+ AAC 192 k, `+faststart`, `yuv420p`. Progreso real por `-progress pipe:1`.

## 10. API REST (`/api`, documentada en `/docs` vía OpenAPI)

| Método | Ruta | Descripción |
|---|---|---|
| GET | `/api/system/health` | Estado |
| GET | `/api/system/capabilities` | FFmpeg (codificadores, libass), Ollama (modelos), Whisper, disco |
| GET/PUT | `/api/settings` | Ajustes por defecto de la app |
| POST | `/api/sources/probe` | Metadatos + licencia + evaluación de derechos de una URL |
| POST | `/api/uploads` | Subida de archivo local (streaming a disco) |
| GET/POST | `/api/projects` | Listar / crear proyecto (+ job de pipeline) |
| GET/PATCH/DELETE | `/api/projects/{id}` | Detalle / editar / borrar (y sus archivos) |
| POST | `/api/projects/{id}/reanalyze` | Re-ejecuta `analyze`→`previews` con nuevas instrucciones (reutiliza caché) |
| GET | `/api/projects/{id}/transcript` · `/scenes` · `/waveform` | Artefactos para el editor |
| GET/POST | `/api/projects/{id}/clips` | Listar / crear clip manual por timestamps |
| GET/PATCH/DELETE | `/api/clips/{id}` | Detalle / editar (tiempos, encuadre, subtítulos, estilo, volumen, notas) |
| POST | `/api/clips/{id}/preview` | Re-render de preview (job) |
| POST | `/api/clips/{id}/export` · `/api/exports/batch` | Exportación individual / por lotes (job) |
| GET | `/api/clips/{id}/subtitles.{srt,ass}` | Subtítulos |
| GET | `/api/library/clips` | Biblioteca global (orden/filtrado) |
| GET | `/api/jobs` · `/api/jobs/{id}` | Cola de procesamiento |
| POST | `/api/jobs/{id}/cancel` · `/api/jobs/{id}/retry` · `/api/jobs/{id}/continue` | Control |
| GET | `/api/media/...` | Vídeo fuente (HTTP Range), previews, miniaturas, exportaciones, fuentes |
| WS | `/api/ws` | Eventos en tiempo real |

**WebSocket:** mensajes JSON `{"type": "job.updated", "data": JobRead}`, `project.updated`, `clip.updated`,
`clip.deleted`, `project.deleted`. El frontend invalida su caché de datos al recibirlos; si el socket cae,
reconecta con backoff.

Errores: `{"error": {"code": "video_private", "message": "...", "recoverable": false, "details": {...}}}` con
códigos estables definidos en `core/errors.py` (`invalid_url`, `video_unavailable`, `video_private`,
`download_not_authorized`, `license_unverifiable`, `ffmpeg_failed`, `no_audio_stream`, `transcription_failed`,
`llm_unavailable`, `model_not_installed`, `insufficient_disk_space`, `cancelled`, `interrupted`, `not_found`, …).

## 11. Derechos y seguridad

- Nunca se eluden DRM, restricciones de edad/región, vídeos privados ni controles de descarga: no se pasan
  cookies del navegador ni opciones de bypass a yt-dlp. Si yt-dlp informa de DRM/privado/login → error explícito.
- Se registra: URL, autor, canal, licencia declarada (`Creative Commons Attribution license (reuse allowed)` o
  `Standard YouTube License`), fecha de comprobación y la **base de autorización declarada por el usuario**
  (`own_content`, `explicit_permission`, `creative_commons`, `public_domain`, `other`) con nota libre.
- Licencia estándar o desconocida → la importación exige que el usuario declare que es el titular o tiene permiso.
  CC-BY → también requiere confirmación, con aviso de que una licencia CC subida por un tercero no garantiza que
  posea todos los derechos (música, metraje de terceros, marcas).
- Cada clip lleva una propuesta de atribución editable (título, autor, URL, licencia) que se exporta como
  `.attribution.txt` y se muestra antes de exportar. La exportación requiere marcar el clip como **revisado**
  (revisión humana), con campo para añadir narración/análisis original (notas del creador).

## 12. Concurrencia y recursos (MacBook Air, sin ventilador)

- 1 job de pipeline a la vez; 1 job de render/export a la vez; semáforo global de 2 procesos FFmpeg.
- Los renders de preview de un mismo clip (etapa `previews` del pipeline y jobs PREVIEW) se serializan con un
  candado por clip; los temporales de FFmpeg llevan nombre único. SelectStage sustituye las propuestas en una sola
  transacción al final (cancelar una re-análisis no borra las anteriores).
- Un suscriptor WebSocket que acumula > 1000 eventos se cierra con código 1013; el cliente reconecta y refresca.
- Whisper y LLM nunca simultáneos (semáforo `ml`). Whisper corre en subproceso que se libera al terminar.
- Proxy de análisis 320 px a ≤ 10 fps: nunca se cargan vídeos completos en memoria; se itera frame a frame.
- Comprobación de disco antes de importar (tamaño estimado × 2.5 + 1 GB) y antes de exportar.

## 13. Frontend

Next.js 16 App Router, TypeScript `strict`, Tailwind v4, shadcn/ui, lucide-react, TanStack Query (caché de datos
+ invalidación por WebSocket). Tipos de API generados desde el OpenAPI del backend (`openapi-typescript`).

Rutas: `/` (dashboard + nuevo proyecto), `/projects`, `/projects/[id]` (procesamiento ↔ resultados),
`/projects/[id]/clips/[clipId]` (editor), `/library`, `/queue`, `/settings`.
Tema oscuro por defecto: fondo `#09090b`/`#111113`, superficies `#18181b`, acento violeta `#9775f8` (texto) y
`#7c3aed` (`--primary-solid`, rellenos con texto blanco, contraste 5.7:1). Tema claro con `warning`/`success`/
`muted-foreground` oscurecidos para WCAG AA.

## 14. Fases

1. Importación, metadatos, derechos, reproductor, extracción manual con FFmpeg.
2. Transcripción, escenas, análisis visual/audio, LLM, selección.
3. Previews verticales, galería, exportación.
4. Editor avanzado, Smart Crop/Split, subtítulos completos, traducción.
5. Caché, lotes, pruebas end-to-end con vídeos autorizados, pulido visual.

El estado vivo de cada fase está en `PROGRESS.md`.

## Apéndice A — Interfaces de servicios (contrato entre módulos)

Convenciones: funciones síncronas pesadas se llaman desde el pipeline con `asyncio.to_thread`. Todas aceptan
`token: CancelToken | None` y `progress: ProgressFn` (de `app.core.proc`) cuando la operación es larga, y lanzan
`AppError` con `ErrorCode` apropiado. Rutas como `pathlib.Path`.

```python
# services/metadata.py
def classify_url(url: str) -> SourceType                      # INVALID_URL / UNSUPPORTED_SOURCE
def fetch_metadata(url: str, token=None) -> SourceMetadata     # yt-dlp, sin descarga; mapea privado/eliminado/DRM/login
def probe_media(path: Path, token=None) -> MediaInfo           # ffprobe; INVALID_MEDIA / NO_VIDEO_STREAM
def media_key_for_url(meta: SourceMetadata) -> str             # "yt-<id>" / "<extractor>-<id>"
def media_key_for_file(path: Path) -> str                      # sha256(primeros 8 MB + tamaño)
def local_metadata(path: Path, filename: str, info: MediaInfo) -> SourceMetadata
# services/rights.py
def assess_rights(meta: SourceMetadata) -> RightsAssessment
def validate_confirmation(rights: RightsAssessment, conf: RightsConfirmation) -> None   # RIGHTS_NOT_CONFIRMED / DOWNLOAD_NOT_AUTHORIZED
def build_attribution(meta: SourceMetadata, rights: RightsAssessment) -> Attribution
# services/importer.py
def ensure_disk_space(required_bytes: int, path: Path | None = None) -> None             # INSUFFICIENT_DISK_SPACE
def import_url(url: str, meta: SourceMetadata, dest_dir: Path, token, progress) -> Path  # yt-dlp, máx. calidad, mp4/mkv
def import_local(src: Path, dest_dir: Path, token, progress) -> Path                     # hardlink o copia con progreso
def make_source_thumbnail(media_path: Path, dest: Path, duration: float, thumbnail_url: str | None) -> Path
# core/capabilities.py
def ffmpeg_caps() -> FFmpegCaps            # dataclass(cached): version, has_libass, has_videotoolbox, has_libx264
async def get_capabilities() -> Capabilities

# services/audio.py
def extract_audio(media_path: Path, out_wav: Path, duration: float, token, progress) -> Path   # 16 kHz mono s16
def compute_audio_signals(wav: Path, token=None) -> AudioSignals   # envelope 10 Hz, silencios, picos
def compute_waveform(wav: Path, peaks_per_second: int = 50) -> Waveform
# services/transcription.py
def is_model_available(model: str) -> bool
def transcribe(wav: Path, model: str, language: str | None, token, progress) -> Transcript   # subproceso mlx-whisper

# services/scenes.py
def make_analysis_proxy(media_path: Path, out: Path, width: int, fps: float, duration: float, token, progress) -> Path
def detect_scenes(proxy: Path, token, progress, threshold: float = 27.0, min_scene_s: float = 1.0) -> SceneList
# services/visual.py
def analyze_visual(proxy: Path, token, progress, sample_rate: float = 5.0) -> VisualSignals
# services/vision.py
def select_keyframes(scenes: SceneList, visual: VisualSignals, duration: float, max_frames: int = 40) -> list[float]
def extract_keyframes(media_path: Path, times: list[float], out_dir: Path, token=None) -> list[Path]   # jpg 512 px
async def caption_keyframes(times: list[float], paths: list[Path], llm: LLMClient, model: str, token, progress) -> VisionCaptions

# services/llm.py
class LLMClient:
    def __init__(self, base_url: str, timeout: float) -> None
    async def list_models(self) -> list[str]                  # LLM_UNAVAILABLE si Ollama no responde
    async def ensure_model(self, model: str) -> None          # MODEL_NOT_INSTALLED (recoverable)
    async def chat_json(self, model: str, system: str, user: str, schema: dict, *, images: list[bytes] | None = None,
                        temperature: float = 0.2, token=None) -> dict      # format=schema, think=False, valida/reintenta
    async def chat_text(self, model: str, system: str, user: str, *, temperature: float = 0.3, token=None) -> str
# services/semantic.py
async def analyze_content(*, transcript: Transcript | None, scenes: SceneList | None, visual: VisualSignals | None,
        audio: AudioSignals | None, vision: VisionCaptions | None, duration: float, instructions: str,
        settings: GenerationSettings, llm: LLMClient | None, model: str | None, token, progress) -> AnalysisResult
        # llm=None → selection_mode="signals_only"
def signal_candidates(scenes, visual, audio, vision, duration, settings) -> list[ClipCandidate]
# services/selection.py
def snap_boundaries(start, end, *, transcript, scenes, audio, min_d, max_d, duration) -> tuple[float, float]
def select_clips(analysis: AnalysisResult, *, transcript, scenes, visual, audio, duration: float,
                 settings: GenerationSettings, instructions: str) -> list[ClipProposal]

# services/reframing.py
def crop_size(src_w: int, src_h: int, aspect: AspectRatio, zoom: float = 1.0) -> tuple[int, int]
def plan_reframe(method: ReframeMethod, start: float, end: float, visual: VisualSignals | None,
                 src_w: int, src_h: int, aspect: AspectRatio) -> ReframePlan
def build_video_filter(plan: ReframePlan, src_w: int, src_h: int, out_w: int, out_h: int,
                       clip_duration: float) -> str        # filtergraph: entrada [vin] → salida [vout]
# services/subtitles.py
PRESETS: dict[str, SubtitleStyle]
def build_track(transcript: Transcript, start: float, end: float, style: SubtitleStyle, language: str | None) -> SubtitleTrack
def retime_track(track: SubtitleTrack, keep_segments: list[tuple[float, float]] | None) -> SubtitleTrack
def to_ass(track: SubtitleTrack, style: SubtitleStyle, width: int, height: int) -> str
def to_srt(track: SubtitleTrack) -> str
async def translate_track(track: SubtitleTrack, target_language: str, llm: LLMClient, model: str, token=None) -> SubtitleTrack
# services/rendering.py
def output_size(aspect: AspectRatio, resolution: Resolution) -> tuple[int, int]     # 9:16+1080p → (1080, 1920)
def preview_size(aspect: AspectRatio) -> tuple[int, int]                             # ancho/alto corto 540
def choose_encoder(prefer_hw: bool = True) -> str
def keep_segments_from_silences(silences, start, end, min_silence_s) -> list[tuple[float, float]] | None
def build_render_args(spec: RenderSpec) -> list[str]
def render(spec: RenderSpec, token, progress) -> Path
def spec_hash(spec: RenderSpec) -> str
def make_thumbnail(video: Path, out: Path, t: float = 0.5) -> Path
# services/export.py
@dataclass class ExportInput: clip_id, title, start, end, source (MediaInfo), reframe, subtitle_track, subtitle_style,
    subtitles_enabled, volume, settings: ExportSettings, audio_signals, attribution_text, creator_notes, out_dir, slug
def export_clip(inp: ExportInput, token, progress) -> ExportOutput   # mp4 + srt/ass + attribution.txt + json
```

### A.1 Extensiones implementadas (aditivas y opcionales; verificadas en la integración E2E)

Las firmas de arriba siguen siendo válidas; los servicios reales aceptan además estos parámetros opcionales
y el pipeline los usa:

```python
build_attribution(meta, rights, basis: RightsBasis | None = None, note: str | None = None)
    # el pipeline pasa conf.basis y conf.note (la nota se incluye salvo para own_content); para archivos locales
    # se citan las etiquetas artist/copyright/license del contenedor (MediaInfo.tags)
get_capabilities(*, llm_model=None, vision_model=None, whisper_model=None, vision_enabled=True)
compute_waveform(wav, peaks_per_second=50, token=None)
transcribe(wav, model, language, token=None, progress=noop, *, audio_signals: AudioSignals | None = None,
           raw_cache: Path | None = None)        # caché de la salida cruda; el post-proceso se versiona aparte
hallucination.filter_segments(segments, *, language, duration, audio=None, silences=None) -> FilterResult
detect_scenes(proxy, token=None, progress=noop, threshold=27.0, min_scene_s=1.0, *, duration: float | None = None)
select_keyframes(scenes: SceneList | None, visual: VisualSignals | None, duration, max_frames=40)
extract_keyframe_pairs(media_path, times, out_dir, token=None) -> list[tuple[float, Path]]  # alinea t ↔ ruta
LLMClient(base_url=None, timeout=None, *, num_ctx=16384, transport=None); list_models(token=None); ensure_model(model, token=None)
LLMClient.preload(model, token=None) -> float; loaded_models(token=None) -> list[str]; unload(model, token=None) -> bool
    # keep_alive = CLIPPER_LLM_KEEP_ALIVE (15m) en todas las peticiones; unload antes de Whisper (memoria)
caption_keyframes(times, paths, llm, model, token=None, progress=noop, *, skip_duplicates=True)
vision.KEYFRAME_DIR = "keyframes_<KEYFRAME_WIDTH>q<KEYFRAME_JPEG_Q>"   # el formato forma parte de la caché
signal_candidates(..., *, max_candidates=None, language=None)   # títulos localizados en/es/fr/de/it/pt
snap_boundaries(..., words: WordIndex | None = None)
clips.translate_clip_subtitles(clip_id, ml_lock, token=None) -> bool
    # traducción de subtítulos fuera de las peticiones HTTP: tarea en segundo plano tras PATCH y paso previo
    # del job PREVIEW (clips manuales); nunca se espera a ml_lock dentro de un handler
select_clips(..., source_height: int | None = None)                         # el pipeline pasa media_info.height
to_ass(track, style, width, height, fonts_dir=None)
translate_track(track, target_language, llm, model, token=None)   # llm: cualquier objeto con chat_json
ExportInput(..., project_id, description, hashtags, scores, source_title/url/author, license_label,
            rights_basis, prefer_hw_encoder)  →  export_clip(...) -> ExportOutput (definido en services/export.py)
```

Decisiones de integración:
- `semantic.moments_schema(min_moments)`: sin instrucciones del usuario se exige ≥ 1 momento por ventana
  (`minItems`), porque el modelo devolvía a veces `[]` en contenido tranquilo o sin diálogo.
- Diálogo escaso (< 10 palabras/min, típico de alucinaciones de Whisper sobre música) con captions disponibles →
  el prompt se plantea como vídeo visual.
- Nº de keyframes descritos por el VLM = `clips.vision_frame_budget(duration, transcript)`: 1 cada 8 s sin
  diálogo / diálogo escaso, 1 cada 30 s con diálogo denso (≥ 60 palabras/min), entre 6 y 40.

### A.2 Módulos v2 (ARCHITECTURE §16)

```python
# services/timeline.py (⇄ frontend lib/timeline.ts)
r3, bounds, offsets, total_duration, cut_points, out_to_src, locate_src, src_to_out
remap_point, remap_interval, remap_keyframes, remap_reframe, remap_cues, remap_track, remap_overlays, remap_zooms
remap_all(old_segments, new_segments, reframe, track, overlays, zooms) -> Remapped(reframe, track, overlays, zooms)
segments_from_silences(clip_start, clip_end, silences, min_silence_s) -> list[ClipSegment]
validate_segments(segments, work_duration) -> list[ClipSegment]          # VALIDATION
work_to_original(t, ranges); original_ranges(start, end, ranges)
# services/zoom.py (⇄ lib/zoom.ts): smoothstep, envelope, zoom_at, visible_window, build_zoom_filter(zooms, fps, punches)
# services/rendering.py: plan_render(spec) -> RenderPlan (frame grid, intro/outro), output_duration (con bumpers),
#   render_segments, render_zooms, brand_fields, probe_bumper, watermark_box
# services/subtitles.py: compose_ass / to_ass(track, style, overlays, W, H) (o forma v1 + overlays=),
#   build_track_for_segments(transcript, segments, style, language), shift_track, layout_overlay, OVERLAY_PRESETS
# services/export.py: ExportInput(+ segments, overlays, zooms, watermark, intro, outro, asset_paths, source_ranges)
# services/source_ranges.py: normalize_ranges, range_media_key, build_maps, work_to_orig, orig_to_work,
#   boundary_work_times, crosses_boundary, clamp_to_piece, piece_bounds, split_scenes_at(scenes, cuts)
# services/importer.py: import_url_ranges / import_local_ranges(…) -> (Path, list[SourceRangeMap]), saved_range_maps
# services/storyboard.py: build_storyboard(url=|path=, count, media_key=, duration=) -> Storyboard
# services/autoedit.py: generate_hooks(items, language, llm, model, token) -> {clip_id: text},
#   suggest_hook, suggest_zooms(segments, words, audio, visual, *, reframe, src_w, src_h, aspect, hook_line),
#   build_hook_overlay(text, clip_duration=, duration=, style=, animation=, origin=)
# services/publish.py: generate_publish_texts(...), generate_for_clip, PublishTextsRunner (job publish_texts)
# services/templates.py: CRUD, apply_template(template, clip, project, *, template_id, signals, hook_text),
#   template_for_new_clips(session, template_id), respect_automation_settings(clip, settings),
#   replan_reframe(method, segments, visual, info, aspect, zoom), brand_assets_for(session, template_id)
# services/clips.py: clip_segments, set_clip_segments, clip_overlays, clip_zooms, clip_output_duration,
#   build_clip_track(transcript, segments, style), clip_brand(clip, include_bumpers=), build_render_spec (v2)
# services/batch.py: create_batch(body, session, jobs) -> BatchProjectResult
# services/jobs.py: register_job_handler(kind, runner); carril "ai" (publish_texts)
```

## Apéndice B — Detalle de endpoints (contrato backend ⇄ frontend)

Todas las respuestas usan los modelos de `backend/app/schemas/api.py`. Errores: `ErrorResponse`. Las URLs de medios
devueltas en los modelos (`thumbnail_url`, `preview_url`, `source_video_url`, `export_url`) son **rutas absolutas
del backend** (`/api/media/...`); el frontend les antepone `NEXT_PUBLIC_API_URL`. Las URLs de medios llevan
`?v=<updated_at epoch>` para invalidar la caché del navegador cuando cambian.

| Método y ruta | Cuerpo | Respuesta |
|---|---|---|
| `GET /api/system/health` | – | `{"status":"ok","version":str}` |
| `GET /api/system/capabilities` | – | `Capabilities` |
| `GET /api/settings` · `PUT /api/settings` | `AppSettings` | `AppSettings` |
| `GET /api/meta/content-types` | – | `ContentTypeOption[]` |
| `GET /api/subtitles/presets` | – | `dict[str, SubtitleStyle]` |
| `GET /api/fonts` | – | `[{family, file, url, weight, style}]` (para `@font-face`) |
| `POST /api/sources/probe` | `ProbeRequest` | `ProbeResponse` |
| `PUT /api/uploads?filename=<name>` | cuerpo binario crudo (streaming) | `UploadRead` |
| `GET /api/projects?limit=&offset=&q=` | – | `ProjectSummary[]` |
| `POST /api/projects` | `ProjectCreate` | `ProjectRead` (201, incluye `last_job`) |
| `GET/PATCH/DELETE /api/projects/{id}` | `ProjectUpdate` | `ProjectRead` / 204 |
| `POST /api/projects/{id}/reanalyze` | `ReanalyzeRequest` | `JobRead` |
| `GET /api/projects/{id}/transcript` | – | `Transcript` (404 si no existe) |
| `GET /api/projects/{id}/scenes` | – | `SceneList` |
| `GET /api/projects/{id}/waveform` | – | `Waveform` |
| `GET /api/projects/{id}/clips?sort=` | – | `ClipRead[]` |
| `POST /api/projects/{id}/clips` | `ClipCreate` | `ClipRead` (201; encola render de preview) |
| `GET/PATCH/DELETE /api/clips/{id}` | `ClipUpdate` | `ClipRead` / 204 |
| `POST /api/clips/{id}/subtitles/regenerate` | `RegenerateSubtitlesRequest` | `ClipRead` |
| `POST /api/clips/{id}/preview` | – | `JobRead` |
| `POST /api/clips/{id}/export` | `ExportRequest` | `JobRead` (409 `not_reviewed` si no está revisado) |
| `POST /api/exports/batch` | `BatchExportRequest` | `JobRead` |
| `GET /api/clips/{id}/subtitles.srt` · `.ass` | – | texto (descarga) |
| `GET /api/library/clips?sort=&project_id=&status=&q=&min_score=&limit=&offset=` | – | `ClipList` |
| `GET /api/jobs?status=&project_id=&limit=` | – | `JobRead[]` |
| `GET /api/jobs/{id}` | – | `JobRead` |
| `POST /api/jobs/{id}/cancel` · `/retry` · `/continue` | – | `JobRead` (`continue` = seguir sin LLM) |
| `GET /api/media/projects/{id}/source` | – | vídeo (HTTP Range) |
| `GET /api/media/projects/{id}/thumbnail` | – | jpg |
| `GET /api/media/clips/{id}/preview` · `/thumbnail` | – | mp4 (Range) / jpg |
| `GET /api/media/clips/{id}/export` | – | mp4 (descarga, `Content-Disposition`) |
| `GET /api/media/fonts/{file}` | – | ttf |
| `WS /api/ws` | – | eventos `WsEvent` (`job.updated` lleva `JobRead`; `clip.updated` lleva `ClipRead`; `project.updated` lleva `ProjectSummary`; `*.deleted` lleva `{id}`; `clips.changed` lleva `{project_id}`) |

### Geometría de recorte compartida (backend `reframing.py` ⇄ frontend `lib/geometry.ts`)

```
entrada: W,H fuente; aspecto destino aw:ah; zoom z ≥ 1; centro normalizado (cx, cy)
si W*ah > H*aw:  ch = H;  cw = H*aw/ah        si no: cw = W;  ch = W*ah/aw
cw = cw / z;  ch = ch / z;  cw = 2*floor(cw/2);  ch = 2*floor(ch/2)
x = clamp(round(cx*W - cw/2), 0, W-cw);   y = clamp(round(cy*H - ch/2), 0, H-ch)
Entre keyframes (t_i, cx_i, cy_i) se interpola linealmente cx, cy en t (relativo al clip) y luego se aplica clamp.
Antes del primer keyframe y después del último se mantiene el valor extremo.
```
Casos de prueba compartidos: `backend/tests/fixtures/geometry_cases.json` (generado por el backend y consumido por
los tests del frontend).

## 16. Versión 2 — "Clipper" (rangos, composición, textos, zooms, plantillas, lotes)

Decidido con el usuario (2026-12-08): renombrar a **Clipper**; selección **opcional** de tramos de la fuente; editor
con cortes, textos/ganchos, zooms y transiciones; textos de publicación por plataforma; plantillas de marca; lotes
de URLs; varias propuestas de logo elegibles desde la app. Contratos en `backend/app/schemas/composition.py`
(+ campos aditivos en `settings.py`, `api.py`, `editing.RenderSpec`, `models/tables.py`; migración aditiva
automática en `db.migrate_add_missing_columns`). Tipos TS espejo en `frontend/src/lib/api/types.ts`.

### 16.1 Tiempos
- **Tiempo de trabajo (work)**: el del medio importado. Si el usuario eligió tramos, el medio de trabajo es la
  concatenación de esos tramos y `Project.source_ranges: SourceRangeMap[]` traduce work → original (para mostrar
  timestamps originales y en la atribución). Sin tramos: `[]` (identidad).
- **Tiempo de salida (output)**: el del clip renderizado = segmentos concatenados. `reframe.keyframes[].t`,
  `subtitle_track.cues`, `overlays`, `zooms` se guardan en tiempo de salida.
- Las transiciones NO cambian duraciones (se aplican alrededor del corte, sin solapamiento).

### 16.2 Remapeo al cambiar segmentos (backend `services/timeline.py` ⇄ frontend `lib/timeline.ts`)
```
offsets o_i = Σ_{k<i} (end_k - start_k);  total = Σ d_i
out→src(t): i = último con o_i ≤ t (t = total → último segmento); src = start_i + (t - o_i)
src→out(s, segs): primer i (en orden) con start_i ≤ s < end_i → o_i + (s - start_i); si ninguno → None (descartar)
Remapeo de un elemento [a, b] (old → new):
  a' = src→out(out→src_old(a), new); si None → descartar
  b' = min(a' + (b - a), fin del segmento nuevo que contiene a');  si b' - a' < 0.2 → descartar
  Overlays kind="hook" con a == 0 quedan anclados en 0 (duración conservada, recortada a total).
  Cues con palabras: cada palabra se remapea como punto (start) con su duración; se descartan las no mapeables;
  cue = [min start, max end] de las restantes. Keyframes: se remapea t; si no queda ninguno → uno en t=0 con
  la x,y del primer keyframe original. Todo ordenado y redondeado a 1e-3.
```
Casos compartidos: `backend/tests/fixtures/timeline_cases.json` (generados por el backend; el frontend los asserta).

### 16.3 Zoom punch-in (backend `services/zoom.py` ⇄ frontend `lib/zoom.ts`)
```
smoothstep(u) = u²(3-2u), u ∈ [0,1]
e_k(t) = 0 fuera de [start,end]; rampa smoothstep de 0→1 en [start, start+ease], 1 en medio, 1→0 en [end-ease, end]
(ease se limita a (end-start)/2)
z(t) = 1 + max_k (scale_k - 1)·e_k(t);  el evento activo con mayor (scale-1)·e define el centro (x, y)
Ventana visible del frame de salida W×H: ancho W/z, alto H/z, esquina = (x·W·(1-1/z), y·H·(1-1/z))
```
Se aplica sobre el frame ya reencuadrado (después del crop/escala de §7) y antes de subtítulos/overlays (los textos
no se escalan). Casos compartidos: `backend/tests/fixtures/zoom_cases.json`.

### 16.4 Transiciones (sin solape, alrededor del corte en tiempo de salida c, duración d)
- `fade_black`: fundido a negro de [c-d/2, c] + desde negro [c, c+d/2]; audio con caída equivalente.
- `flash_white`: blanco con alfa triangular 0→1→0 en [c-d/2, c+d/2] (pico en c).
- `zoom_punch`: zoom extra 1.15→1 con smoothstep en [c, c+d] (combina con z(t) multiplicando).
- `blur`: desenfoque que sube hasta el corte y baja después en [c-d/2, c+d/2].
- `glitch`: desplazamiento RGB + jitter horizontal breve en [c-d/2, c+d/2].
- Siempre: micro-fade de audio de 10 ms en cada corte (sin clics).
El editor web aproxima cada transición con CSS (opacidad/filtros/transform) y el render real es la referencia.

### 16.5 Textos en pantalla (overlays)
ASS generado junto con los subtítulos en un único archivo (estilos separados). Posición `\an5\pos(x·W, y·H)`,
ajuste de línea manual por ancho estimado (`max_width·W`) con el mismo algoritmo en `lib/overlay-layout.ts`
(métrica: anchura media por carácter por familia/peso, tabla compartida en `backend/tests/fixtures/
overlay_wrap_cases.json`). `*palabra*` → color `accent_color`. Animaciones: `pop` (escala 70→100 % en 150 ms + fade),
`fade` (250 ms), `slide_up` (\move 40 px + fade), `typewriter` (revelado progresivo por carácter). Presets:
hook_bold, hook_box, label, outline, news, minimal.

### 16.6 Automatismos (al seleccionar clips; todos editables/eliminables)
- **Gancho IA** (`auto_hook`): una petición LLM por proyecto genera para cada clip un texto ≤ 8 palabras en el
  idioma del clip → `TextOverlay(kind="hook", origin="ai", start=0, end=hook_duration)`.
- **Zooms IA** (`auto_zoom`): ≤ 3 por clip en momentos de énfasis (picos de sonoridad, exclamaciones, cifras,
  frase gancho), separados ≥ 4 s, escala 1.15–1.3, 1.2–2.5 s, centro = punto de interés.
- **Eliminación de silencios**: produce segmentos visibles en el editor (en vez de un filtro oculto).
- **Plantilla de marca**: estilo de subtítulos, estilo/animación/duración del gancho, método de reencuadre,
  transición por defecto, zoom auto, marca de agua, intro/outro.

### 16.7 Tramos de la fuente (opcional)
- UI: interruptor "Process only part of the video" (desactivado por defecto) → timeline con miniaturas
  (storyboard) y capítulos; varios tramos; duración total seleccionada.
- YouTube: yt-dlp `download_ranges` descarga solo esos tramos (piezas) → concatenación sin recodificar cuando es
  posible → `source_ranges` con los desfases reales medidos (ffprobe) de cada pieza.
- Local: piezas con FFmpeg (precisión de desfase < 0.1 s).
- `media_key` incluye el hash de los tramos. Los límites entre piezas son cortes duros: ningún clip propuesto los
  cruza.

### 16.8 Endpoints nuevos (Apéndice C)
| Método y ruta | Cuerpo | Respuesta |
|---|---|---|
| `POST /api/sources/storyboard` | `StoryboardRequest` | `Storyboard` |
| `POST /api/projects/batch` | `BatchProjectCreate` | `BatchProjectResult` (201) |
| `GET/POST /api/templates` · `GET/PUT/DELETE /api/templates/{id}` | `TemplateWrite` | `BrandTemplateRead[]` / `BrandTemplateRead` |
| `POST /api/templates/apply` | `ApplyTemplateRequest` | `ClipRead[]` |
| `PUT /api/assets?filename=` (binario crudo) · `GET /api/assets` · `DELETE /api/assets/{id}` | – | `AssetRead` / `AssetRead[]` |
| `POST /api/clips/{id}/publish-texts` | `PublishTextsRequest` | `ClipRead` |
| `POST /api/projects/{id}/publish-texts` | `PublishTextsRequest` | `JobRead` (kind `publish_texts`) |
| `POST /api/clips/{id}/suggest-hook` | – | `{"text": str, "alternatives": [str]}` |
| `POST /api/clips/{id}/suggest-zooms` | – | `ZoomEvent[]` (no se guardan) |
| `GET /api/media/assets/{id}` · `GET /api/media/storyboards/{key}/{file}` | – | imagen/vídeo |

### 16.9 Integración (decisiones y desviaciones respecto a lo anterior)
**Render (preview = export).** `clips.build_render_spec` es la única fuente del `RenderSpec` (previews, exports y
`preview_stale`):
- Clip con **varios segmentos** → `RenderSpec.segments` (grafo por segmentos, transiciones en los cortes);
  `export_settings.remove_silences` no se aplica (los silencios ya son cortes visibles).
- Clip con **un segmento** (incluidos los clips v1 sin `segments`) → grafo v1 de rango único (`start`/`end`
  + eliminación de silencios oculta si `remove_silences`), idéntico a v1 cuando no se usa nada de v2.
- Ambos llevan zooms, **un único ASS** (subtítulos + overlays; los overlays se queman siempre) y la marca de agua de
  la plantilla del clip (`clip.template_id` → `templates.brand_assets_for`).
- **Intro/outro solo en exportación**: la preview conserva la línea de tiempo del editor (t = 0 es el primer frame
  del clip). Las imágenes usan `Bumper.duration`; los vídeos, su propia duración (máx. 10 s).
- `ClipRead.duration` = duración de salida (suma de segmentos); `start`/`end` = envolvente de los segmentos en
  tiempo de trabajo (orden, biblioteca).
- La huella de render cambió en v2 (campos nuevos de `RenderSpec`, `RENDER_VERSION = 2`, cabecera ASS «Clipper»):
  los clips existentes aparecen con `preview_stale = true` hasta que se re-renderiza su preview.

**`PATCH /clips/{id}`.**
- `segments` (1–60) sustituyen a `start`/`end`. Se validan con `timeline.validate_segments` (dentro del medio de
  trabajo, ≥ 0.2 s, ids únicos → 422).
- Si cambian los límites y la petición no trae la pista correspondiente:
  - encuadre SMART/CENTER → se re-planifica por segmento (`templates.replan_reframe`, corte duro en cada límite);
    MANUAL/FIT/SPLIT → `remap_reframe`;
  - subtítulos sin editar → se regeneran desde la transcripción (`build_track_for_segments`; traducción en segundo
    plano si hace falta); editados, o sin transcripción en caché → `remap_track`;
  - overlays y zooms → `remap_overlays` / `remap_zooms`.
- Las pistas enviadas en la misma petición se toman tal cual. `subtitle_track` sigue marcándose `edited` (v1).
- `start`/`end` en un clip de un segmento mueven ese segmento (comportamiento v1). En un clip de varios segmentos
  → 422.
- Overlays y zooms deben estar en `[0, total]`: el fin admite +0.05 s y se recorta; fuera de eso → 422.
- `template_id` inexistente → 404. `publish` se guarda tal cual.

**Pipeline.**
- *Metadata*: `media_key = range_media_key(base, normalize_ranges(settings.ranges, duración))`.
  `POST /api/projects` normaliza los tramos al crear (422 antes de descargar nada) y los guarda normalizados. Los
  tramos **no cambian** después: PATCH del proyecto y `reanalyze` conservan los guardados.
- *Import*: orden de preferencia:
  1. `saved_range_maps` (reanudación);
  2. otro proyecto con la misma clave de tramos (copia + su mapa);
  3. otro proyecto con el vídeo completo → `import_local_ranges` sobre ese archivo (no se descarga nada);
  4. `import_url_ranges` / `import_local_ranges`.

  Las piezas de URL las lee FFmpeg directamente de las URLs de formato que resuelve yt-dlp (no `download_ranges`:
  sin progreso, no cancelable, lento con YouTube, sin `-copyts`). `Project.source_ranges` guarda el mapa medido.
- *Scenes*: cada unión entre piezas es un corte de escena (en el pipeline y en `GET /projects/{id}/scenes`).
- *Select*:
  - Una propuesta que cruza una unión se recorta a la pieza con la que más solapa (mínimo
    `max(5 s, 0.6·min_duration)`); si no llega a ese mínimo, se descarta.
  - En clips por señales, los `mm:ss` del título y la descripción se muestran en tiempo original.
  - `remove_silences` → segmentos visibles (`timeline.segments_from_silences`, 0.6 s); el clip queda con
    `export_settings.remove_silences = false`.
  - Ganchos IA (`auto_hook`): **una** petición LLM por proyecto (`autoedit.generate_hooks`, bajo `ml_lock`; idioma
    = `subtitle_language` → idioma de la transcripción). Sin LLM o si falla, se usa el título acortado y se avisa.
  - Zooms IA (`auto_zoom`): `autoedit.suggest_zooms`.
  - Plantilla (`settings.template_id`, si no la por defecto de la app): `templates.apply_template`. Después, los
    interruptores `auto_hook`/`auto_zoom` del proyecto prevalecen (`respect_automation_settings`).
  - La traducción de subtítulos se hace al final (tras una posible regeneración por la plantilla).
- *Clips manuales*: un segmento y plantilla aplicada, sin llamada al LLM (gancho = título si `auto_hook`).
- *Exportación*: con tramos, `.attribution.txt` añade «Excerpt of the original video: mm:ss–mm:ss, …» y el `.json`
  lleva los tiempos originales por segmento.
- *Jobs*: `publish_texts` corre en su propio carril «ai» (límite 1). Se despacha con `register_job_handler`
  (registrado por `api/publish.py`) y también desde `PipelineRunner`.

**Desviaciones de los módulos v2 (informadas por cada agente).**
- *Timeline*: el fin de una palabra remapeada se recorta al fin de su segmento nuevo. El texto del cue se conserva
  salvo que se hayan descartado palabras.
- *Overlays*: `*…*` exige un carácter no blanco en cada extremo (`5 * 3 = *15*` solo acentúa «15»). El ancho es
  estimado (3–10 % de error). En texto con caja se dibuja una caja por línea.
- *Transiciones*:
  - `flash_white` se hace con `eq` (mezcla lineal hacia blanco);
  - la duración se limita al segmento vecino más corto;
  - `glitch` = desplazamiento de croma + jitter horizontal determinista;
  - se ignoran en el grafo v1.
- *Zoom*: sin zoom activo, el centro es (0.5, 0.5); en empate gana el primero de la lista. Se implementa con
  `perspective`, cuyo contador de frames empieza en 1 (comprobado por el test de paridad).
- *Bumpers*: sin marca de agua ni subtítulos sobre intro/outro; su audio se normaliza aparte.
- *Ganchos*: ≤ 8 palabras. Si el modelo se pasa, se corta en un límite de cláusula o se quitan las palabras
  funcionales finales.
- *Rutas LLM*: `suggest-hook` y `publish-texts` responden 503 (LLM no disponible) o 409 (`ml_lock` ocupado
  > 300 s) en lugar de caer a un resultado sin LLM. El job `publish_texts` falla si falla algún clip.
- *Storyboard*: el intervalo de YouTube se estima (yt-dlp no lo expone). Los capítulos salen de yt-dlp o de líneas
  `00:00 Título` de la descripción.
- *Assets*: SVG solo si FFmpeg tiene librsvg (el `ffmpeg-full` instalado no la tiene → 422 con indicación de
  exportar PNG).
- *Lotes*: un probe ≤ 3 a la vez; duplicados por URL canónica y por `media_key`; `settings.ranges` → 422;
  `ProjectRead` no expone `batch_id` (solo en BD).
