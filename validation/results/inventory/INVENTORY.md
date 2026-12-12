# Sentinel 0.3.33: dependency inventory

Made by `validation/tools/make_inventory.py` from the program folder's BUILD-MANIFEST.json and the files themselves.

## The build

* Version 0.3.33, commit `dc332299d986d9f3f7e57ff1bc7f61610feed543`, built 2026-12-12T05:21:31Z, uncommitted changes: False.
* Build host: {'os': 'Windows-11-10.0.26300-SP0', 'machine': 'AMD64'}. PyInstaller 6.22.3. Settings: {"mode": "onedir", "upx": false, "console": true, "PYTHONHASHSEED": "0", "SOURCE_DATE_EPOCH": "1797040229"}.
* 1172 files, 356548191 bytes; every file's SHA-256 is in BUILD-MANIFEST.json (`Sentinel.exe about --verify` checks them).

## Components

| Component | Version | Licence | Role |
|---|---|---|---|
| FFmpeg | n9.0.2-48-gd4070a14ce-20261110 | LGPL-3.0-or-later | bundled; configuration recorded in the build manifest; commit d4070a14ce |
| Python | 3.14.3 | PSF-2.0 | frozen into the program folder by PyInstaller |
| OpenSSL | 3.0.18 | Apache-2.0 | behind Python hashlib: SHA-256 of every file and of the recording-log chain |
| SQLite | 3.50.4 |  | the recording log (public domain) |
| zlib | 1.3.1.zlib-ng | Zlib | diagnostic report archives |
| PySide6_Essentials | 6.11.3 |  | runtime (PyPI) |
| altgraph | 0.17.5 |  | build tool (PyPI) |
| packaging | 26.3 |  | build tool (PyPI) |
| pefile | 2024.8.26 |  | build tool (PyPI) |
| pip | 25.3 |  | build tool (PyPI) |
| pyinstaller-hooks-contrib | 2026.10 |  | build tool (PyPI) |
| pyinstaller | 6.22.3 |  | build tool (PyPI) |
| pywin32-ctypes | 0.2.3 |  | build tool (PyPI) |
| setuptools | 84.2.1 |  | build tool (PyPI) |
| shiboken6 | 6.11.3 |  | runtime (PyPI) |
| tzdata | 2025.2 |  | runtime (PyPI) |
| Qt | 6.11.3 | LGPL-3.0-only | Qt modules: qtbase, qttranslations, qtsvg |

## FFmpeg configuration (as recorded)

```
--prefix=/ffbuild/prefix --pkg-config-flags=--static --pkg-config=pkg-config --cross-prefix=x86_64-w64-mingw32- --arch=x86_64 --target-os=mingw32 --enable-version3 --disable-debug --disable-w32threads --enable-pthreads --enable-iconv --enable-zlib --enable-libxml2 --enable-libvmaf --enable-fontconfig --enable-libharfbuzz --enable-libfreetype --enable-libfribidi --enable-lcms2 --enable-vulkan --enable-libdav1d --enable-libvorbis --enable-librav1e --enable-librsvg --disable-libxcb --disable-xlib --disable-libpulse --enable-gmp --enable-lzma --enable-liblcevc-dec --enable-opencl --enable-amf --enable-libaom --disable-avisynth --enable-chromaprint --disable-libdavs2 --disable-libdvdread --disable-libdvdnav --disable-libfdk-aac --enable-ffnvcodec --enable-cuda-llvm --disable-frei0r --enable-libgme --enable-libkvazaar --enable-libaribb24 --enable-libaribcaption --enable-libass --enable-libbluray --enable-libjxl --enable-libmp3lame --enable-libopus --enable-libplacebo --enable-librist --enable-libssh --enable-libtheora --enable-libvpx --enable-libwebp --enable-libzmq --enable-lv2 --enable-libvpl --enable-openal --enable-liboapv --enable-libopencore-amrnb --enable-libopencore-amrwb --enable-libopenh264 --enable-libopenjpeg --enable-libopenmpt --disable-librubberband --enable-schannel --enable-sdl2 --enable-libsnappy --enable-libsoxr --enable-libsrt --enable-libsvtav1 --enable-libtwolame --enable-libuavs3d --disable-libdrm --enable-vaapi --enable-vapoursynth --disable-libvidstab --enable-libvvenc --disable-whisper --disable-libx264 --disable-libx265 --disable-libxavs2 --disable-libxvid --enable-libzimg --disable-libzvbi --extra-cflags=-DLIBTWOLAME_STATIC --extra-cxxflags= --extra-libs=-lgomp --extra-ldflags=-pthread --extra-ldexeflags= --cc=x86_64-w64-mingw32-gcc --cxx=x86_64-w64-mingw32-g++ --ar=x86_64-w64-mingw32-gcc-ar --ranlib=x86_64-w64-mingw32-gcc-ranlib --nm=x86_64-w64-mingw32-gcc-nm --extra-version=20261110
```

Licence check: OK: LGPL-3.0-or-later (complies with the LGPL-only policy)

## Key binaries (SHA-256)

```
447558b7b85731301e04b51ad61a6f0fc1b8d532fd977fbe6924b34b55716d78  Sentinel.exe
23098a6c5b4d5115d6100e566ac5194f5064b2fbbb4b84f55c7f7fc107b16e57  SentinelService.exe
4acaa47f44cb0a153504561f47b6a1cbaabf9170113ced06e28f02a824b3f169  ffmpeg/ffmpeg.exe
91dd7d83009a9f2245b72084b69988637869e4b02cc2b8e3377d75e27209a301  ffmpeg/ffprobe.exe
ecaf63851ef5b77ec84e839bec75421557b4358995dc1c575a1d158ccfcc95fe  tools/sentinel_verify.py
be1017ca4ca8ff837efbb343d5c8f739bd67bd1c43fb41068a539b19357c0213  _internal/python3.dll
1ac15e2224581fc678bbd17728b9aa538d47b891b72c76499ef07e54cd74f151  _internal/python314.dll
e03dd02fdcfb791981c9962827cfcf495f2a47a514c1526efb57f847a9df514a  _internal/libcrypto-3.dll
1e4bc0638682bfcbb36f4465d6a2e9944d917a60f05ecc8ddf9e96847e05e13f  _internal/libssl-3.dll
bf85c9ae8a9eda75ce45dee2d325aabc4426557c5223b38cb4271f860cc808c2  _internal/sqlite3.dll
d4524b261f09806a828c62fc97e8517328b23d65ab87d20706a4bafd86bbf345  _internal/_hashlib.pyd
c6d7bcea0084bcfa3c487bd7040350ee7c77f4108ce74b964f760133b2a7a6b2  _internal/_sqlite3.pyd
22e0a49c520611cc4d64568c947d21971996c26b2aaca619444fb9c3ec420aeb  BUILD-MANIFEST.json
```
