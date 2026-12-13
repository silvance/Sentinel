"""The two test cameras of the administrator rehearsal (development only; they listen on 127.0.0.1).

    python tests/upgrade/admin-rehearsal/cameras.py <ffmpeg.exe> [hours of sound, default 3]

* ``rtsp://127.0.0.1:18554/stream``: stands in for the camera in use before the update (sound not recorded).
* ``rtsp://127.0.0.1:18555/stream``: H.264 pictures and 16 kHz L16 sound, as the SentinelCam is described; for
  practising the camera change and switching sound on after the update. Its sound ends after the hours given.

Runs until it is stopped.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "src"))

from sentinel.sim.rtsp_camera import RtspG711Camera  # noqa: E402

OLD_PORT, NEW_PORT = 18554, 18555


def main() -> int:
    ffmpeg = str(Path(sys.argv[1]).resolve())
    hours = float(sys.argv[2]) if len(sys.argv) > 2 else 3.0
    old = RtspG711Camera(OLD_PORT, "mulaw", ffmpeg, seconds_of_sound=60).start()
    new = RtspG711Camera(NEW_PORT, "l16", ffmpeg, seconds_of_sound=int(hours * 3600)).start()
    ends = time.strftime("%H:%M", time.localtime(time.time() + hours * 3600))
    print(f"camera before the update: {old.url}\ncamera with L16 sound:    {new.url}  (sound until {ends})", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        old.stop()
        new.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
