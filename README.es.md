# Clipper

Aplicación web para convertir vídeos horizontales (YouTube autorizado o archivos propios) en clips
verticales listos para **YouTube Shorts, TikTok e Instagram Reels**. Entiende el contenido (transcripción +
análisis visual + LLM), propone los mejores momentos con puntuaciones heurísticas, reencuadra en 9:16 y
exporta MP4 H.264/AAC con subtítulos dinámicos. Funciona con un modelo local (Ollama) o con la API de OpenAI.

> Pensada inicialmente para contenido de videojuegos (GTA VI, noticias, curiosidades, análisis), pero la
> arquitectura es genérica: las instrucciones en lenguaje natural adaptan la selección a cualquier temática.

https://github.com/user-attachments/assets/2993c106-02b9-4970-9b98-3a4da35a14b5

<sub>Vídeo de muestra: ["Duco CEO on Agentic AI: Automating Reconciliations & Killing Spreadsheets"](https://www.youtube.com/watch?v=L2zJ8Mq_t4I) de Financial IT, con licencia [CC BY](https://creativecommons.org/licenses/by/3.0/). Recortado a vertical, con subtítulos y gráficos añadidos.</sub>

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
OFL, el detector facial YuNet, los modelos de detección de hablante (pyannote, WeSpeaker, SFace) y los modelos de IA
locales. Se puede re-ejecutar sin problemas.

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

![Inicio de Clipper con miniaturas del vídeo y del clip](docs/screenshots/desktop/home.webp)

1. **Importa la fuente.** Pega un enlace de YouTube en la barra de inicio, suelta un vídeo local o usa el botón de archivo. También puedes pegar varios enlaces, uno por línea, para revisar un lote.
2. **Revisa los derechos.** Comprueba los metadatos y declara tu base de autorización. Para un lote, revisa las filas antes de crear los proyectos.
3. **Elige qué analizar.** Tras añadir la fuente aparecen las instrucciones, los tramos opcionales y los ajustes de generación. Puedes seleccionar capítulos o marcar intervalos sobre el storyboard. Por defecto se procesa el vídeo entero.
4. **Genera los clips.** Pulsa **Generate clips** para ver el progreso por etapa. **Queue** permite seguir los trabajos, cancelarlos y reintentar los que lo admiten.
5. **Revisa los resultados.** Escucha las propuestas, consulta sus puntuaciones, abre la fuente o la transcripción y decide qué clips conservar. **Library** reúne clips de todos tus proyectos.
6. **Edita y exporta.** En el editor puedes dividir o reordenar fragmentos, ajustar encuadre, transiciones, zoom, subtítulos y textos, y deshacer los cambios. **Render preview** genera una vista con FFmpeg. Revisa el clip y su atribución antes de exportar MP4 y subtítulos. También puedes preparar los textos de publicación por plataforma. En las conversaciones, el encuadre **Smart** corta a quien habla. Usa **Framing → Recompute smart camera** para recalcularlo en clips ya creados.
7. **Pantalla dividida (opcional).** En **Framing → Split screen** apilas el clip con un vídeo de relleno en bucle y sin sonido: tres bucles *satisfying* generados en el Mac (bolas que rebotan, la bola que crece y «escapa del anillo»), un vídeo que subas (por ejemplo gameplay) o el vídeo de otro proyecto. Eliges qué parte de la altura ocupa el clip, si el relleno va abajo o arriba y en qué segundo empieza. Los subtítulos se colocan en la costura. También puedes fijarlo en los ajustes de generación para que todos los clips nuevos lo lleven.
8. **Motion graphics (pestaña Viral).** La IA elige las palabras clave de cada clip y las hace aparecer con un emoji justo cuando se dicen; además hay una barra de progreso y una llamada a la acción final. Tres estilos (pop, clean, neon) y color de acento. Se generan solas en los clips nuevos (desactivable en los ajustes) y se renderizan con HyperFrames (requiere Node 22.19+; los scripts lo instalan).
9. **Reutiliza tu marca.** Crea una plantilla en **Templates** con tu marca de agua, intro y outro y aplícala a los clips seleccionados.

El tema inicial es claro. Puedes elegir otro tema y una de las cuatro variantes del logo en **Settings → Appearance**. El editor utiliza un fondo oscuro para que puedas juzgar el vídeo con la misma referencia visual en ambos temas.

[Ver todas las pantallas en escritorio y móvil](docs/screenshots/README.md)

## Configuración

Variables de entorno (ver `.env.example`, prefijo `CLIPPER_`): directorio de datos, binarios de FFmpeg, URL de
Ollama, modelos LLM/visión/Whisper, límites de concurrencia y reanudación automática. Los valores por defecto de
generación se editan desde **Settings** en la interfaz.

### IA local o en la nube (opcional)

Por defecto todo corre en el Mac con Ollama: gratis y privado. Si lo prefieres, **Settings → AI provider → OpenAI
API** usa la API de OpenAI para elegir momentos, escribir títulos, ganchos, textos de publicación y traducciones, y
para describir fotogramas. Whisper, el audio y el vídeo siguen en local; a OpenAI solo se envían la transcripción y
hasta 40 fotogramas pequeños (384 px) por vídeo.

1. Crea una clave en platform.openai.com → API keys y añade crédito en Billing (la suscripción de ChatGPT no
   incluye la API).
2. Pon `OPENAI_API_KEY=sk-...` en el fichero `.env` de la raíz (está en `.gitignore`) y reinicia Clipper.
3. Elige **OpenAI API** en Settings. Por defecto usa `gpt-6.2-sol` para el análisis y `gpt-6-luna` para los
   fotogramas; puedes elegir cualquier modelo disponible para tu clave.

Con OpenAI el análisis se hace en ventanas de 30 minutos en lugar de 4, así que un vídeo de una hora necesita 2
peticiones en vez de 17 y Ollama no ocupa memoria. Si la clave falla o no queda crédito, el trabajo se pausa con
**Retry** / **Continue without AI**, igual que cuando Ollama no responde.

## Arquitectura

Ver [ARCHITECTURE.md](ARCHITECTURE.md). Resumen:

- **Backend** (`backend/`): FastAPI + SQLModel/SQLite, pipeline por etapas con caché de artefactos, JobManager
  persistente con cancelación y recuperación tras reinicio, WebSockets para progreso en tiempo real.
- **IA**: mlx-whisper (timestamps por palabra), PySceneDetect + OpenCV (movimiento, nitidez, caras YuNet,
  saliencia, máscara de HUD), sherpa-onnx + pyannote/WeSpeaker + SFace (quién habla, para Smart Crop), Ollama `qwen3.5:9b` (análisis semántico y descripción de keyframes).
- **Vídeo**: FFmpeg (recorte preciso, reencuadre dinámico, subtítulos ASS con libass, loudnorm, VideoToolbox).
- **Frontend** (`frontend/`): Next.js + TypeScript estricto + Tailwind + shadcn/ui + lucide-react.

## Pruebas

```bash
./scripts/check.sh         # ruff (app, tests, scripts) + pytest unitario + tsc + eslint + vitest + `npm run build`
./scripts/check.sh --all   # además integración (FFmpeg real) y tests lentos (Whisper/Ollama reales)
./scripts/fetch_test_media.sh   # descarga vídeos de prueba CC BY (Blender Foundation) en test-media/
```

El E2E de la API inicia su propio servidor. Desde la raíz del repositorio, este ejemplo usa un directorio dedicado que `--fresh` puede vaciar.

```bash
cd backend
uv run python scripts/e2e_api.py --fresh --port 8951 --data-dir ../data/redesign-e2e --media-dir /tmp/clipper-test-media
```

El E2E de interfaz utiliza Chrome instalado en macOS, Playwright externo y un backend que arranca el propio script. Ejecuta el frontend desde una copia de pruebas si tienes otra instancia en marcha, para que ambas tengan su propio directorio `.next`. En esa copia, desde `frontend/`, compila y arranca el servidor.

```bash
NEXT_PUBLIC_API_URL=http://127.0.0.1:8950 npm run build
npm run start -- -p 3950
```

Desde otra terminal, en `frontend/`, ejecuta el recorrido con tus rutas de prueba. La cabecera de [ui-flow.mjs](frontend/e2e/ui-flow.mjs) explica cómo preparar las dos imágenes de plantilla y el directorio externo de Playwright.

```bash
PLAYWRIGHT_DIR=/tmp/pw node e2e/ui-flow.mjs \
  --frontend http://127.0.0.1:3950 --backend-port 8950 \
  --data-dir ../data/redesign-ui --out /tmp/clipper-ui \
  --source-video /ruta/tears_3min.mov --second-video /ruta/bbb_1min.mov \
  --full-video ../test-media/tears_of_steel_720p.mov --assets-dir /ruta/assets
```

El informe queda en `/tmp/clipper-ui/report.json` y las capturas en `/tmp/clipper-ui/shots/`. Tras completar el recorrido, `--only screens` permite repetir la revisión de ambas anchuras con los mismos datos y directorio de salida.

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

Versión 0.x en desarrollo activo. Consulta el [ROADMAP](ROADMAP.md) y el [CHANGELOG](CHANGELOG.md).
