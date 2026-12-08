# ClipStudio AI

Aplicación web **local** para convertir vídeos horizontales (YouTube autorizado o archivos propios) en clips
verticales listos para **YouTube Shorts, TikTok e Instagram Reels**. Entiende el contenido (transcripción +
análisis visual + LLM local), propone los mejores momentos con puntuaciones heurísticas, reencuadra en 9:16 y
exporta MP4 H.264/AAC con subtítulos dinámicos. Todo se ejecuta en tu Mac, sin APIs de pago.

> Pensada inicialmente para contenido de videojuegos (GTA VI, noticias, curiosidades, análisis), pero la
> arquitectura es genérica: las instrucciones en lenguaje natural adaptan la selección a cualquier temática.

## Requisitos

- macOS con Apple Silicon (probado en MacBook Air M5, 16 GB).
- [Homebrew](https://brew.sh). El instalador añade: `uv`, `node`, `ffmpeg-full` (FFmpeg con libass para
  subtítulos), `deno` (runtime JS que yt-dlp necesita para YouTube) y `ollama`.
- ~12 GB libres para modelos (LLM `qwen3.5:9b` ≈ 7.6 GB, Whisper large-v3-turbo ≈ 1.6 GB) y espacio para los vídeos
  (fuente + caché + exportaciones; la importación exige tamaño estimado × 2.5 + 1 GB libres).
- Memoria: 16 GB es suficiente; durante el análisis Ollama ocupa 7.5–10 GB, así que conviene cerrar aplicaciones
  pesadas con vídeos largos.

## Instalación

```bash
./scripts/install.sh
```

Instala dependencias del sistema, crea el entorno Python 3.12 del backend, instala el frontend, descarga fuentes
OFL, el detector facial YuNet y los modelos de IA locales. Se puede re-ejecutar sin problemas.

## Ejecución

```bash
./scripts/start.sh     # compila el frontend si hace falta y abre http://localhost:3000
./scripts/dev.sh       # modo desarrollo con recarga automática
```

- Interfaz: http://localhost:3000
- API REST documentada (OpenAPI/Swagger): http://127.0.0.1:8000/docs

**Puertos.** `CLIPPER_PORT` (backend, 8000) y `WEB_PORT` (interfaz, 3000) se leen del entorno o del `.env` de la
raíz (el entorno manda). Los scripts derivan de ellos la URL de la API que se incrusta en el frontend
(`NEXT_PUBLIC_API_URL`, `start.sh` recompila si cambia) y `CLIPPER_CORS_ORIGINS`, así que basta con:

```bash
CLIPPER_PORT=8100 WEB_PORT=3100 ./scripts/start.sh
```

Si arrancas el backend a mano (`uv run uvicorn app.main:app --port N`) con la interfaz en otro puerto distinto de
3000, define `CLIPPER_CORS_ORIGINS='["http://localhost:3100","http://127.0.0.1:3100"]'`.

## Uso

1. **Nuevo proyecto**: pega una URL de YouTube o arrastra un archivo de vídeo.
2. Revisa los metadatos, la licencia detectada y **declara la base de autorización** (contenido propio, permiso
   explícito, Creative Commons, dominio público u otra). La app nunca asume derechos.
3. Opcional: escribe instrucciones para la IA (p. ej. *"Busca únicamente noticias y novedades confirmadas"*) y
   ajusta la configuración avanzada (nº de clips, duración, formato, resolución, idiomas, subtítulos, silencios,
   método de reencuadre, tipos de contenido, relevancia mínima).
4. **Generate clips**: el pipeline muestra el progreso real de cada etapa y se puede cancelar.
5. **Resultados**: galería de clips verticales con preview, puntuaciones y justificación. Ordena, filtra,
   aprueba o descarta.
6. **Editor**: ajusta inicio/fin sobre la forma de onda, el encuadre (Smart, Center, Fit, Split, Manual con
   keyframes), subtítulos y estilos, volumen y ajustes de exportación. "Render preview" genera la vista previa
   real con FFmpeg.
7. **Revisión humana y exportación**: marca el clip como revisado, añade tu narración/análisis y la atribución,
   y exporta MP4 1080×1920 (+ SRT/ASS y archivo de atribución). Exportación individual o por lotes.

## Configuración

Variables de entorno (ver `.env.example`, prefijo `CLIPPER_`): directorio de datos, binarios de FFmpeg, URL de
Ollama, modelos LLM/visión/Whisper, límites de concurrencia y reanudación automática. Los valores por defecto de
generación se editan desde **Settings** en la interfaz.

## Arquitectura

Ver [ARCHITECTURE.md](ARCHITECTURE.md). Resumen:

- **Backend** (`backend/`): FastAPI + SQLModel/SQLite, pipeline por etapas con caché de artefactos, JobManager
  persistente con cancelación y recuperación tras reinicio, WebSockets para progreso en tiempo real.
- **IA**: mlx-whisper (timestamps por palabra), PySceneDetect + OpenCV (movimiento, nitidez, caras YuNet,
  saliencia, máscara de HUD), Ollama `qwen3.5:9b` (análisis semántico y descripción de keyframes).
- **Vídeo**: FFmpeg (recorte preciso, reencuadre dinámico, subtítulos ASS con libass, loudnorm, VideoToolbox).
- **Frontend** (`frontend/`): Next.js + TypeScript estricto + Tailwind + shadcn/ui + lucide-react.

