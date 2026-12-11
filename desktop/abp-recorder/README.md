# ABP Recorder

KDE Plasma (Wayland) tray app for **Agent Bug Protocol**. It keeps the last **120 seconds** of your screen in a rolling **in-memory** buffer. When something breaks, press **Report bug**, trim the clip, write one sentence, and send it to the ABP pipeline:
keyframes → steps (Holo) → live replay by an H agent → verdict → shortest repro → ticket and reply.

Nobody starts recording before a bug happens. This app is already recording when it does.

## Build

```sh
cd desktop/abp-recorder
cmake -S . -B build && cmake --build build -j
```

Requirements: Qt 6 (Widgets, DBus, Network), KPipeWire, and the `ffmpeg` CLI with libx264. KF6GlobalAccel is optional; it adds the global shortcut.

## Run

Reports go to a running ABP server (`uv run abp serve`, `http://localhost:8000` by default).

```sh
./build/abp-recorder                 # tray app
ABP_SERVER=http://host:8000 ./build/abp-recorder   # other server (also QSettings key "server")
```

The tray icon is a hollow grey ring when idle, a red dot while recording, and a grey pause sign when paused. In the menu you will find:

- **Report bug…**. Left-clicking the icon or pressing **Meta+Shift+B** does the same.
- **Start / Pause / Resume recording**
- **Stop recording (discard buffer)**
- **Choose screen or window…**. Forgets the saved choice and asks the portal again.
- **Clear buffer**
- **Retention: 120s**
- **Open dashboard**
- **Quit**

**First run:** choose *Start recording*. KDE shows its screen-sharing dialog once. Pick the screen or window and tick **"Allow restoring on future sessions"**. The app stores the portal's `restore_token` in `~/.config/abp/abp-recorder.conf`. On later launches it starts recording right away with no dialog. To revoke that permission, delete the key or use System Settings → Privacy (Screen sharing).

Optional: if you copy `abp-recorder.desktop` to `~/.local/share/applications/`, the portal can register the app ID `abp-recorder`. KDE's dialog then shows "ABP Recorder" instead of the terminal that launched it. Adjust `Exec=` to your build path first. Without the file, everything still works.

### Dev and test flags

| flag | what it does |
|---|---|
| `--selftest` | Puts 40 s of synthetic frames in the buffer, trims them, and encodes an mp4 in memory. No GUI, no portal. |
| `--selftest --out f.mp4` | Also writes the mp4 to a file so you can check it with `ffprobe`. |
| `--selftest --upload` | POSTs the selftest video to `/reports`. This creates a real job. |
| `--no-capture` | Tray UI only. The app never contacts the screencast portal. |
| `--fake-frames` | Pre-fills the buffer with synthetic frames, for UI testing together with `--no-capture`. |
| `--report-now` | Opens the Report dialog right away. You can bind this to a KDE custom shortcut. |
| `ABP_GRAB_DIALOG=f.png` (env) | Saves a screenshot of the open Report dialog after 1.5 s and quits. Combine with `--report-now --fake-frames --no-capture`, optionally under `QT_QPA_PLATFORM=offscreen`. |
| `--portal-probe` | Creates and closes a ScreenCast session. Shows no UI and captures nothing. |

## How it works

- **Capture:** the app uses the `org.freedesktop.portal.ScreenCast` portal over QDBus. The calls are `CreateSession`, `SelectSources` (monitor or window, embedded cursor, `persist_mode=2`, `restore_token`), `Start` and `OpenPipeWireRemote`. The resulting PipeWire node is read with KPipeWire's `PipeWireSourceStream`. DMA-BUF is disabled, so frames arrive in SHM/memfd buffers, and `PipeWireFrameData::toImage()` handles BGRx/RGBx. The capture covers what you pick in the portal dialog: a whole screen or a single window.
- **Buffer:** a timer samples the latest frame at 3 fps. Frames are downscaled to at most 1280 px wide and JPEG-encoded at q70 into a `std::deque` ring buffer that drops anything older than 120 s. When the screen doesn't change, KWin sends no frames, and the app repeats the previous JPEG instead. Repeated frames share their bytes through Qt implicit sharing.
- **Send:** the JPEGs are piped into `ffmpeg -f image2pipe -framerate 3 -i - … libx264 yuv420p` (even dimensions, `+faststart`). ffmpeg writes into a **memfd**, which it reaches through `/proc/<pid>/fd/<n>`. That is an anonymous in-memory file and never appears on a filesystem. The app then sends a multipart `POST /reports` with `video=abp-recording.mp4` and `complaint`. When it gets `{"job_id"}` back, it opens `<server>/#<job_id>` and shows a notification.

## Privacy model

1. **Memory only.** Frames exist only as JPEG bytes in process memory, for at most 120 s. Nothing is written to disk: no temp files, no cache. The mp4 is built in a memfd.
2. **Nothing leaves without two explicit actions.** You must press *Report bug* and then *Send*. Closing the dialog or pressing *Discard* drops the snapshot.
3. **You see exactly what is sent.** The dialog freezes a copy of the buffer when it opens. You can scrub and trim it, and frames you trim away are greyed out. The dialog states the frame count, duration, size and destination URL. Only the trimmed frames and your sentence are sent: no audio and no metadata.
4. **Always visible, always stoppable.** The red tray dot means recording is on. Plasma also shows its own screen-sharing indicator. You can pause at any time, or *Clear buffer* to wipe everything already captured.
5. **The permission is revocable.** The portal decides what is captured, and you can withdraw it in System Settings.
