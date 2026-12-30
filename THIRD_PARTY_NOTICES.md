# Third-Party Notices

Remux Automation uses and integrates with the following third-party software components.

## PySide6 / Qt 6 (LGPLv3)

- **License**: GNU Lesser General Public License v3.0 (LGPLv3).
- **Usage**: Desktop graphical interface (`QtCore`, `QtGui`, `QtWidgets`).
- **Distribution note**: Packaged in `--onedir` mode so Qt and PySide6 shared libraries remain dynamically linked inside `_internal/` and can be replaced independently in accordance with LGPLv3 obligations.

## FFmpeg and FFprobe (Not Bundled by Default — Option A)

- **Default distribution**: `RemuxAutomation.exe` does **not** embed `ffmpeg.exe` or `ffprobe.exe` inside the executable or default bundle.
- **Runtime lookup order**:
  1. `./bin/ffmpeg.exe` and `./bin/ffprobe.exe` adjacent to `RemuxAutomation.exe`.
  2. Custom executable paths configured by the user in `%APPDATA%\RemuxAutomation\config.json` (via the **Configurar FFmpeg** dialog).
  3. System `PATH`.
- **Optional redistribution guidance**:
  - **Recommended (LGPLv2.1+)**: Because Remux Automation performs lossless stream copying (`-c copy`) and text-only `mov_text -> srt` conversion, it does not require GPL encoders such as `libx264` or `libx265`. If you choose to distribute binaries in `./bin/`, prefer official LGPL builds compiled without `--enable-gpl` and `--enable-nonfree`.
  - **GPLv3 builds**: Builds compiled with `--enable-gpl --enable-version3` (such as `gyan.dev` `full_build`) are licensed under GPLv3. Distributing those binaries requires complying with GPLv3 obligations, including providing the license text and corresponding FFmpeg source code or written source offer.

## Python Runtime

- **License**: Python Software Foundation License v2 (PSF-2.0).
- **Usage**: Embedded Python runtime required by the frozen Windows distribution.

## PyInstaller Bootloader

- **License**: GNU General Public License v2.0 with the PyInstaller Bootloader Exception.
- **Usage**: Windows executable bootloader used to launch the packaged application.
