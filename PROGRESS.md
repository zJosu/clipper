# PROGRESS — Clipper (antes ClipStudio AI)

Última actualización del rediseño v2.1, 9 de diciembre de 2026.

## Rediseño de la interfaz local

- La v2 quedó cerrada en `111b54d` antes de cambiar la interfaz. El detalle de sus correcciones y pruebas figura en «Cierre de la interfaz v2 antes del rediseño».
- El inicio muestra dos encuadres neutros hasta que existen fotogramas del usuario. A partir de entonces presenta el vídeo fuente con su duración y uno de sus clips verticales. La barra admite un enlace, varios enlaces, el selector de archivos y el arrastre desde Finder. Tras elegir la fuente aparecen los tramos, las instrucciones, los ajustes y la declaración de derechos.
- La navegación superior enlaza Projects, Library, Queue y Templates. El estado de conexión y Settings están a la derecha y el móvil tiene un menú compacto. Las cuatro variantes del logo siguen sincronizadas con Settings.
- La interfaz abre en claro, respeta la preferencia de tema guardada y mantiene en oscuro el editor y sus diálogos. Las pantallas usan DM Sans local con licencia OFL. El rediseño reutiliza los contratos de la API y las dependencias de la v2.
- La revisión visual ajustó el espaciado del titular y el salto de línea de los nombres en la cola móvil. La galería muestra los dos tamaños, el inicio vacío, el procesamiento con progreso real y los resultados de películas de prueba con licencia CC BY. [Capturas](docs/screenshots/README.md)

La comprobación de progreso de FFmpeg dependía de que cada reencuadre tardara más que el intervalo de actualización del codificador. En este Mac algunos terminan antes. Ahora se comprueban los cinco MP4 y su progreso final, y una entrada de dos segundos a velocidad real comprueba por separado la notificación intermedia.

### Verificación del rediseño

| Comprobación | Resultado |
| --- | --- |
| `./scripts/check.sh` | 517 pruebas unitarias del backend, 273 del frontend, Ruff, TypeScript, ESLint y compilación de producción correctos. |
| `./scripts/check.sh --all` | 585 pruebas del backend, incluidas las de FFmpeg, Whisper y Ollama reales. Las 273 del frontend y la compilación volvieron a pasar. |
| API en 8951 con almacenamiento nuevo | 12 de 12 escenarios. Incluyen YouTube, tramos locales y remotos, cancelación, reinicio, edición, exportación, lotes y plantillas. |
| Chrome en 1440 × 900 y 390 × 844 | 240 de 240 comprobaciones en el recorrido completo. La compilación final pasó otras 87 al repetir la entrada, los errores, el móvil y las pantallas, y 50 en la última pasada de capturas. Cero errores inesperados de consola o red. |
| Revisión visual | 30 capturas de 15 pantallas y estados. Se comprobaron tema, contenido local, legibilidad y desbordamiento horizontal en ambos tamaños. |

Las pruebas usaron 8950/3950 para la interfaz y 8951 para la API, con compilaciones y datos aislados. El tamaño móvil se verificó en Chrome con emulación táctil. El rediseño está cerrado. Los pendientes históricos del producto se conservan más abajo.

## Estado por fases

| Fase | Estado |
|---|---|
| 0. Entorno, arquitectura y contratos | ✅ Completado |
| 1. Importación, metadatos, reproductor, extracción manual | ✅ Backend + interfaz verificados E2E |
| 2. Transcripción, escenas, selección inteligente | ✅ Backend + interfaz verificados E2E |
| 3. Previews verticales, galería, exportación | ✅ Backend + interfaz verificados E2E |
| 4. Editor avanzado, Smart Crop, subtítulos | ✅ Editor web (forma de onda, timeline, preview en vivo/renderizada, zonas seguras, Split/Fit/Manual, estilos, traducción) verificado E2E |
| 5. Optimización, caché, lotes, pruebas, pulido | ✅ Caché, lotes, reanudación, E2E API + UI, revisión independiente corregida; quedan mejoras opcionales (ver «Pendiente») |

## Implementado
- Inspección del entorno; uv (Python 3.12), Ollama + `qwen3.5:9b`, `ffmpeg-full` (libass), deno + yt-dlp-ejs.
- ARCHITECTURE.md (decisiones, almacenamiento, pipeline, API, contratos; Apéndice A.1 con las extensiones reales).
- Contratos: `schemas/*`, `models/tables.py`, `core/{errors,paths,cache,events,proc}`, `pipeline/base.py`, `config.py`, `db.py`.
- Servicios: metadata, rights, importer, capabilities, audio, transcription (+worker), scenes, visual, vision, llm,
  semantic, selection, reframing, subtitles, rendering, export, jobs, clips.
- Pipeline de 8 etapas + REANALYZE / PREVIEW / EXPORT, API REST completa del Apéndice B + WebSocket, `main.py`.
- Script E2E reproducible: `backend/scripts/e2e_api.py` (arranca su propio uvicorn con `CLIPPER_DATA_DIR=data/e2e`;
  `--port`, `--data-dir`, `--media-dir`; escenarios opcionales `youtube_full` y `long`).
- Frontend completo (Next.js 16 + TS estricto + Tailwind v4 + shadcn/ui): dashboard/nuevo proyecto con declaración
  de derechos, proyectos, procesamiento con progreso real por etapa, resultados (galería, fuente, transcripción),
  editor, biblioteca, cola y ajustes (8 páginas). Tipos: `lib/api/types.ts` comprobados en compilación contra
  `openapi.d.ts` regenerado (`lib/api/contract.ts`). WebSocket con reconexión y refresco.