## Pruebas

```bash
./scripts/check.sh         # ruff (app, tests, scripts) + pytest unitario + tsc + eslint + vitest + `npm run build`
./scripts/check.sh --all   # además integración (FFmpeg real) y tests lentos (Whisper/Ollama reales)
./scripts/fetch_test_media.sh   # descarga vídeos de prueba CC BY (Blender Foundation) en test-media/
```

**E2E de la API** (`backend/scripts/e2e_api.py`): arranca **su propio** uvicorn con un directorio de datos aislado
(`data/e2e` por defecto) y recorre subida local, vídeo sin diálogo, YouTube (probe, descarga y cancelación),
edición + exportación, reinicio con `kill -9` y error de LLM. Usa un puerto libre (por defecto 8000, el mismo que
la app, así que si la app está en marcha elige otro):

```bash
cd backend && uv run python scripts/e2e_api.py --port 8200 --fresh            # todos los escenarios
cd backend && uv run python scripts/e2e_api.py --port 8200 local edit          # solo algunos
cd backend && uv run python scripts/e2e_api.py --port 8200 youtube_full long   # opcionales (largos)
```

**E2E de la interfaz** (`frontend/e2e/ui-flow.mjs`, Chrome real con Playwright; Playwright *no* es dependencia del
proyecto, se instala aparte). El script lanza el backend en `--backend-port` (8100) con su propio directorio de datos;
el frontend debe estar compilado contra ese puerto:

```bash
mkdir -p /tmp/pw && (cd /tmp/pw && npm init -y >/dev/null && npm i playwright)
cd frontend && NEXT_PUBLIC_API_URL=http://127.0.0.1:8100 npx next build && npx next start -p 3100 &
PLAYWRIGHT_DIR=/tmp/pw node e2e/ui-flow.mjs --out /tmp/ui-e2e \
    --source-video /ruta/tears_3min.mov --second-video /ruta/bbb_1min.mov
```

Después vuelve a compilar con `./scripts/start.sh` (detecta que el build apunta a otro puerto y recompila).

## Solución de problemas

| Síntoma | Causa y solución |
|---|---|
| Banner «Backend not reachable» | El backend no está en marcha o la interfaz se compiló para otro puerto. Arranca con `./scripts/start.sh` (recompila si la URL cambió); comprueba `curl http://127.0.0.1:8000/api/system/health`. Si usas otro puerto de interfaz, revisa `CLIPPER_CORS_ORIGINS`. |
| Job en *needs attention* con `llm_unavailable` | Ollama no está en marcha: `brew services start ollama` (o `ollama serve`) y pulsa **Retry**; o **Continue without AI** para seguir solo con señales audiovisuales. |
| `model_not_installed` | Falta el modelo: `ollama pull qwen3.5:9b` (o el de `CLIPPER_LLM_MODEL` / Settings). Whisper se descarga en la primera transcripción (`mlx-community/whisper-large-v3-turbo`, ~1.6 GB). |
| Exportación/preview falla con «Subtitle…»/`ffmpeg_failed`, o Settings indica que falta libass | El FFmpeg de Homebrew `ffmpeg` no incluye libass: `brew install ffmpeg-full` (keg-only; se detecta en `/opt/homebrew/opt/ffmpeg-full/bin`) o define `CLIPPER_FFMPEG_BIN`/`CLIPPER_FFPROBE_BIN`. |
| `insufficient_disk_space` | Libera espacio. La caché por vídeo (`data/cache/<media_key>/`) y las exportaciones (`data/exports/`) se pueden borrar sin romper la app (se regeneran); borrar un proyecto elimina sus clips y previews. |
| YouTube: solo formatos de baja calidad, errores de «JS runtime»/firma o `download_failed` | yt-dlp necesita un runtime JavaScript: `brew install deno` y `cd backend && uv sync` (incluye `yt-dlp-ejs`). Actualiza yt-dlp con `uv lock --upgrade-package yt-dlp && uv sync` si YouTube cambió. La app no usa cookies ni elude restricciones: vídeos privados, con DRM o con inicio de sesión se rechazan. |
| `license_unverifiable` al importar de YouTube | Elegiste Creative Commons/dominio público pero la plataforma no informa esa licencia y la descripción no la menciona. Elige «permiso explícito» u «otra» (con nota) si tienes autorización. |
| Un job queda «interrupted» tras reiniciar | Si la app se cayó 2 veces seguidas con el mismo job ya no se reanuda solo (evita bucles de caídas): pulsa **Retry** cuando tengas memoria libre. |
| El Mac va lento o usa swap con vídeos largos | Cierra apps pesadas; Ollama + Whisper llegan a ~10 GB. `CLIPPER_LLM_KEEP_ALIVE=0` libera el modelo justo después de cada uso. |

## Derechos y uso responsable

- No se eluden DRM, vídeos privados, restricciones de edad/región ni controles de descarga.
- Se registra la fuente, el autor, la licencia disponible y tu declaración de autorización. Una licencia
  Creative Commons subida por un tercero **no garantiza** que posea todos los derechos (música, metraje ajeno).
- Cada clip incluye una propuesta de atribución editable y requiere revisión humana antes de exportar.
- Las puntuaciones son **estimaciones heurísticas**, no garantías de viralidad.

## Estado

Ver [PROGRESS.md](PROGRESS.md).
