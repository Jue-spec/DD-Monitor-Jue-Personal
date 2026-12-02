# Windows portable package

Extract the entire ZIP into a writable folder. Run `DDMonitor.exe` from that folder. The executable, `_internal`, `utils` and `libmpv-2.dll` belong together. No installer or separate Python installation is required.

The application creates local settings when you change options or add rooms. Account data stays in the extracted copy's settings. The distributed ZIP starts with no DD Monitor settings, saved rooms or login.

## Source and component notices

The source for this build is the GitHub Release's tagged source archive. The application retains the original [LGPL 2.1 license](LICENSE). Third-party notices and the build's Python dependency versions are in the ZIP's `licenses` folder.

- [CPython 3.11.9 source](https://www.python.org/downloads/release/python-3119/)
- [PyInstaller 6.22.3 source](https://github.com/pyinstaller/pyinstaller/tree/v6.22.3)
- [Qt 6.12.1 corresponding source](https://download.qt.io/archive/qt/6.12/6.12.1/single/qt-everywhere-src-6.12.1.tar.xz) and [PySide/Shiboken 6.12.1 source](https://code.qt.io/cgit/pyside/pyside-setup.git/tag/?h=v6.12.1)
- [libmpv Windows build](https://github.com/shinchiro/mpv-winbuild-cmake/releases/tag/20261111), [build scripts and patches](https://github.com/shinchiro/mpv-winbuild-cmake/tree/bda10a2816ce9908d419b3f4b564227330457e76), [build workflow](https://github.com/shinchiro/mpv-winbuild-cmake/actions/runs/42927840447), [mpv source](https://github.com/mpv-player/mpv/tree/bcde6b93cc) and [FFmpeg source](https://github.com/FFmpeg/FFmpeg/tree/cd4e96eb3)

The Qt libraries and libmpv are packaged as separate dynamic libraries. You can replace them with compatible builds.

## Build

From the tagged source on Windows x64, install the Python 3.11 dependencies in `requirements.txt`. Run `python -m PyInstaller --noconfirm DDMonitor.spec`. Copy the checked-in runtime assets from `utils` into `dist/DDMonitor/utils` (`ascii.txt`, `danmu.png`, `help.html`, `qdark.qss`, `splash.jpg` and `vtb.csv`) and place the matching x64 `libmpv-2.dll` beside the executable. Package the whole output directory from a clean build and include its notices. Launch a separate extracted copy for testing so generated settings and logs stay out of the distributable.