- E2E de interfaz: `frontend/e2e/ui-flow.mjs` (Chrome real + Playwright instalado fuera del proyecto, backend real).

## Verificado end-to-end (API HTTP real, sin fakes) — `uv run python scripts/e2e_api.py --fresh` → ALL PASSED
- **Subida local** (Tears of Steel, 4 min, `PUT /api/uploads` → `POST /api/projects`, base `other` + nota CC BY 3.0):
  5 clips en modo `ai` con título/justificación/puntuaciones; previews 540×960 H.264+AAC decodificables, servidas
  con HTTP Range (206); transcripción con timestamps por palabra; escenas y forma de onda disponibles.
- **Solo visual** (Big Buck Bunny, 3 min, sin instrucciones): 5 clips (3 del LLM a partir de captions del VLM,
  2 por señales).
- **YouTube** (`R6MlUcmOul8`): probe en ~2 s (licencia no reportada → `unknown`, CC declarada en la descripción →
  confirmación obligatoria; sin confirmar → 403). Descarga con progreso real por bytes (0.15 → 0.41) y cancelación
  inmediata: job `cancelled`, tmp borrado, sin parciales, sin procesos hijos ni zombis.
- **Edición + exportación**: PATCH (tiempos, keyframes manuales, preset `karaoke_violet`) → preview stale → re-render
  → 409 `not_reviewed` → revisado → export 1080×1920 H.264 yuv420p + AAC (2.7 s para 27.5 s), subtítulos quemados
  (diferencia de frame en la banda de subtítulos 9.0 vs 0.5 fuera de ella; el resto coincide con el recorte manual),
  `.srt/.ass/.attribution.txt/.json`; lote de 2 clips a 720p (2.8 s).
