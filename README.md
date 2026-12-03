# ScreenWatch

Vigila una **pantalla**, una **ventana del navegador** o un **vídeo** y va
detectando en tiempo real las palabras que aparecen. Está pensado para
concursos de televisión del tipo «completa la frase»: cuando en pantalla sale
la pista (por ejemplo la terminación **`ETE`** en rojo), la app la aísla, la
lee y propone palabras que podrían completarla (`JUGUETE`, `PAQUETE`,
`BILLETE`…).

## Versión autónoma (recomendada)

Si solo quieres **usar** la app, descarga el ZIP autónomo y descomprímelo:
**no hace falta instalar Python ni Tesseract**. Ya incluye el intérprete, las
librerías y el motor OCR.

**[Descargar ScreenWatch_Autonomo.zip](https://github.com/dallinacv2/ScreenWatch/releases/download/v1.0.0/ScreenWatch_Autonomo.zip)** (139 MB)

1. Descomprime la carpeta `ScreenWatch` (por ejemplo en `C:\ScreenWatch`).
2. Abre el vídeo en el navegador.
3. Doble clic en **`EJECUTAR.bat`**.
4. Elige la ventana del navegador (≥ 700 px de ancho), deja **Solo pistas** y
   **Color: Rojo**, y pulsa **Iniciar**.

> Windows puede avisar de que el `.exe` no tiene firma digital: pulsa
> **Más información → Ejecutar de todas formas**.

## Qué hace

- **OCR general**: lee el texto normal de la pantalla con Tesseract.
- **Detector de pistas**: aísla el texto **de color vivo** (rótulos, letras
  grandes, una o varias letras) y lo lee aparte, aunque se esté moviendo por
  la pantalla. Puede buscar **cualquier color** o uno concreto (rojo, verde,
  azul, amarillo…). Reconoce las letras por su **silueta** al instante y deja
  el OCR de Tesseract como respaldo en segundo plano, así que no frena el
  análisis.
- **Seguimiento**: exige que una palabra se vea varias veces antes de
  anunciarla, para no llenar el registro de ruido.
- **Sugerencias**: dada una terminación como `ETE`, propone palabras del
  español que acaban así.
- **Guardado**: exporta un CSV con las detecciones y un resumen legible.

## Requisitos (solo si ejecutas desde el código fuente)

> La **versión autónoma** ya trae todo esto dentro. Esta sección es para
> ejecutar `screenwatch.py` directamente con Python.

1. **Python 3.10+**.
2. **Tesseract OCR** instalado. En Windows:
   ```powershell
   winget install --id UB-Mannheim.TesseractOCR -e --source winget
   ```
3. Las dependencias de Python:
   ```powershell
   python -m pip install -r requirements.txt
   ```
4. Los modelos de idioma en la carpeta `tessdata/` del proyecto
   (`eng.traineddata` y `spa.traineddata`). Si no están, cópialos desde la
   instalación de Tesseract, por ejemplo:
   ```powershell
   Copy-Item "C:\Program Files\Tesseract-OCR\tessdata\eng.traineddata" .\tessdata\
   Copy-Item "C:\Program Files\Tesseract-OCR\tessdata\spa.traineddata" .\tessdata\
   ```

## Uso

### Vigilar la pantalla en vivo

```powershell
python screenwatch.py live
```

o haz doble clic en **`iniciar_vivo.bat`**.

> **Lo más rápido (vídeo sin fin, solo pistas):** doble clic en el acceso
> directo del escritorio **«ScreenWatch - Solo pistas»** (o en
> `iniciar_solo_pistas.bat`). Se abre la app en modo «Solo pistas» y te
> pregunta qué ventana seguir; al elegirla, **empieza a vigilar sola**.

En la ventana puedes:

- **Seleccionar región**: arrastra con el ratón para delimitar la zona.
- **Elegir ventana…**: sigue automáticamente una ventana (ideal para el
  navegador o el reproductor de vídeo).
- **FPS**: frecuencia de análisis (0,5–10; por defecto **5**). Más FPS = más
  reactivo pero más carga de CPU.
- **Pistas de color**: activa/desactiva el detector de texto de color.
- **Solo pistas**: si lo dejas marcado (por defecto), **no** hace OCR del
  texto general y solo muestra las pistas. Es lo recomendado para un vídeo
  que se reproduce sin parar y solo te interesan las pistas.
- **Color de pista**: `Rojo` (por defecto y el más rápido) o `Cualquiera`
  (prueba todos los colores). Si el programa cambia el color de la pista entre
  rondas, deja `Cualquiera`; si la pista es de un color fijo, elígelo: va más
  rápido y falla menos. `Cualquiera` tarda 2-4 s por fotograma y puede
  perderse una pista muy breve.
- **Confianza**: umbral mínimo del OCR general (no afecta al modo «Solo pistas»).
- **Iniciar / Detener**, **Probar captura**, **Guardar** (CSV + resumen), **Compartir…**, **Copiar**, **Limpiar**.

> **Vídeo sin fin, solo pistas (lo más simple):** abre el vídeo en el
> navegador, pulsa **Elegir ventana…** y selecciónalo, deja **Solo pistas** y
> **Color: Rojo** (o el color de la pista) marcados, y pulsa **Iniciar**. La
> app se queda corriendo indefinidamente y cada pista se va apuntando en
> `pistas.txt` y como recorte JPG en `pistas/`. Pulsa **Detener** cuando
> quieras parar.

> **¿Todavía no ha salido la pista?** Es normal que `pistas.txt` solo tenga
> la cabecera: no se apunta nada hasta que aparece una pista. Para comprobar
> que la app está viendo bien el vídeo, pulsa **«Probar captura»**: muestra
> en la vista previa lo que captura ahora mismo y te dice si ve alguna pista.
> También guarda `ultima_vista.jpg` cada 30 s en la carpeta de la sesión.

Las pistas de color se muestran en **rojo** en el registro (indicando el
color real detectado) y con un aviso sonoro; debajo aparecen las posibles
completaciones.

### Usar con una ventana de navegador (en vivo)

1. Abre el navegador con el vídeo/trivia y deja la ventana **visible** (no la
   tapes con otras).
2. En ScreenWatch pulsa **Elegir ventana…** y selecciona la ventana del
   navegador (por ejemplo `… - YouTube - Brave`).
3. Marca **Seguir ventana** (se activa al elegirla) para que la captura se
   adapte si la mueves o cambias de tamaño.
4. Pulsa **Iniciar**.

> La captura es de pantalla: si la ventana queda tapada por otra, se captura
> lo que esté encima. Mantenla al frente o maximizada para mejores resultados.

### Dónde se guardan las pistas (para ir verificando)

Cada vez que pulsas **Iniciar** se crea una carpeta de sesión en
`output/live_<fecha_hora>/` y las pistas se van guardando **en tiempo real**:

- `pistas.txt` — **texto**: una línea por pista (`tiempo;texto;confianza;color;imagen`).
- `pistas/pista_<tiempo>_<TEXTO>_<conf>.jpg` — **imagen** recortada de la pista.
- `ultima_vista.jpg` — lo último que vio la app (se actualiza cada 30 s);
  sirve para comprobar que la región es la correcta aunque no haya pistas.
- Al pulsar **Guardar** se añaden además `detecciones.csv` (todas las
  detecciones) y `resumen.txt` (resumen legible + completaciones).

Así puedes abrir `pistas.txt` y la carpeta `pistas/` mientras la app sigue
vigilando, para comprobar qué está detectando.

Para abrirlas sin buscar la ruta:

- Botón **«Ver pistas»** en la app → abre la carpeta de la sesión actual.
- Acceso directo **«ScreenWatch - Ver pistas»** del escritorio (o
  `ver_pistas.bat`) → abre `output/`, donde están todas las sesiones
  `live_<fecha_hora>/`.

### Si una sesión no detecta nada

1. **¿Ya había salido la pista?** Antes de que aparezca, la app no apunta
   nada (es lo normal). Espera al momento de la pista.
2. **Mira `ultima_vista.jpg`** en la carpeta de la sesión: si no se ve el
   vídeo, la región elegida no era la correcta.
3. Pulsa **«Probar captura»**: te muestra lo que ve la app en ese instante y
   si hay alguna pista visible.
4. Deja **«Solo pistas»** y el **color de la pista** (por defecto `Rojo`)
   marcados, y elige la **ventana del navegador** con **Elegir ventana…**
   (mejor que toda la pantalla, sobre todo si el vídeo está en otro monitor).
5. Si la pista es pequeña, agranda la ventana del navegador o pon el vídeo a
   pantalla completa: cuanto más grandes sean las letras, mejor las lee el OCR.

### Compartir las pistas (verlas desde otro sitio)

Pulsa **«Compartir…»** en la app. Hay tres opciones:

| Opción | Qué hace | Cuándo usarla |
|---|---|---|
| **Enlace público (internet)** | Crea una página web con las pistas y un enlace `https://….trycloudflare.com` (sin cuenta). Se copia al portapapeles. | Verlo desde el móvil con datos u otra red. |
| **Red local (misma wifi)** | Enlace `http://<tu-ip>:<puerto>` para el móvil u otro PC en la misma wifi. | Estás en casa y no quieres depender de internet. |
| **Copiar a OneDrive** | Copia la sesión a `OneDrive\ScreenWatch\<sesión>` (sin el vídeo grande). | Quieres la carpeta permanente y abrirla con la app de OneDrive. |

La página muestra todas las sesiones, las pistas en una tabla y los recortes
de imagen, y **se actualiza sola cada 15 segundos**: mientras la app vigila,
las pistas nuevas aparecen sin hacer nada.

- **OneDrive en tiempo real**: marca **«Sincronizar con OneDrive en tiempo
  real»** y cada pista nueva se copia sola a `OneDrive\ScreenWatch\…`. Podrás
  abrir la carpeta desde la app de OneDrive en el móvil o en onedrive.com,
  sin enlaces que caduquen.
- **Enlace de OneDrive**: en el Explorador, clic derecho en
  `OneDrive\ScreenWatch\<sesión>` → **Compartir** → **Copiar vínculo**.

> El enlace público lo puede abrir cualquiera que lo tenga: pulsa
> **«Detener»** al terminar. El enlace cambia cada vez que vuelves a empezar.

> **Si el enlace público no abre en este PC**: algunos routers no resuelven
> `*.trycloudflare.com`. La app lo detecta y te avisa. En ese caso usa
> **«Abrir en este PC»** (funciona siempre) y, en el móvil, **datos móviles u
> otra red** (no la misma wifi) o **OneDrive**.

También desde la consola:

```powershell
python screenwatch.py share --public --open   # enlace público
python screenwatch.py share --lan --open      # solo red local
```

o doble clic en **`compartir_pistas.bat`** / acceso directo
**«ScreenWatch - Compartir pistas»**. La primera vez descarga
`cloudflared.exe` (~55 MB) en `bin/`; después ya no hace falta.

### Analizar un vídeo

```powershell
python screenwatch.py video "C:\ruta\al\video.mp4"
```

o arrastra el vídeo sobre **`analizar_video.bat`**.

Opciones útiles:

| Opción | Descripción |
|---|---|
| `--fps 2` | Fotogramas por segundo a analizar (por defecto 2). |
| `--generic-fps 1` | FPS del OCR de texto general (el detector de pistas va a `--fps`). |
| `--region x,y,ancho,alto` | Analiza solo una región del vídeo. |
| `--lang eng` / `spa` / `eng+spa` | Idioma(s) de Tesseract (por defecto `eng`). |
| `--min-conf 65` | Confianza mínima del OCR general. |
| `--no-clues` | Desactiva el detector de pistas. |
| `--clue-color auto` | Color de la pista: `auto` (cualquiera) o `rojo`, `naranja`, `amarillo`, `verde`, `cian`, `azul`, `morado`, `magenta`; combínalos con comas. |
| `--no-annotate` | No genera el vídeo anotado (más rápido). |
| `--max-width 1280` | Ancho máximo del vídeo de salida. |
| `--preview` | Muestra el vídeo mientras se procesa (tecla Q para salir). |

Los resultados se guardan en `output/<nombre_del_video>/`:

- `annotated.mp4` — vídeo con las cajas y las pistas marcadas.
- `detecciones.csv` — todas las detecciones con tiempo y posición.
- `resumen.txt` — resumen legible y posibles completaciones.
- `clues/` — recortes de cada pista y una hoja de contactos.

## Cómo funciona por dentro

```
sw/core.py     OCR (Tesseract), detector de pistas de color, seguimiento,
               sugerencias, anotación y guardado.
sw/capture.py  Captura de pantalla (mss), listado de ventanas de Windows y
               selector de región con el ratón.
sw/live.py     Interfaz de escritorio (Tkinter) en tiempo real.
sw/share.py    Página web de pistas, enlace público (Cloudflare) y OneDrive.
sw/video.py    Procesador de archivos de vídeo.
screenwatch.py Punto de entrada de la línea de comandos.
```

El detector de pistas:

1. Convierte el fotograma a HSV y aísla cada **color vivo** con su banda de
   tono (rojo, naranja, amarillo, verde, cian, azul, morado, magenta). Así un
   rótulo verde no se mezcla con la decoración roja.
2. En el rojo exige además **rojo puro de rótulo** (brillante, con verde y
   azul casi nulos). Una caja de regalo, una casa decorativa, una prenda o la
   piel también son rojizas, pero con sombras: se descartan sin gastar OCR.
   En **naranja y amarillo** se exige un color **vivo y plano** (saturación y
   brillo altos): así no cuelan la piel, la madera ni los tonos apagados del
   decorado.
3. Agrupa solo las manchas que parecen **letras de la misma palabra**
   (alturas parecidas, misma línea, relleno suficiente y una separación menor
   que ~0,6 veces la altura). Así un adorno rojo cercano no se pega a la pista
   y no salen textos inventados. Admite letras sueltas y palabras de varias
   letras. Si la palabra está **cortada por el borde** de la pantalla no se
   descarta: se marca como parcial y se le exige algo más de claridad. Si el
   trozo visible de una letra es tan pequeño que no se reconoce con seguridad,
   se descarta antes que inventar una letra (una `G` cortada se leía `I`).
4. Reconoce cada letra **por su silueta** comparándola con tipografías
   gruesas (y con las formas reales que va aprendiendo del propio juego). La
   compara de dos maneras: con su **proporción real** y **estirada a un
   cuadrado**, y también con el **trazo adelgazado**. Esto último es clave:
   las letras del programa son mucho más gruesas que las tipografías normales
   y una **`S` casi maciza** se confundía con una `B` o un `9`. Es cuestión de
   milisegundos y se prueba en todos los fotogramas. El **OCR de Tesseract**
   queda como respaldo y se ejecuta en un **hilo de fondo**: el bucle sigue
   analizando mientras llega la lectura, y las zonas que no cambian (logos
   fijos) se leen una vez y se reutilizan. Solo se aprende una letra suelta
   cuando el OCR está **muy seguro (≥ 95 %)**, para que un adorno mal leído no
   contamine las plantillas.
5. Pasa el resultado por el **seguimiento**: una pista debe **moverse** al
   menos 8 px desde donde apareció (o ser claramente nueva) para anunciarse,
   de modo que los logos y carteles fijos no cuentan. Las palabras de dos o
   más letras se anuncian al primer avistamiento si la lectura es **muy clara
   (≥ 90 %)**; las letras sueltas siempre piden **dos avistamientos**, porque
   un adorno del decorado puede parecerse a una letra. Las barras sueltas
   (`I`, `1`) piden tres y más parecido.
6. **Ignora los textos fijos del plató** (logos, carteles, marcadores): un
   texto que lleva mucho tiempo seguido en pantalla se marca como parte del
   decorado y no se vuelve a anunciar. Solo se anuncian los textos que
   **acaban de aparecer o se mueven**, y la misma pista no se repite durante
   90 s. Si en un mismo fotograma aparecen dos manchas con el mismo texto en
   sitios distintos (por ejemplo el marcador fijo y una letra suelta), no se
   suman: se tratan como objetos distintos. Y si la misma pista se lee de dos
   formas casi idénticas en pocos segundos (`LI` y `LJ`, `ME` y `HE`), la
   segunda no se anuncia: es la misma pista con una letra mal leída.

## Limitaciones

- El OCR depende mucho de la calidad de la imagen y del tamaño del texto.
  Textos pequeños o con mucho movimiento pueden perderse.
- El detector de pistas busca **texto grande y de color vivo**. Con
  `Cualquiera` puede aparecer algún falso positivo en pantallas muy coloridas;
  en ese caso elige el **color exacto** de la pista para reducirlo. `Rojo`
  (opción por defecto) es además el modo más rápido.
- El OCR de Tesseract tarda unos **0,5-1 s por forma**. Por eso el detector
  reconoce primero por silueta (milisegundos) y manda el OCR a un hilo de
  fondo; en vivo la app pide **5 FPS por defecto** (hasta 10). En PCs muy
  lentos la captura puede no llegar a esa cifra. `Cualquiera` prueba los ocho
  colores y es bastante más lento (2-4 s por fotograma), así que puede
  perderse una pista muy breve.
- La ventana vigilada debe medir **al menos ~700 px de ancho**. Por debajo de
  ~640 px las letras quedan demasiado pequeñas y el OCR falla.
- Los **logos y carteles fijos** del plató se ignoran tras unos segundos; aun
  así, al principio de cada sesión puede aparecer alguno una vez. Si hay
  mucho ruido, elige el **color exacto** de la pista (por ejemplo `Rojo`).
- En modo en vivo, una ventana que se mueve o cambia de tamaño puede hacer
  que la captura falle puntualmente; la app lo avisa en el registro.
- El enlace público es temporal (cambia al reiniciar) y accesible por quien
  lo tenga. Algunos routers no resuelven el dominio del túnel; en ese caso
  usa datos móviles, la red local o OneDrive.
- La sincronización con OneDrive copia los archivos de pistas, no el vídeo
  anotado grande; OneDrive debe estar en marcha para subirlos.

## Prueba de regresión con el clip

Para validar cualquier cambio **sin esperar a que salga una pista en vivo**:

```powershell
python tests/test_clip_regresion.py "C:\ruta\clip_20261125_223254.mp4"
```

o doble clic en **`probar_clip.bat`**. Comprueba que en el clip se detectan
**`ME`** y **`LI`**, que las letras sueltas (`A`, `L`, `I`, `CH`, `LA`, `ME`,
`U`, `H`, `R`, `QU`, `UN`, `S`) se leen cuando se mueven y se rechazan cuando
están quietas, que la **`S`** del vídeo nuevo se detecta a 5 FPS y a 2 FPS, y
que no salen los falsos positivos típicos (cartel rojo, barra de progreso y
prenda roja). Si no encuentra el vídeo nuevo, esa comprobación se omite sin
hacer fallar el resto.

También hay una evaluación rápida por ventanas de tiempo, con el ritmo real
del modo en vivo:

```powershell
python tests/eval_clip.py "C:\ruta\clip_20261125_223254.mp4" --fps 5 --async
```

## Resultado con el vídeo de ejemplo

Con `2026-11-24 21-57-17.mp4` (74 s, 1280×720) la app detecta la pista roja
**`ETE`** entre los segundos **~42,5 y ~48** mientras se mueve por la
pantalla, y propone completaciones como **JUGUETE**, **PAQUETE**, **BILLETE**,
**COHETE** o **SIETE**.

Con el clip `clip_20261125_223254.mp4` (61 s, 1920×1080, rótulo rojo que entra
por la izquierda) y el modo **`Rojo`** la app anuncia **`ME`** (93-95 %) y
**`LI`** (88-95 %) y descarta el marcador de arriba a la izquierda, la caja de
regalo dorada, la casita roja de la pared, la piel y la ropa. Se ha validado a
**2 FPS** (modo vídeo), **3 FPS** y **5 FPS**, también con **OCR en segundo
plano**: en todos los casos salen solo esas dos pistas, sin duplicados ni
falsos positivos. Para que salga igual, vigila una ventana de **≥ 700 px de
ancho**.

Con el vídeo nuevo `2026-12-02 19-11-51.mp4` (11 s, 1280×720) la pista es una
**`S` roja grande** (≈ 60×60 px) que vuela por la pantalla entre ~0,6 y
~7,2 s. La app anuncia una única pista **`S`** (≈ 95 %) tanto a **5 FPS** como
a **2 FPS** (modo vídeo) y no confunde con ella el marcador fijo de arriba a
la derecha ni el icono rojo que lo acompaña. Antes de este ajuste la `S`,
casi cuadrada y muy gruesa, se leía como `B`, `9`, `O` o `Q`; se corrigió
comparando también la silueta **estirada a cuadrado** y con el **trazo
adelgazado**, y dando prioridad a las letras sobre los dígitos.
