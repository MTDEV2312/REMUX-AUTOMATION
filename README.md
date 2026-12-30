# Remux Automation

Aplicación de escritorio para Windows (Python + PySide6 + FFmpeg/FFprobe) que combina el video original de alta resolución (1080p) con una pista de audio seleccionada de otra fuente en un contenedor **MKV** mediante copia directa de flujos (`-c copy`), sin recodificar el video ni el audio, y con validación estructural posterior automática.

- Conserva el video original 1080p bit a bit (verificado con `streamhash` SHA-256).
- Conserva todas las pistas de audio originales, subtítulos compatibles, adjuntos, capítulos y metadatos del archivo principal.
- Exige selección manual explícita de la pista secundaria (no asume que `spa` equivalga a Español Latino).
- Protege las fuentes originales y evita sobrescribir archivos finales sin confirmación.

---

## Inicio rápido

### Opción 1: Ejecutable compilado (Windows 10/11)

Ejecute:

```powershell
dist\RemuxAutomation\RemuxAutomation.exe
```

> **Importante:** No ejecute `build\remux_automation\RemuxAutomation.exe`. La carpeta `build\` es caché intermedia de compilación y no contiene `_internal\python314.dll`. Si traslada la aplicación a otra ubicación, copie o mueva siempre la carpeta completa `dist\RemuxAutomation\`.

### Opción 2: Ejecución desde código fuente

Requisitos: Windows 10/11 (x64), Python 3.12+ (verificado en Python 3.14.5), FFmpeg y FFprobe.

```powershell
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install --only-binary :all: -r requirements.txt
.venv\Scripts\python.exe main.py
```

---

## Configuración de FFmpeg y FFprobe (Opción A)

La aplicación no incrusta binarios de FFmpeg dentro del ejecutable. Los localiza automáticamente en este orden:

1. Carpeta local `./bin/` junto a `RemuxAutomation.exe` (o en la raíz del proyecto en modo desarrollo).
2. Ruta personalizada configurada en el botón **Configurar FFmpeg** (guardada en `config.json`).
3. Variable de entorno `PATH` del sistema Windows.

Si redistribuye la carpeta con binarios en `./bin/`, revise las condiciones de licencia en `THIRD_PARTY_NOTICES.md`:
- Para remux `-c copy` y conversión de subtítulos `mov_text -> srt` no se requieren codificadores GPL (`libx264`/`libx265`), por lo que se recomiendan builds **LGPLv2.1+**.
- Si incluye builds **GPLv3** (como `gyan.dev` `full_build`), debe cumplir las obligaciones de distribución de GPLv3.

---

## Guía de uso

1. Abra **Remux Automation**.
2. En **1. Selección de archivos fuente**, seleccione el **Archivo principal (1080p / Video)** y el **Archivo secundario (Audio Latino)**.
3. Revise el panel **2. Información multimedia** (resolución real analizada con FFprobe, códec, FPS, duración, pistas, subtítulos y adjuntos).
4. En **3. Selección manual de pista de audio secundaria**, haga clic explícitamente en la fila de la pista deseada. Ajuste si corresponde:
   - **Nombre de la pista** (por defecto: `Español Latino`).
   - **Idioma (ISO 639-2)** (por defecto: `spa`).
   - **Pista predeterminada** (`Sí`/`No`). Cuando se marca como predeterminada, la aplicación desactiva únicamente el bit `default` en las pistas de audio originales para evitar banderas `default` duplicadas en MKV.
5. Revise el diagnóstico de **4. Sincronización de audio** y, si conoce un desfase constante, introduzca el ajuste en milisegundos.
6. Defina carpeta y nombre `.mkv` en **5. Destino de salida (MKV)**.
7. Pulse **Iniciar Remux**. Confirme cualquier diálogo de advertencia temporal o sobrescritura si aparece.
8. Observe el avance en la barra de progreso y en el panel de actividad. Puede cancelar de forma controlada con **Cancelar**; los temporales incompletos se eliminan automáticamente.
9. Al finalizar, compruebe el resumen de validación y use **Abrir carpeta de salida** para reproducir el MKV resultante.

### Estados visuales de la interfaz

| Estado | Significado |
|---|---|
| `Sin archivo seleccionado` | Estado inicial sin fuentes cargadas. |
| `Analizando` | Inspección `FFprobe` en segundo plano (`QThread`). |
| `Pendiente de revisión` | Faltan datos obligatorios o selección manual de pista. |
| `Listo para procesar` | Validaciones listas para iniciar el remux. |
| `Procesando` | `FFmpeg` en ejecución con progreso en vivo. |
| `Cancelando` | Cancelación cooperativa enviada al proceso `FFmpeg`. |
| `Cancelado` | Operación interrumpida y archivo temporal eliminado. |
| `Finalizado` | Archivo temporal validado y promovido atómicamente al destino. |
| `Error` | Fallo de validación o ejecución; el panel detalla la causa. |

---

## Sincronización y ajuste manual

Antes del remux, `SyncChecker` evalúa duraciones, FPS y proporciones temporales:

| Diagnóstico | Condición típica | Acción requerida |
|---|---|---|
| `NONE` | Diferencia `<= 0.5 s` y FPS compatibles | Remux directo (`OK`). |
| `CONSTANT_OFFSET` | Diferencia `0.5 s – 15 s` con mismo FPS | Sugiere ajuste manual en `ms`; exige confirmación si `> 2.0 s`. |
| `DURATION_MISMATCH` | Diferencia `15 s – 90 s` (créditos o cabecera) | Exige confirmación explícita. |
| `SPEED_DIFFERENCE` | Deriva de FPS (ej. `23.976` vs `25.000` PAL) | Alerta crítica: un desplazamiento fijo en `ms` **no** corrige deriva progresiva bajo `-c copy`. |
| `EDITION_DIFFERENCE` | Diferencia `> 90 s` o `> 2 %` en metraje largo | Alerta crítica: posibles cortes o escenas distintas (ej. Theatrical vs Extended). |

### Cómo funciona el ajuste manual (`ms`)

- **Valor positivo (`offset_ms > 0`):** aplica `-itsoffset <seg>` antes de la entrada secundaria para retrasar el audio.
- **Valor negativo (`offset_ms < 0`):** aplica `-ss <abs_seg>` antes de la entrada secundaria para recortar su inicio, manteniendo el video 1080p en `PTS = 0.000` sin congelamiento inicial. Bajo `-c copy`, el corte se alinea al borde de paquete del códec de audio (aprox. 21–32 ms).

---

## Validación post-remux

El motor escribe siempre en un archivo temporal hermano (`.<nombre>.<id>.tmp.mkv`) dentro de la carpeta destino (verificando espacio libre con margen `1.05x`). Antes de promoverlo con `os.replace`, `OutputValidator` ejecuta `FFprobe` y verifica 8 comprobaciones:

1. `file_exists`: existencia y tamaño `> 0`.
2. `container_mkv`: contenedor `matroska`.
3. `video_integrity`: códec, resolución y FPS coincidentes con el archivo principal.
4. `original_audio_tracks`: conteo, códec, canales, frecuencia e idioma preservados.
5. `new_audio_track`: presencia y parámetros técnicos de la pista incorporada.
6. `new_audio_metadata`: idioma, título y unicidad del flag `default`.
7. `subtitles`: cantidad y códecs esperados (`mov_text` convertido a `subrip`/`srt`).
8. `duration_coherence`: duración dentro de `±2.0 s` respecto a la esperada.

Si falla una comprobación crítica (aunque `FFmpeg` retorne código `0`), el archivo temporal **no** se promueve al destino final y se conserva en disco para diagnóstico cuando no está vacío.

---

## Arquitectura del proyecto

```text
remux-automation/
├── main.py                  # Punto de entrada (bootstrap GUI + flag --smoke-test)
├── requirements.txt         # Dependencias: PySide6, pytest, pyinstaller
├── remux_automation.spec    # Especificación de empaquetado PyInstaller (Opción A)
├── THIRD_PARTY_NOTICES.md   # Avisos de licencias de terceros
├── app/                     # Coordinación Qt: state.py, workers.py (QThread), controller.py
├── ui/                      # Widgets PySide6 (sin imports de core ni subprocess)
├── core/                    # Lógica multimedia pura (sin PySide6)
│   ├── ffprobe_manager.py
│   ├── ffmpeg_manager.py
│   ├── media_analyzer.py
│   ├── track_manager.py
│   ├── sync_checker.py
│   ├── remux_engine.py
│   └── output_validator.py
├── models/                  # Dataclasses tipadas: media_track, media_file, remux_job
├── utils/                   # file_utils, logger, config (JSON), history (JSON)
├── resources/icons/         # Iconos de aplicación (.svg y .ico)
└── tests/                   # Fixtures sintéticos lavfi y suite pytest (90 pruebas)
```

### Datos persistentes

En Windows, los datos de usuario se almacenan en `%APPDATA%\RemuxAutomation\`:
- `config.json`: últimas carpetas, tema visual (`dark`/`light`), metadatos por defecto, rutas personalizadas de FFmpeg/FFprobe y política de sobrescritura.
- `history.json`: registro cronológico de operaciones ejecutadas (fecha, fuentes, pista elegida, salida, estado, duración y errores).
- `logs\remux_automation.log`: registro rotativo UTF-8 con comandos ejecutados y diagnósticos.

---

## Pruebas automatizadas

La suite genera clips sintéticos controlados con `ffmpeg -f lavfi` dentro de `tmp_path` (`tests/conftest.py`), sin depender de archivos privados del usuario:

```powershell
$env:QT_QPA_PLATFORM="offscreen"
.venv\Scripts\pytest -v
```

Estado verificado: **90 pruebas aprobadas** cubriendo los 15 escenarios obligatorios (1080p simple/múltiple audio, 720p simple/múltiple audio, idioma sin especificar, diferencias de duración, códecs heterogéneos, múltiples subtítulos y `mov_text`, entrada inexistente, salida existente, cancelación en curso, FFmpeg/FFprobe ausentes, desfase temporal `±ms`, diferencias de corte/FPS y verificación SHA-256 bit a bit de no recodificación de video), más rutas Unicode con espacios y caracteres especiales en Windows y frontera arquitectónica `ui/` vs `core/`.

---

## Empaquetado con PyInstaller

Para reconstruir el paquete distribuible `--onedir --windowed`:

```powershell
.venv\Scripts\pyinstaller remux_automation.spec --noconfirm --clean
```

Para comprobar el arranque del ejecutable compilado:

```powershell
$env:QT_QPA_PLATFORM="offscreen"
.\dist\RemuxAutomation\RemuxAutomation.exe --smoke-test
```

El resultado se genera en `dist\RemuxAutomation\` (~111 MB, sin `QtWebEngine` ni `ffmpeg.exe` incrustado).

---

## Solución de problemas

- **`Failed to load Python DLL ... build\remux_automation\_internal\python314.dll`**: está abriendo el ejecutable intermedio en `build\`. Ejecute `dist\RemuxAutomation\RemuxAutomation.exe`.
- **`Python was not found` al ejecutar `python`**: en Windows, `python` puede apuntar al alias vacío de Microsoft Store (`WindowsApps`). Use `py -3` o el intérprete del entorno virtual `.venv\Scripts\python.exe`.
- **Banner "Binarios multimedia incompletos"**: instale FFmpeg/FFprobe en el `PATH` del sistema, copie `ffmpeg.exe` y `ffprobe.exe` en `dist\RemuxAutomation\bin\`, o seleccione sus rutas desde **Configurar FFmpeg**.
- **Subtítulos de MP4/MOV convertidos a `srt`**: el contenedor Matroska no admite `mov_text` por copia directa. La aplicación convierte únicamente ese flujo de texto a `srt` manteniendo video y audio intactos con `-c copy`.