- **Reinicio**: `kill -9` del servidor durante la transcripción → el worker de Whisper muere con él → al arrancar el
  job pasa a `interrupted` y se reencola → termina reutilizando la caché (WAV con el mismo mtime, audio "loaded from
  cache").
- **Error recuperable de LLM**: `CLIPPER_LLM_MODEL` inexistente → `needs_attention` (`model_not_installed`,
  recoverable) → `POST /continue` → termina en `signals_only` con previews.
- Tests: `pytest -m "not slow and not integration"` 383 ✔ · `pytest -m integration` 43 ✔ · `pytest -m slow` 7 ✔ ·
  `ruff check app tests scripts` limpio.
- Última pasada completa (puerto 8200, `data/e2e-quality`, `--fresh`): local, visual, youtube, edit, restart, llm →
  **ALL PASSED**, con las comprobaciones nuevas: sin solapes > 1 s, límites que nunca cortan palabras/frases, BBB sin
  ningún segmento de voz alucinado (`has_speech=false`, 0 cues).
- **YouTube completo** (`youtube_full`, `R6MlUcmOul8` = *Tears of Steel* 12:14, 1920×800, base `creative_commons`,
  instrucciones «Busca los momentos más espectaculares y las frases más impactantes»): **9 clips** (modo `ai`,
  20.8–59.9 s), ninguna frase cortada, sin solapes, previews 540×960, export 1080×1920 con subtítulos quemados
  (10 cues; 3.45 % de píxeles de glifo en la banda vs 0 % fuera) en 2.2 s. Progreso global monótono (433 sondeos).
- **Vídeo largo** (`long`, Tears of Steel ×3 con concat demuxer + copia de streams = 36.7 min, sin instrucciones):
  ver «Vídeo largo» abajo. 10 ventanas LLM, 12 clips (auto = máximo), progreso monótono (817 sondeos), memoria acotada.

## Tiempos (MacBook Air M5, 16 GB, fragmento de 4 min de Tears of Steel, caché fría)
| Etapa | Tiempo |
|---|---|
| metadata / import (hardlink) / audio | 0.0 / 0.1 / 0.3 s |
| transcribe (whisper-large-v3-turbo, 16.9× tiempo real) | 14.2 s |
| scenes: proxy 1.5 s + escenas 0.2 s + visual 4.8 s + keyframes 1.6 s + **31 captions VLM 106 s** | 114.2 s |
| analyze (1 ventana LLM, ~3.5 k tokens de entrada) | 49.3 s |
| select / previews (5 clips) | 0.0 / 6.9 s |
| **Total** | **185 s (≈ 0.77× la duración del vídeo)** |

(Última pasada E2E, mismo fragmento: 227.9 s — transcribe 16.2, scenes 139.8 con 30 llamadas VLM a ~4.3 s, analyze
61.8 — con la máquina más cargada por otros procesos; el benchmark intercalado de abajo es la comparación justa.)

Re-proceso del mismo vídeo en otro proyecto (caché caliente): ~6 s (solo previews).

### YouTube completo, 12:14 min (caché fría, 2026-12-06)
| metadata | import (descarga 166 MB) | audio | transcribe | scenes (40 captions) | analyze (3 ventanas) | select | previews (9) | **Total** |
|---|---|---|---|---|---|---|---|---|
| 0.0 s | 9.6 s | 0.4 s | 39.2 s (18.7× t. real) | 220.5 s | 176.2 s | 0.1 s | 17.7 s | **463.7 s (0.63×)** |

### Vídeo largo, 36.7 min (caché fría)
| transcribe | scenes (proxy+visual+40 captions) | analyze (10 ventanas × 43–60 s) | select | previews (12) | **Total** |
|---|---|---|---|---|---|
| 216.4 s | 210.2 s | 521.7 s | 0.3 s | 18.6 s | **967 s (0.44× la duración)** |

Memoria (huella física `footprint`, que sí incluye los buffers Metal de MLX/Ollama; el RSS los oculta: el worker de
Whisper marcaba 50 MB de RSS con 4.4 GB de huella real):

| Etapa | Backend + worker Whisper/FFmpeg | Ollama |
|---|---|---|
| transcribe | 2.9 GB | 0.02 GB (modelo descargado antes de Whisper) |
| scenes / analyze | 0.3 / 0.24 GB | 9.2 / 10.3 GB (qwen3.5:9b, contexto 16 k) |
| previews | 0.3 GB | 7.7 GB |

**Antes de la corrección** el mismo vídeo saturó la memoria: Ollama (7.4 GB, cargado por un uso anterior) + worker
Whisper (5.0–6.2 GB, la caché de buffers de MLX crece con la duración) → 7.6 GB de swap y la transcripción avanzaba a
~1/3 de su velocidad (job cancelado tras 6 min al 45 % de la etapa).
Memoria: árbol del backend (incl. worker Whisper) pico ≈ 1.1–1.2 GB RSS; Ollama mantiene `qwen3.5:9b` cargado
≈ 8.0 GB (GPU unificada, `ollama ps`, contexto 16 k) durante 5 min tras el último uso. Pico total estimado ≈ 9.5 GB.

## Correcciones de la integración
- Captions del VLM: presupuesto según duración y densidad de diálogo (`clips.vision_frame_budget`: 1 frame/8 s sin
  diálogo, 1/30 s con diálogo denso, 6–40). Antes siempre 40 frames (≈ 2.2 min fijos).
- Progreso de la etapa `scenes` repartido según el coste esperado (antes el captioning, 90 % del tiempo, ocupaba el
  12 % final de la barra).
- LLM devolvía a veces `{"moments": []}` en vídeos tranquilos/sin diálogo → sin instrucciones el esquema exige
  `minItems: 1`; diálogo escaso (< 10 palabras/min, p. ej. alucinaciones de Whisper sobre música: "Thank you.",
  "The End") con captions → prompt en modo visual. BBB pasó de 0 a 3 momentos del LLM.
- Worker de Whisper: termina solo si muere el backend (antes quedaba huérfano ocupando GPU tras un `kill -9`).
- JobManager: carrera en `_on_task_done` (el callback de la tarea anterior podía borrar la nueva ejecución tras
  retry/continue rápido → job colgado en `queued`).
- macOS: mientras hay jobs activos el backend mantiene `caffeinate -i -w <pid>` (`core/power.py`,
  `CLIPPER_PREVENT_IDLE_SLEEP`), porque el reposo del Mac congelaba el pipeline.
- Atribución: se pasa la base de autorización declarada (`build_attribution(meta, rights, conf.basis)`).
- `invalid_media` / `no_video_stream` → HTTP 400 en `core/errors.py`; `"ping"` añadido a `WsEvent.type`.

## Calidad backend (2026-12-06)
- **Alucinaciones de Whisper** (`services/hallucination.py`, usado por `transcription.build_transcript`). Medido:
  con `whisper-large-v3-turbo` el `no_speech_prob` vale ≈ 1e-10 tanto en música como en diálogo (inútil), así que el
  filtro puntúa cada segmento combinando: probabilidad media de palabras, `avg_logprob`, temperatura de *fallback*
  (≥ 0.8 con logprob < −1 = decodificación fallida), `compression_ratio`, lista multilingüe (EN/ES/FR/DE/IT/PT/RU/JA/
  KO/ZH) de frases típicas (créditos «Subtítulos realizados por la comunidad de Amara.org» → siempre fuera; «Thank
  you», «Gracias por ver el vídeo», «The End»… → solo cuentan como indicio), texto sin letras (`¶¶`, `♪`, `[Music]`),
  escritura incoherente con el idioma (금/腳/ระ en inglés), contexto (voz segura cercana / densidad de voz del vídeo) y
  audio de `AudioSignals` (cobertura de silencios, nivel cerca del umbral de silencio, envolvente estable tipo
  música). Los segmentos con decodificación segura nunca se descartan por puntuación → se conservan «Go!», «Tom!»,
  «Now.», «And action!». Resultados con Whisper real: BBB 3 min 8 segmentos crudos → **0**; BBB completo (10 min)
  12 → **0**; Tears of Steel completo 90 → 84 (fuera: 2 vacíos, «Oh.» p=0.30, 2× «I'm out.» y «Thank you.» sobre los
  créditos); fragmento ToS de 4 min: 36 → 35 («Hold on.» decodificado a T=1.0, logprob −2.6).
  La salida cruda de Whisper se cachea (`whisper_raw.<hash>.json`): cambiar el filtro (`POSTPROCESS_VERSION`,
  incluido en la huella `transcript`) ya no obliga a volver a transcribir.
- **Clips solapados** (`selection.resolve_overlaps`): tras el deduplicado, por orden de puntuación, un clip que solapa
  > 1 s con uno mejor se recorta en un inicio/fin de frase (o corte de escena / hueco sin voz) y se vuelve a puntuar;
  si lo que queda es < `min_duration`, se descarta. El caso del integrador (147.6–171.2 / 169.8–193.5) ahora sale como
  147.6–171.2 y 178.8–201.2. Además, el deduplicado por texto detecta líneas cortas idénticas (Jaccard ≥ 0.9 con
  ≥ 4 lemas; antes exigía ≥ 8 lemas y el vídeo ×3 devolvía dos veces «Memory overrated, 90%…»). 6 tests nuevos + 1 caso de deduplicado.
- **Coste del VLM** (benchmark intercalado, mismos 16 keyframes, llamadas secuenciales, tiempo de reloj):

  | Config | s/frame | tokens prompt | tokens salida | JPEG |
  |---|---|---|---|---|
  | antes: 512 px q3, caption 25 palabras + 6 elementos | 4.42 | 283 | 67 | 18 KB |
  | ahora: 384 px q5, caption 18 palabras + 4 elementos | **3.88 (−12 %)** | 249 | 58 | 8 KB |

  Medido también: 256 px ahorra poco más (−0.3 s) pero confunde objetos (conejo → «perro»); 640 px +0.9 s. La
  latencia la domina la generación (~25 tok/s), no la imagen. Otras medidas: keyframes casi duplicados (dHash 64 bits
  + histograma HSV) no se describen dos veces (cercanos se descartan, lejanos reutilizan la caption: 1 de 31 en ToS,
  0 en BBB/YouTube, más útil en vídeos de plano fijo); `keep_alive` configurable (`CLIPPER_LLM_KEEP_ALIVE`, 15 min)
  en todas las peticiones; precarga del modelo (`LLMClient.preload`, mismo `num_ctx`) en paralelo al análisis visual
  (carga medida 7.6 s, oculta). El tiempo absoluto por frame varía 3.5–4.7 s entre ejecuciones (MacBook Air sin
  ventilador tras carga sostenida + otros procesos).
- **Memoria en vídeos largos**: antes de Whisper se descargan de Ollama el LLM/VLM (`LLMClient.unload`,
  `keep_alive: 0`, solo si están cargados) y el worker limita la caché de MLX (`mx.set_cache_limit(256 MB)`): huella
  del worker en 36 min de audio 5.4–6.2 GB → 2.7 GB sin ralentización medible.
- **E2E** (`scripts/e2e_api.py`): escenarios `youtube_full` y `long` (opcionales), `--media-dir`, memoria por etapa con
  `footprint`, comprobación de progreso monótono, de solapes, de límites de frase y de subtítulos vacíos en vídeos sin
  voz; la comprobación de subtítulos quemados elige un instante con el recorte estático y cuenta píxeles de glifo
  (antes fallaba con Smart Crop en movimiento y cues cortas).

## Verificación completa tras la revisión (2026-12-06)
- `./scripts/check.sh --all` → exit 0: ruff (app, tests, scripts) limpio; **pytest 440 passed** (unit + integración
  FFmpeg real + lentos Whisper/Ollama, 161 s); tsc, eslint, **vitest 8 archivos / 124 tests**; `npm run build` OK.
  Unitarios tras el último test añadido: 393 passed, 48 deselected.
- `uv run python scripts/e2e_api.py --port 8000 --fresh` → **ALL PASSED**: local 165.8 s, visual 160.6 s, youtube
  11.4 s, edit 9.0 s (atribución exportada con «Rights: …CC BY 3.0…»), restart 135.5 s (`kill -9` → reanudación
  automática), llm 8.6 s. Pico RSS servidor 2.0 GB, Ollama 4.2 GB.
- UI E2E `frontend/e2e/ui-flow.mjs` (Chrome real, backend :8000, frontend :3000, ToS 3 min + BBB 1 min):
  1.ª pasada 98/99 — desbordamiento horizontal de Ajustes a 390 px (id de modelo Whisper monoespaciado sin cortes)
  → corregido (`[overflow-wrap:anywhere]` + `min-w-0`), fases `settings,mobile` 11/11; **pasada completa final
  con datos nuevos: 99/99**, ambos viewports (1440 y 390 px), 0 errores de consola/red.
- Sondas Playwright específicas: sliders con nombre («Zoom»), grupo de reencuadre con 1 parada de tabulación y
  flechas que cambian el método, Espacio sobre un botón enfocado abre su popover sin reproducir, «Render preview»
  con nombre a 390 px; en modo Rendered el vídeo renderizado está sin silenciar y el máster silenciado, `M` silencia
  el renderizado, al volver a Live el máster recupera el audio.

## Revisión independiente corregida (2026-12-06)
Backend:
- **Caché del análisis**: la huella incluye el idioma de salida (`subtitle_language`; los títulos/descripciones se
  escriben en él) y un hash del contenido de la transcripción y de las captions (antes solo nº de segmentos), `v: 2`.
- **Reanudación tras caída**: un job encontrado `running` al arrancar (caída, OOM, `kill -9`) se reanuda como máximo
  2 veces seguidas (`MAX_CRASH_RESUMES`); después queda `interrupted` con «Retry it manually». Un *retry* manual
  reinicia el contador. Las paradas ordenadas (`details.resume`) no cuentan.
- **Previews concurrentes**: candado por clip en `render_clip_preview` (etapa `previews` y jobs PREVIEW); la etapa
  omite el clip si un PREVIEW ya lo dejó al día; temporales `.<stem>.<uuid>.part.mp4/.jpg` únicos; un clip borrado
  durante el render se trata como `not_found` (ya no hace fallar el pipeline).
- **WebSocket**: un suscriptor que desborda la cola recibe un centinela y el servidor cierra con código 1013 → el
  cliente reconecta y refresca todo (antes quedaba «abierto» sin eventos).
- **Split**: `SplitRegion` exige `x + w ≤ 1`, `y + h ≤ 1` (tolerancia 1e-3) y tamaño ≥ 1 % → 422 al editar; el
  render lanza `validation_error` en lugar de `ZeroDivisionError` con valores heredados.
- **Re-análisis**: SelectStage prepara todos los clips nuevos y sustituye los anteriores en una sola transacción al
  final; cancelar o fallar durante la traducción conserva las propuestas previas.
- **Traducción fuera de las peticiones**: `PATCH /clips/{id}` ya no espera a `ml_lock` (podía bloquear minutos);
  guarda la pista en el idioma original y traduce en segundo plano (`clip.updated` al terminar). Los clips manuales
  (y cualquier clip pendiente) se traducen en el job PREVIEW antes de renderizar.
- **Keyframes**: directorio de caché `keyframes_384q5/` (formato incluido); el antiguo `keyframes/` se elimina.
- **Atribución de archivos locales**: incluye la nota de derechos del usuario («Rights: …», salvo `own_content`) y
  las etiquetas `artist`/`copyright`/`license` del contenedor (`MediaInfo.tags`, nuevo campo; OpenAPI regenerado).
- **Vídeo sin audio**: `has_speech=false` + aviso «The video has no audio track: …»; Resultados muestra «No audio
  track (no subtitles)».
- **Títulos por señales** localizados (en/es/fr/de/it/pt) según el idioma de salida; el reajuste del «mm:ss» del
  título funciona en todos.
- **`license_unverifiable`** se usa: base CC / dominio público sin evidencia de licencia → 403 `license_unverifiable`
  (la UI ya mostraba «License can't be verified»).
- Scripts: `scripts/lib/env.sh` (puertos desde entorno → `.env` → defecto; `CLIPPER_CORS_ORIGINS` derivado de
  `WEB_PORT`); `start.sh` recompila si el build apunta a otra URL de API (`.next/.clipper_api_url`); `check.sh`
  incluye `ruff … scripts` y `npm run build`. `.env.example`: `WEB_PORT`, `CLIPPER_CORS_ORIGINS`,
  `CLIPPER_LLM_KEEP_ALIVE`.

Frontend:
- Espacio/Enter activan el botón/control enfocado (antes Espacio siempre reproducía/pausaba).
- Sliders con nombre accesible: `aria-label`/`aria-labelledby` se pasan al *thumb* (`role="slider"`), etiquetas por
  thumb en el rango de duración, `aria-valuetext` con el valor formateado.
- Biblioteca filtrada por estado: el clip que deja de coincidir sale de la lista (total −1) y un cambio de estado
  refresca la biblioteca (tras confirmar el servidor en las actualizaciones optimistas).
- Contraste WCAG AA: rellenos con texto blanco en `--primary-solid` `#7c3aed` (5.7:1); acento de texto oscuro
  `#9775f8` (≥ 5.4:1 sobre tarjetas); tema claro `warning #9a4a0b` (6.3:1), `success #047857` (5.5:1),
  `muted-foreground #5f5f67` (5.8:1); sin opacidades reducidas en texto secundario.
- Vista previa «Rendered»: es la fuente de audio (máster silenciado), así se oyen la ganancia > 100 %, la
  normalización y los silencios eliminados; el texto de ayuda lo explica.
- Recorte tras cambiar el encuadre (Smart con edición pendiente): los keyframes se envían desplazados con los nuevos
  tiempos (antes quedaban desfasados).
- Gestos táctiles: `touch-action: none` en la vista previa arrastrable, rango/handles/bordes de cues y barras de
  desplazamiento; carril de clip `touch-pan-y`.
- La rueda vertical solo desplaza la línea de tiempo cuando la página no hace scroll (workspace fijo xl) o con Shift.
- «Render preview» conserva su nombre accesible < 640 px; banner sin conexión: solo el mensaje fijo es `role=alert`
  (la cuenta atrás ya no se anuncia cada segundo); barra de búsqueda de la pestaña Fuente solo para puntero (el
  teclado usa los controles nativos del vídeo); grupo de métodos de reencuadre con patrón radio (una parada de
  tabulación, flechas/Home/End).
- Fondo de FIT en la vista previa en vivo con filtro SVG aditivo (−0.08, saturación 1.1) igual que `eq` de FFmpeg.

## v2 — integración backend (2026-12-08)

Renombrado a **Clipper**. Backend v2 integrado y verificado de extremo a extremo (servidor real en el puerto 8530,
datos en `data/v2-int*`; nunca `data/` ni los puertos 8000/3000).

- **Rangos de origen**: los proyectos (URL o subida) aceptan `settings.ranges`. Solo se importan esas partes
  (`media_key` = `<base>-r<hash12>`). Se reutiliza un import previo del vídeo completo o del mismo rango. Los mapas
  `source_ranges` se guardan en el proyecto, las escenas se cortan en las uniones y ningún clip cruza una unión
  (`fit_to_pieces`). Los títulos y descripciones muestran el reloj del vídeo original, y la atribución de la
  exportación incluye «Excerpt of the original video: …». Los rangos son fijos tras la creación (PATCH/reanalyze los
  conservan) y no se admiten en lotes (422).
- **Composición**: los clips tienen `segments` (salida = segmentos concatenados).
  - El pipeline crea:
    - hooks IA: una sola llamada LLM por proyecto bajo el lock ML; si falla, se usan los títulos y queda un aviso;
    - zooms IA y segmentos sin silencios cuando `remove_silences`;
    - la plantilla por defecto (o `settings.template_id`). Los interruptores `auto_hook`/`auto_zoom` del proyecto
      prevalecen sobre la plantilla.
  - `PATCH /api/clips/{id}` valida los segmentos y remapea en el servidor subtítulos, overlays, zooms y reencuadre
    (se reconstruyen desde la transcripción si no fueron editados).
  - Los clips antiguos se leen como un único segmento. Los clips manuales nacen con un segmento y la plantilla.
- **Render**: un segmento usa el grafo v1; varios usan `RenderSpec.segments`. Un único ASS contiene los subtítulos y
  los overlays. La marca de agua sale de la plantilla. Intro/outro solo en exportaciones (no en previews).
- **Textos de publicación**: jobs `PUBLISH_TEXTS` delegados por el orquestador (carril `ai`).
- **Migración aditiva** verificada sobre una COPIA de `data/clipper.db` (`data/v2-int-migrate`):
  - se añaden 7 columnas;
  - 3 proyectos y 13 clips se leen como clips heredados;
  - preview y exportación heredadas correctas (1080×1920, 20.567 s);
  - PATCH de segmentos y preview v2 sobre un clip migrado: OK.

### Pruebas
- `ruff` y `mypy` sin errores.
- Unitarias: 517 passed.
- Integración: 59 passed.
- Lentas: 10 passed.
- E2E v2 (`--fresh --port 8530`): `v2_local_range`, `v2_youtube_ranges`, `v2_compose`, `v2_templates`,
  `v2_publish` y `v2_batch` → ALL PASSED.
- E2E v1 (`local visual youtube edit restart llm`) → ALL PASSED. Pico de RSS: servidor 2.0 GB, Ollama 4.4 GB.

### Tiempos v2 (MacBook Air M5, caché fría)
- Subida local de 12 min con 1 rango de 2 min: **116 s** en total.
  - import 1.6, transcribe 6.6, scenes 54.1, analyze 42.8, select 5.7, previews 4.6 s.
  - Mapa exacto al fotograma (diferencia 0.00 en 3 puntos).
- YouTube de 12 min con 2 rangos de 60 s: **123 s** en total.
  - Se descargan 27 MB frente a unos 159 MB del vídeo completo.
  - import 5.6, transcribe 8.0, scenes 53.9, analyze 40.9, select 6.3, previews 5.2 s.
- Composición (2 segmentos reordenados):
  - preview en 2.0 s;
  - exportación con intro, marca de agua, overlay y zoom en 3.0 s.
- Aplicar una plantilla: 0.01 s.
- Textos de publicación: 17 s para un clip y 39 s para el proyecto (3 clips).
- Lote (2 URL válidas y 1 inválida): 2.1 s.

### Limitaciones v2
- Todos los clips anteriores a v2 aparecen con `preview_stale=true`: cambiaron la cabecera ASS («Clipper») y los
  campos del spec. Basta con volver a renderizar.
- La intro/outro no se ve en las previews, solo en la exportación.
- Los rangos no se pueden editar tras crear el proyecto.
- `remove_silences` solo usa `keep_segments` en clips de un segmento. En clips compuestos, los silencios se
  convierten en segmentos al seleccionar.
- `data/v2-int-migrate` contiene una copia de la base de datos del usuario. Se puede borrar.

## Cierre de la interfaz v2 antes del rediseño

- Verificación sobre un build de producción limpio, con Chrome en 1440×900 y 390×844, API en 8950/8951 y almacenamiento de pruebas aislado. Se recorrieron la importación, el procesamiento, el editor, los tramos, las plantillas, los lotes, la biblioteca, la cola, los ajustes y los estados de error.
- En la primera pasada completa, 184 de 187 comprobaciones de interfaz pasaron, con cero errores inesperados de consola o red. Al repetir las tres fases afectadas en el build corregido pasaron **42 de 42**, también con cero incidencias. Se corrigieron el desborde móvil de la plantilla y la consulta del estado final del lote por ID. Al comparar dos previews de un corte entre fotogramas, el E2E comprueba primero los relojes y admite el fotograma contiguo para medir el encuadre.
- `npm run typecheck` genera primero los tipos de rutas de Next.js. Así funciona desde una instalación limpia, donde aún falta `.next/types`. La carga y descarga del modelo local también envían `think: false`.
- El E2E de reinicio identifica el worker Whisper entre los descendientes de su propio servidor. Antes podía señalar como huérfano un worker de otra instancia que seguía transcribiendo correctamente. La repetición en 8951 verificó la salida del worker, la recuperación del job y la reutilización del WAV. Pasaron los 12 escenarios de API, las 517 pruebas unitarias del backend, las 273 del frontend, lint, tipos y build.

## IA en la nube opcional y señales de audiencia (2026-12-20)

- **Proveedor OpenAI opcional** (`services/openai_llm.py`, Responses API): misma interfaz que el cliente de Ollama,
  elegido en **Settings → AI provider** (`AppSettings.llm_provider`) o con `CLIPPER_LLM_PROVIDER`. La clave se lee
  de `OPENAI_API_KEY` en `.env` (ignorado por git) y nunca se registra. Modelos por defecto: `gpt-6.2-sol`
  (análisis, ganchos, textos, traducciones) y `gpt-6-luna` (fotogramas, `detail: low`). No envía `temperature`
  (los modelos de razonamiento la rechazan) y usa `reasoning.effort=low`. Reintenta 429/5xx con backoff. Sin
  crédito, clave inválida o sin red → `LLM_UNAVAILABLE` recuperable; modelo inexistente → `MODEL_NOT_INSTALLED`.
  Con OpenAI el análisis usa ventanas de 30 min (`analysis_window_s`) en vez de 4. Whisper sigue en local.
- **Prueba real** (Tears of Steel, 3 min, puerto 8953 y datos aislados): Whisper 9 s; 23 fotogramas descritos por
  `gpt-6-luna` en ~80 s (frenado por los límites de una cuenta nueva); el análisis con `gpt-6.2-sol` se pausó con
  «Your OpenAI account has no credit left…» y Retry / Continue without AI. Falta repetirla con crédito.
- **Capítulos y «Most replayed» de YouTube** (`services/audience.py`): el heatmap de yt-dlp (100 tramos, 0-1) se
  guarda en `SourceMetadata.heatmap`; capítulos y heatmap se pasan a tiempo de trabajo (rangos) y se muestran al
  LLM en cada ventana. Los candidatos en tramos más reproducidos que la mediana ganan hasta +15 de interés.
  Los proyectos anteriores no tienen heatmap guardado: lo tendrán al crear uno nuevo.
- 539 pruebas unitarias del backend, 273 del frontend, lint y tipos.

## Pantalla dividida con vídeo de relleno (2026-12-20)

- `FillerSpec` (`kind` builtin / asset / project, `ref`, `ratio` 0.3–0.75 = parte de la altura para el clip,
  `position` bottom / top, `offset`) en `Clip.filler` y en `GenerationSettings.filler` (los clips generados
  empiezan el relleno 37 s más adelante cada uno para no repetir el mismo tramo).
- `services/fillers.py`: tres bucles *satisfying* generados con OpenCV la primera vez (60 s, 1080×1080, 2–7 s de
  cálculo, caché en `data/fillers/`): `balls`, `growing_ball` y `escape` (anillo giratorio con un hueco y
  contador). También vídeos subidos (assets) y el vídeo importado de otro proyecto.
- Render: el reencuadre, el zoom y las transiciones se aplican al panel del clip; el relleno entra con
  `-stream_loop -1`, se escala y recorta al panel y se apila con `vstack` antes de los subtítulos, que se colocan
  en la costura. Misma ruta para vista previa y exportación.
- API: `GET /api/fillers`, `GET /api/media/fillers/{kind}/{ref}`; `PATCH /api/clips/{id}` con `filler` (null lo
  quita, 404 si el vídeo no existe).
- Editor: sección **Split screen** en Framing (selector, subir vídeo, altura del clip, arriba/abajo, inicio) y vista
  previa en directo con el relleno sincronizado con el reloj del editor. También en los ajustes de generación.
- Prueba real (puerto 8953, datos aislados, Tears of Steel): vista previa 540×960 con `escape` abajo al 55 % y
  exportación 1080×1920 con `balls` arriba; subtítulos en la costura.
- 552 pruebas unitarias del backend, 275 del frontend, lint y tipos.

## Motion graphics con HyperFrames, reproducción única y encuadre de conversaciones (2026-12-23)

- `MotionSpec` en `Clip.motion` (estilo pop / clean / neon, color de acento, palabras clave con emoji en tiempo de
  salida, barra de progreso, llamada a la acción final). `GenerationSettings.auto_motion` (activado por defecto).
- `services/motion.py`: una petición al LLM por cada 12 clips elige las palabras por índice del transcript (el tiempo
  sale de Whisper, no del modelo); sin LLM usa el énfasis medido (números, palabras fuertes, exclamaciones). Nunca
  tapa el hook ni la CTA, sin solapes y con separación mínima.
- Render: `motion/` (paquete Node con `hyperframes` 0.10.64 y GSAP) convierte `motion/template/index.html` en un
  `.mov` ProRes 4444 con alfa; FFmpeg lo superpone después de los subtítulos y antes de la marca de agua. El
  nombre del archivo es un hash del contenido (la caché y el estado «preview desactualizada» no necesitan más).
  Telemetría de HyperFrames siempre desactivada. `scripts/lib/motion.sh` instala `motion/` si falta.
- Tiempos (M5): clip de 40 s → 6,8 s en vista previa (540×960) y 12 s en exportación (1080×1920).
- API: `POST /api/clips/{id}/suggest-motion`, `PATCH` con `motion`, plantilla del editor en
  `GET /api/media/motion/index.html`, `gsap.min.js` y fuentes. Capacidades: estado `motion`.
- Editor: pestaña **Viral** (activar, generar con IA, estilo, acento, palabras clave, barra, CTA) y vista previa en
  directo con la MISMA plantilla en un iframe transparente controlado por `postMessage`.
- Prueba real (puerto 8953, datos aislados, Tears of Steel, OpenAI): 4 palabras clave con emoji y CTA, vista previa
  8 s y exportación 1080×1920 de 34 s en 14 s.
- Solo un vídeo suena a la vez: las tarjetas de clip, el vídeo fuente y el selector de fragmentos llevan
  `data-solo-playback`; al reproducir uno se pausan los demás y también el reproductor del editor (y al revés).
- Smart crop: si dos o más caras principales caben en el recorte la mayor parte del clip (entrevistas), se
  encuadra al grupo en vez de a la cara más grande (`source` = `faces+group`). En el clip «novios» de la
  entrevista se pasa de 24 a 8 keyframes y la invitada deja de quedar fuera. Se aplica a los clips nuevos o al volver
  a elegir Smart en Framing.
- 576 pruebas unitarias del backend, 281 del frontend, lint y tipos.

## Smart crop por voces: la cámara corta a quien habla (2026-12-25)

- Si los interlocutores NO caben juntos en el recorte vertical (p. ej. entrevistador + dos invitadas), Smart Crop
  analiza quién habla y corta a esa persona (`source` = `faces+speaker`). Si caben, se mantiene el encuadre de grupo.
- `services/speakers.py`:
  - Diarización por clip (±4 s de contexto) con sherpa-onnx: segmentación pyannote 3.0 (MIT) + embeddings
    WeSpeaker ResNet34 (Apache 2.0), clustering rápido con umbral 0,8. Diarizar el vídeo entero separaba de más
    o agrupaba por género.
  - Personas: caras YuNet con landmarks a 12,5 fps; identidades con SFace (OpenCV, Apache 2.0) para seguir a
    cada persona aunque se mueva.
  - Movimiento de labios: diferencia del parche de la boca alineado por landmarks, menos la de los ojos (descuenta
    movimientos de cabeza y cambios de luz).
  - Voz → persona: evidencia relativa dentro de cada fotograma (actividad de la persona frente a las demás), media
    por voz y emparejamiento uno a uno. Las voces sin evidencia clara (por ejemplo, alguien fuera de plano) no se asignan.
  - Resultado en caché (`speakers`). Cualquier fallo devuelve `None` y se usa el encuadre anterior.
- Reencuadre: planos de al menos 1,5 s (los turnos cortos se absorben), cámara suavizada dentro de cada plano y
  corte seco entre planos.
- Coste: ~8–14 s por clip de conversación de 35 s (solo cuando hace falta). Modelos (~40 MB) descargados por
  `scripts/fetch_assets.sh`, sin subir al repositorio.
- API: `POST /api/clips/{id}/smart-reframe` recalcula la cámara Smart sin guardar. En el editor, **Framing → Smart
  → Recompute smart camera** la aplica (se puede deshacer). Los clips ya creados no se recalculan solos.
- Clip real «clasista» (tres personas): planos entrevistador → invitada de la gorra → entrevistador → invitada →
  entrevistador → amiga. La mayoría de frases quedan en la persona correcta; una frase corta del entrevistador se
  atribuye a la invitada.
- 584 pruebas unitarias del backend, 281 del frontend, lint y tipos.

## Pendiente
- Smart crop por voces: falta revisarlo en el navegador. Fallará con caras de perfil o tapadas y con dos voces a la vez.
- Motion graphics y reproducción única: falta revisar en el navegador (verificado por tipos, lint, API y render real).
- Pantalla dividida: falta revisar la interfaz del editor en el navegador (verificada por tipos, lint y la API).
- El análisis LLM es la etapa más larga en vídeos largos (10 ventanas × ~50 s en 36 min); posible mejora:
  ventanas más grandes con contexto mayor o menos tokens de salida por momento.
- Las traducciones en segundo plano tras un PATCH viven en memoria: si la app se cierra antes de terminar, el clip
  conserva la pista en el idioma original hasta su siguiente PREVIEW (que la traduce) o un nuevo recorte.
- Clips por señales: el título y la descripción sin captions están localizados; la justificación técnica sigue en
  inglés.
- Gestos táctiles del editor verificados solo por código (sin dispositivo táctil real).

## Problemas detectados / limitaciones conocidas
- El FFmpeg de Homebrew (`ffmpeg`) no incluye libass ni drawtext → se usa `ffmpeg-full` (keg-only).
- OpenCV 5 ya no incluye cascadas Haar ni el módulo `saliency` → YuNet + saliencia espectral propia.
- yt-dlp ya no obtiene el campo `license` de YouTube → licencia *no verificable*, se exige declaración del usuario.
- yt-dlp requiere un runtime JS (deno) + `yt-dlp-ejs` para listar todos los formatos de YouTube.
- El cierre de la tapa sigue suspendiendo el Mac (`caffeinate -i` solo evita el reposo por inactividad); al despertar
  el job continúa. Durante las pruebas el Mac se suspendió dos veces (registro `pmset`), sin pérdida de datos.
- Whisper no es determinista (muestreo con temperatura en los *fallbacks*): dos ejecuciones sobre el mismo audio dan
  alucinaciones distintas; el filtro se validó con varias ejecuciones (BBB 3 min, BBB 10 min, ToS 4/12/36 min).
- Algunas frases reales muy dudosas pueden perderse (p. ej. «Come on.» decodificado a T=1.0 con p=0.47 en el vídeo
  de YouTube); se prioriza no subtitular texto inventado.
- Con un vídeo de 3 min sin diálogo (BBB) ahora salen 3 clips en vez de 5: los otros solapaban y no quedaba
  remanente ≥ duración mínima tras recortarlos.
- Whisper sobre audio sin voz es más lento (25–39 s para 3 min vs 14 s para 4 min con diálogo).
- Las captions del VLM siguen siendo caras (~3.9 s/frame, máx. 40 frames ≈ 2.5 min); en vídeos largos con diálogo
  denso el presupuesto baja a 1 frame/30 s.
- Ollama ocupa 7.5–10 GB con `qwen3.5:9b` y contexto 16 k mientras analiza; en un Mac de 16 GB conviene cerrar
  aplicaciones pesadas durante el análisis de vídeos largos.
