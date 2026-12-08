# Clipper — dirección de diseño (v2.1)

Decidido con el usuario (2026-12-08) tras comparar con la landing de Klap: la interfaz actual "canta a IA"
(shadcn oscuro por defecto, brillos violeta, degradados, iconos de destellos y etiquetas "AI" por todas partes,
titular pequeño, demasiado formulario en la primera pantalla). Objetivo: una herramienta con personalidad propia,
segura y sobria — inspirada en el espíritu de Klap, **sin copiar** su marca, textos ni maquetación literal.

## Decisiones
- **Tema claro por defecto** en toda la app (fondo `#FFFFFF`/`#FAFAF9`, texto casi negro `#0A0A0B`, grises
  cálidos, violeta `#7C3AED` solo como acento puntual). El **editor de clips se queda en oscuro** (mejor para
  juzgar vídeo). El modo oscuro global sigue disponible como opción.
- **Navegación superior** (sin sidebar): logo Clipper a la izquierda; Projects · Library · Queue · Templates en
  el centro; estado del backend + Settings a la derecha. En móvil, menú compacto.
- **Inicio = hero**: titular enorme y compacto (2 líneas, ~88–112 px desktop, peso 800, interletrado negativo),
  con **miniaturas reales incrustadas en el texto**: una miniatura horizontal de un vídeo fuente del usuario
  (con su duración, p. ej. "2h49") y una miniatura vertical de uno de sus clips (con subtítulo quemado), y una
  palabra en violeta. Si el usuario aún no tiene proyectos, las miniaturas se sustituyen por formas neutras
  ilustrativas (no imágenes falsas). Subtítulo de una línea. **Una sola barra**: "Paste a YouTube link or drop a
  video" + botón negro "Generate". Debajo, una línea discreta: "Runs on your Mac · free · no uploads".
  Instrucciones IA, tramos opcionales, lote de URLs y ajustes avanzados aparecen **después** de pegar el enlace
  / soltar el archivo (revelado progresivo), no antes.
- Debajo del hero: proyectos recientes en tarjetas sobrias con miniatura grande.

## Lenguaje visual
- Tipografía: una sans geométrica con carácter para titulares y UI (p. ej. Poppins/"Plus Jakarta Sans"-like
  vía next/font; elegir una OFL y usarla con criterio), números tabulares para tiempos.
- Sin degradados decorativos, sin brillos, sin glassmorphism. Sombras suaves y amplias solo en el elemento
  principal (la barra de entrada). Bordes finos `#E7E5E4`. Radios generosos (12–16 px; botones 10–12 px).
- Botón primario **negro** (no violeta); violeta solo para: palabra destacada del hero, estados activos, foco,
  puntuaciones altas.
- Iconos Lucide con moderación; **eliminar** destellos/"sparkles" decorativos y la mayoría de badges "AI"
  (mantener solo donde aporta información, p. ej. "AI hook" en el editor).
- Mucho aire: contenedor máx. ~1200 px, ritmo vertical amplio.
- Microinteracciones discretas (150–200 ms), sin animaciones llamativas.

## Lo que NO se hace
- Nada de prueba social inventada ("Trusted by…", logos de empresas, contadores de usuarios).
- Nada de copiar el logo, colores exactos o textos de Klap.

## Aplicación en Clipper

- DM Sans variable (licencia OFL) se distribuye con el frontend mediante `next/font/local`. El titular usa el peso 800 y los tiempos usan cifras tabulares.
- El titular «Long videos into shorts.» muestra el fotograma del clip vertical junto al de su proyecto de origen. La duración corresponde al vídeo original. Cada hueco usa guías de encuadre neutras mientras carece de una imagen disponible.
- La barra admite teclado, selector de archivo y arrastre desde Finder. Al pegar varias URL en líneas separadas aparece la revisión del lote.
- La preferencia de tema se conserva en el navegador. El fondo oscuro del editor abarca la navegación y los diálogos abiertos sobre el vídeo.

[Capturas de referencia en escritorio y móvil](docs/screenshots/README.md)
