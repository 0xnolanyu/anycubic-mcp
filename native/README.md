# native/ — kx_cam: Agora camera frame puller

A tiny C++ exe that joins the printer's Agora RTC channel (parameters issued
per session by the cloud API), waits for the printer's video stream, grabs
one frame, writes a JPEG and exits. No resident process, no viewer.

Windows only: it links the Agora Native SDK for Windows and GDI+.

## Build (Windows, MSVC)

1. Download the **Agora Native SDK for Windows v4.7.0** (video SDK, FULL
   package):
   https://docs.agora.io/en/video-calling/get-started/get-started-sdk?platform=windows
   (direct link pattern:
   `https://download.agora.io/sdk/release/Agora_Native_SDK_for_Windows_v4.7.0_FULL.zip`)
2. Extract it and note the `sdk` folder (it contains `high_level_api/include`,
   `low_level_api/include` and `x86_64`).
3. Build:

   ```bat
   cd native
   build.bat C:\path\to\Agora_Native_SDK_for_Windows_FULL\sdk
   ```

   `build.bat` calls `vcvars64.bat` itself, so any command prompt works. If
   Visual Studio 2022 Community is not at the default location, set `VCVARS`
   to your `vcvars64.bat` first. An optional second argument is the output
   folder; by default `kx_cam.exe` is written next to the script.

4. Copy every DLL from the SDK's `x86_64\dll` next to the built `kx_cam.exe`.
   The exe is tiny; the DLLs are the runtime. Do not commit them.

## Runtime contract

    kx_cam.exe <path to cfg.json>

The config path is the only argument. The file must be UTF-8 **without**
`\uXXXX` escapes (write it with `ensure_ascii=False`); the bundled parser
does not decode them:

```json
{ "appid": "<Agora app id>",
  "token": "<rtc_token from the cloud>",
  "channel": "<channel from the cloud>",
  "uid": 123456,
  "key": "<encryption_key from the cloud>",
  "salt_b64": "<encryption_kdf_salt from the cloud, base64>",
  "out": "C:\\path\\to\\frame.jpg",
  "wait_secs": 40 }
```

`appid`, `token`, `channel`, `key`, `salt_b64` and `out` are required. `uid`
(default 0) and `wait_secs` (default 40) are optional. The values come from
the cloud's camera-open order: the response's `shengwang` object carries
`appid`, `rtc_token`, `channel`, `client_uid`, `encryption_key` and
`encryption_kdf_salt`. `anycubic_mcp.camera.capture_frame` writes this file
and calls the exe.

On success the exe writes the JPEG (1280x720) to `out` and prints log lines
to stderr (`JOINED`, `user_published <uid>`, …). A run that ends with
`"frames": 0` produced no frame — the caller must not reuse an older file.

Notes:
- The salt must be converted to a 32-byte buffer (base64-decoded) before
  `enableEncryption`; passing the raw string yields `INVALID_PARAMS` and a
  black stream.
- The printer publishes as a fixed uid per device.
- `#include <objidl.h>` must precede the GDI+ headers (MSVC quirk).
