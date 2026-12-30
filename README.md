# LegacyCam for Home Assistant

Use [LegacyCam](https://github.com/fabiSwDevBeg/LegacyCam) on a jailbroken iPhone or add motion detection and recording to an existing Home Assistant camera. Each LegacyCam device shares one feed across dashboards, snapshots, motion detection and recording.

The release targets **Home Assistant Core 2026.12.2** and **Frontend 20261125.5**.

<!-- ha-marketplace:exclude-start -->
## Install

1. In Home Assistant, go to **Settings → Marketplace → Add from link**. Add this repository as an integration and install **LegacyCam**. Follow the Marketplace's restart prompt if shown.
2. Install [LegacyCam Card](https://github.com/fabiSwDevBeg/LegacyCam_HACS_Card) from the Marketplace if you want the dedicated dashboard card.

Marketplace installs `custom_components/legacycam/` directly from the selected branch or tag, including the Linux Tuya readers. For manual installation, copy that directory into your HA configuration or extract a tagged release's `legacycam.zip` into `custom_components/legacycam/`. Restart HA.
<!-- ha-marketplace:exclude-end -->

## Connect and configure cameras

In HA, go to **Settings → Devices & services → Add integration → LegacyCam** and choose a source for each device.

- **iPhone running LegacyCam**. Set an access token in **Settings → LegacyCam** on the iPhone. Enable the camera and grant camera permission in the companion app. Enter its name, IPv4 address or LAN hostname and token in HA. The tweak listens on port 8080.
- **Existing Home Assistant camera**. Choose a working `camera.*` entity and optionally name the new LegacyCam device. For a local IP camera, first set up ONVIF or Generic Camera in HA. A switch, motion event or occasional alarm image alone cannot supply live video. The original entity and its settings stay intact. Each source can be added once.
- **Tuya Local · Experimental LAN video**. Link an existing device or add one from Smart Life using [Tuya Local](https://github.com/make-all/tuya-local). A Tuya camera entity is optional. See the compatibility notes below.

In the LegacyCam Card editor, select the **new** camera and the **Online**, **Motion Detection** and **Recording** entities from the same device. Leave **Flash** empty for an existing HA camera. Open **Settings → Devices & services → LegacyCam → Configure** to adjust the motion and recording options per device.

For each configured camera, LegacyCam has one upstream reader. It shares the received frames with every LegacyCam dashboard viewer, snapshot, motion or vision detector, and recording. A supported RTSP or HTTP URL is read by one PyAV worker and retried after disconnection. For an entity with no stream URL, one worker polls the entity's snapshot API. Use the LegacyCam entity across all dashboards and automations so they share that reader. Opening the original camera directly in another client or configuring the same physical camera through separate source entries can create additional connections.

The **Online** binary sensor turns on when HA receives fresh frames. It turns off if the feed disconnects, stalls or the iPhone camera is disabled. The **Online Events** and **Offline Events** sensors keep a persistent count of transitions per camera. Open the **Online** sensor's History in Home Assistant or select **Connectivity history** in the **LegacyCam** panel. Home Assistant Recorder controls the history retention. The first successful feed counts as an online event.

Use **Motion Detection** to enable frame analysis on Home Assistant. Configure the motion threshold and sampling interval per camera. iPhones with a supported torch also have a **Flash** switch and a setting for how long motion keeps the torch on.

**Enable motion sensor timeout** defaults to off. Set **Motion sensor timeout (hours)** to a positive value and enable the timeout to turn off **Motion Detection** automatically. The timer starts when you turn on detection. Motion events do not reset it. A value of **0** means unlimited. Home Assistant restores the switch state and start time after a restart. Expiration also turns off a torch activated by motion and leaves recording running.

## Experimental Tuya Local video

1. Install [Tuya Local by make-all](https://github.com/make-all/tuya-local) separately through the Marketplace and keep it installed. Only Tuya cameras need this integration. LegacyCam invokes its configuration flow through Home Assistant. The tested version is **2026.12.0**.
2. Select **Tuya Local** in LegacyCam. For an existing camera, choose **Use a configured camera**. For a new camera, choose **Add from Smart Life with Tuya Local**. This starts automatically if there are no configured cameras. Tuya Local reuses its session or asks for the Smart Life user code and QR confirmation. Choose a direct Wi-Fi camera from its device list. Tuya Local retrieves the device ID and local key, searches the LAN and tests the protocol. If discovery fails, enter the camera's private IPv4 address. Confirm the profile and device name. This saves the Tuya Local device even if you cancel video authorization later.
3. Authorize video once in Home Assistant with your Smart Life email, password, calling code and region. Tuya Local's QR login does not supply the P2P video password. The unofficial [Tuya IPC P2P SDK](https://github.com/roquerodrigo/tuya-ipc-p2p-sdk) requests it during setup. LegacyCam stores the account UID, P2P video password and Tuya Local entry reference. It discards the account password and reads the current LAN settings from Tuya Local on each connection. Treat HA configuration backups as sensitive.
4. Verify the controls and use **Night vision** on the Tuya Local device or in the LegacyCam Card. The privacy switch, when present, must report off for video to run. Check **Online** and the preview before enabling motion analysis or recording. Authorization alone does not establish video compatibility. LegacyCam uses [tuya-lan](https://github.com/luukvisser/tuya-lan) to negotiate a separate LAN media session with the camera. It never falls back to a cloud video relay. Some firmware needs Internet access after boot, refuses simultaneous connections or does not implement this video protocol. If offline, close the Smart Life viewer and check whether the HA host can receive UDP directly from the camera. Docker NAT may interfere.

To check compatibility offline, run `bash tests/check-tuya-local.sh /absolute/path/to/custom_components/tuya_local /absolute/path/to/tinytuya-1.22.0-py3-none-any.whl`. This runs the installed integration's setup flow in an isolated Home Assistant container with simulated Smart Life and camera responses.

The package includes Linux amd64 and arm64 readers for H.264 cameras with Tuya protocol 3.3, 3.4 or 3.5. LegacyCam can deliver live microphone audio when the camera sends supported PCM on the same LAN session. The card starts listening on demand. Camera privacy and Home Assistant camera read permissions apply to audio.

The optional talk button supports experimental Tuya LAN talkback through [AventProxy's LAN transport](https://github.com/thekoma/aventproxy/releases/tag/2026.12.0). In the card editor select the LegacyCam Tuya camera under **Tuya or WebRTC speaker**. Press the microphone button and allow microphone access over HTTPS. The speaker opens a separate authenticated LAN session on demand and requires camera control permission. Compatibility depends on the camera firmware. For other sources the button uses a Home Assistant WebRTC audio backchannel when provided by the configured entity.

When changing the reader, run `bash tuya-video/build.sh` with Go 1.26.2 or newer and commit the updated files in `custom_components/legacycam/bin/`. The reader receives credentials over a private pipe and delivers video and audio to Home Assistant over local pipes.

## Live audio from iOS

From LegacyCam iOS 1.4.0, enable **Microphone** on the phone or iPad in the app or Settings, then select that LegacyCam camera in the card's optional microphone field. The device supplies audio and video on its authenticated camera connection. Home Assistant relays live video and live audio to the cards, and recording and detection use the shared video feed. The microphone can be toggled on the device while Home Assistant keeps the connection. LegacyCam records video clips, and the card plays microphone audio on demand.

## Video orientation and motion examples

Set the camera's clockwise rotation under **Configure → Video**. LegacyCam rotates the live feed, snapshots and new recordings before drawing the ISO timestamp. In the LegacyCam sidebar, use **Rotation preview** on the camera to compare angles. If you are moving an existing dashboard rotation to the integration, set the card's `rotation` to `0` once the angle is saved in LegacyCam. A nonzero card rotation adds a display-only rotation.

Under **Detection**, allow motion detection and enable the **Motion Detection** switch when you want frame comparison. Face and person detection use the optional local OpenCV service. It receives samples from Home Assistant's existing reader, at most one frame per second per camera. It locates faces and people without matching identities. [Detector setup](detector/README.md)

Under **Video overlays**, independently select what to show live and what to include in new recordings. Motion uses an ochre border, faces use cyan boxes, and people use green boxes. Each indicator works with either timestamp setting. The card exposes the three live visibility switches for the selected camera, shared across its dashboard views.

Use the included examples for history cards and Companion App notifications. [Motion templates](custom_components/legacycam/templates/README.md)

## LegacyCam Security

Open **LegacyCam Security** from the Home Assistant sidebar as an administrator and choose a camera. New recordings with face or person detection capture representative crops for review. Choose **Correct detection** or **False positive** on a crop. Similar reviewed examples from that camera leave the pending list. Use **Show reviewed and similar** to see them again, remove a label, correct it, or reset the camera’s feedback.

A **Summary of doubts** ranks lower model confidence first when scores are available, groups visually similar crops and spreads up to 36 examples across recording hours. **All pending crops** opens the full unlabelled queue. The summary also works with clips recorded before confidence scores were available.

To calibrate an online camera, enable both person and face detection and open **Calibrate camera** in LegacyCam Security. Start the 20-second empty-scene capture. Once it finishes, enter the frame alone with your face visible and start the second 20-second capture. **Apply calibration** saves descriptors from the two windows. Recurring detections in the empty scene become local false-positive examples. The positive window requires several frames containing both a person and a face. If a capture produces too few frames or the model cannot see the subject, adjust the view and retry.

Each camera can keep five pairs. Capture different conditions and use a free slot to add a pair. Select an occupied slot and confirm to replace just that pair. An existing single calibration appears in slot 1. Manual feedback remains available, and calibration examples apply at the camera rotation used during capture.

A false label suppresses new detections with a similar appearance and position in that camera. For the pending queue, confirmed samples also group crops with small framing or exposure changes. **Show reviewed and similar** displays those crops and lets you label them individually. Feedback uses local image similarity and applies only to candidates detected by the existing model. Review crops expire with their recordings. Labeled examples persist as small image descriptors until you remove them or reset the camera’s feedback. Select **Play** on a Security card to open the corresponding clip in **Recordings**.

In **Recordings**, choose **Mark a positive** next to a camera clip. Seek to the frame, select **Use current frame**, draw a box and choose **People** or **Faces**. Save the crop to add a correct example to that camera’s review history. This also works when the model missed the subject. It does not change the clip’s original counts or create live detections by itself.

## Tuya speaker as a media player

LegacyCam 1.8.12 adds a **Speaker** media player to each Tuya camera device. Select it in Home Assistant's media browser to play audio from **My media**, or target it with `tts.speak` using an installed TTS engine. Use `media_player.media_stop` to stop playback. The speaker and the card's talk button share one conversation slot. Playback reports busy when another conversation is open.

Audio is converted on the Home Assistant server to the camera's mono voice format. This first version supports local audio and TTS up to 60 seconds and 20 MB per input. The Tuya speaker opens a separate LAN session only during playback.

## Camera notifications

Open **LegacyCam → Configure → Notifications**. Choose Companion App devices separately for motion, people and faces. A blank recipient list disables that event. Use **Enable notifications** or the **LegacyCam Notifications** switch to pause all alerts for the camera. The switch is available to automations while the camera is offline, and its setting persists through restarts. Motion alerts start on a new motion event. People and face alerts start when that count increases. A subject remaining in view at a stable count does not repeat the alert. Set a cooldown to reduce alerts from fluctuating detection counts.

These alerts use the detections already produced by the camera’s LegacyCam entry. Review labels and the recording switch do not trigger alerts on their own.

## Recordings

- **Show ISO timestamp** adds a small UTC timestamp to the lower-right corner of live video, snapshots and new recordings. It is off by default and can be enabled in the camera's options.
- Each camera has one **Recording** switch shared by every dashboard and automation. It stays enabled through camera outages, integration reloads and HA restarts. Recording resumes as soon as the camera sends frames again. The switch can be operated while the camera is offline.
- **Enable recording timeout** defaults to off. When enabled with a positive **Recording timeout (hours)**, it turns off the recording switch after that duration, measured from activation. A value of **0** means unlimited. The start time is kept across restarts. An existing positive duration is carried over as an enabled timeout.
- **Recording segment length** defaults to 30 seconds. **Keep recordings for** defaults to two hours and applies to completed clips even when recording is disabled. Timeout and retention are independent.
- Set **Apply resolution limit to** to **None**, **Recordings only**, **Live and dashboard only** or **Live and recordings**. Choose a **Maximum resolution** from 144p to 2160p. The original source frames still feed detection. LegacyCam preserves the aspect ratio and leaves sources below the limit at their original resolution. Existing recording limits carry over as **Recordings only**.
- A change in the input frame dimensions closes the current MP4 and starts another with the new dimensions. Recording stays enabled and its timeout keeps running.
- **Playback speed** can be **0.5x**, **1x** (default), **2x** or **3x** for new clips. Segment length, recording timeout and retention use real time. Clips with motion have a `_●` marker and a red dot in the recordings panel. Every new filename ends with the highest simultaneous counts observed in one frame for people and faces, such as `_2p1f.mp4`. People and face counts are shown beside the clip with their own icons. The two peaks can come from different frames.
- **Recording directory** defaults to `legacycam/recordings` relative to the HA configuration directory. Each camera gets its own private subdirectory. You can configure a writable volume mounted in HA. The server needs FFmpeg with libx264. Recording errors appear on the recording switch.
- In the HA sidebar, open **LegacyCam**, select a camera, set **From** and **To**, then choose **Find recordings**. The panel lists clips that overlap the selected interval and plays them inside HA. All times are shown in your browser's local time zone. The panel and playback endpoint are available to HA administrators.

## Upgrade from LegacyCam 1.0

- Update the HA integration and the iPhone package together to use authentication and the shared control channel. The old tweak can still be viewed in legacy MJPEG mode with the token empty. Torch control in HA requires the new channel.
- Existing camera entries and entity IDs carry over. The first run imports the previous HA switch state if one was saved. You can confirm recording is enabled using the camera's **Recording** switch.
- Old clips stay where they were stored. If present, the panel lists them in a **Previous shared archive**. The old filenames do not identify their camera, so the archive is shown once per legacy folder. Earlier clips under `www/` continue to be reachable via HA's existing `/local/` paths until you move or remove them.

<!-- ha-marketplace:exclude-start -->
## Tests

Run the Home Assistant tests with `bash tests/run-ha.sh`. The suite covers live streams and snapshots, Tuya video, changes while recording, and disconnected, corrupt and stalled camera inputs. Releases include the test sources, and the release workflow also checks the Tuya onboarding and local detector. [Test matrix and commands](tests/README.md)

```sh
bash tests/run-smoke.sh
```

To use the simulator with an existing Home Assistant instance, install Pillow in your Python environment and run it independently.

```sh
python3 -m pip install Pillow
python3 tests/simulate_camera.py --motion
```

Add the simulated camera in Home Assistant with address `127.0.0.1` and token `legacycam-smoke-test-token` if HA shares the same network environment. For HA on another host or in a container, start the simulator with `--host` set to an interface address HA can reach and use that address in HA. Use `--token` to set a different token. The HA integration connects on port 8080.

The simulator sends JPEG video and accepts torch commands on the authenticated LegacyCam stream. With `--motion`, the scene changes every eight seconds. Leave out `--motion` for a fixed scene.
<!-- ha-marketplace:exclude-end -->
