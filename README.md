# MyMusicPlayer
A local music player for Windows 11 and Fedora Linux, written in Python with Qt (PySide6).
Coded with Claude (Anthropic)

![MyMusicPlayer GUI](Screenshot%20GUI.jpg)

---

## Downloads

| Platform | Package / Link | Notes |
| :--- | :--- | :--- |
| **Windows 11** | [Portable Windows App](https://github.com/user239393/MyMusicPlayer/releases/tag/release) | Release download & Portable App |
| **Fedora (x86_64)** | `MyMusicPlayer_Fedora_x86_64_source.zip` | Source & installer script |

---

## Installation

### Fedora (x86_64)

1. Download `MyMusicPlayer_Fedora_x86_64_source.zip`.
2. Open a terminal in your download folder:

   ```bash
   unzip MyMusicPlayer_Fedora_x86_64_source.zip -d MyMusicPlayer
   cd MyMusicPlayer
   sh install_fedora.sh



## Third-party components
- Python (PSF License), https://www.python.org
- Qt / PySide6 (LGPL-3.0), https://www.qt.io
- FFmpeg, included in Qt Multimedia (LGPL), https://ffmpeg.org
- Mutagen (GPL-2.0-or-later), https://github.com/quodlibet/mutagen
- PyInstaller (GPL with bootloader exception), used only for building
