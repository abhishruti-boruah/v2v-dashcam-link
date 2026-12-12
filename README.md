# V2V Dashcam Link

Double-click **V2V Video Link.exe** on Windows. Every recording is checked for **vehicles, pedestrians and potholes**. The app includes the three original recordings, detections for every frame and both detection models. You can also choose your own local videos.

## Try it on one laptop

1. Choose **One laptop** and click **Play both videos**. The defaults are **Damaged road** for Vehicle 1 and **Crossing** for Vehicle 2. Each vehicle has its own local UDP socket.
2. Press **Space** near 6.3 seconds. On **Damaged road**, frame 152 has detections in all three categories. The distant traffic and people do not meet the forward warning rules. The potholes do.
3. Read **In view** for the counts in the current frame. Green boxes mark observations. Amber boxes mark tracks that have triggered a warning. The number after # identifies the object within that video.
4. Read **V1 → V2** for warnings sent by Vehicle 1 to Vehicle 2. **V2 → V1** is the return direction. Each row shows the latest warning and cumulative counts by class. **Delivered** means the receiving program acknowledged the packet. Use **Setup** or **Esc** to return to video selection.

On **Damaged road**, watch the white van near the end. Vehicle 1 sends **Approaching vehicle #116** at frame 226 (9.38 seconds). The amber box stays visible through frame 240. The [local delivery log](03_Detection_Reports/VideoIndex/udp_approaching_vehicle_test.csv) records one vehicle warning and 16 pothole warnings from Vehicle 1, all acknowledged by Vehicle 2.

## Test another recording

Click **Choose video…** beside either vehicle. Choose an MP4 or another local video supported by OpenCV, wait for the scan to finish, then start the session. Each vehicle must choose a different recording. To try all three warning types from one sender, select [Evaluation/mixed-road-test.mp4](Evaluation/mixed-road-test.mp4) for Vehicle 1 and leave Vehicle 2 on **Crossing**.

For the pedestrian test, choose **Videos/ALL_obs.mp4** for Vehicle 1 and **Highway** for Vehicle 2. At 2.00 seconds (frame 49), Vehicle 1 sends **Pedestrian ahead #1**. Pause near frame 52 to see the amber box and the matching **Received** message on Vehicle 2. The [local replay log](03_Detection_Reports/ALL_obs_tracking/udp_delivery.csv) also records the later vehicle and pothole warnings. The repository includes this [test recording](Videos/ALL_obs.mp4) as a separate file you can open in the player.

The test file joins frames 90–135 of Highway, 90–150 of Crossing and 14–65 of Damaged road at 24 fps. These are separate scenes from the supplied videos. This checks import, detection and delivery in one file. It does not measure performance on an independent road.

The first scan runs locally before playback and can take longer than the video. Playback uses the saved boxes and makes warning decisions as frames play. The app keeps the original file where you chose it and saves detections under `03_Detection_Reports/ImportedVideos` beside the app. Cache keys include the video contents, detector version and model files. Playback accepts recordings from 0.1 seconds to one hour and uses the file's reported frame rate. Short constant-frame-rate clips work best.

## Use two Windows laptops

1. Copy the **same updated V2V Video Link.exe** into a writable folder on each laptop. Both sides must use the new camera protocol. Connect both laptops to the same Wi-Fi or hotspot.
2. On laptop 1 select **Vehicle 1 · Host**, choose a clip and click **Host session**. Keep the address shown on screen.
3. On laptop 2 select **Vehicle 2 · Join**, choose a different clip, enter laptop 1’s Wi-Fi IPv4 address and click **Join session**.
4. Once **Connected** appears, click **Play** on laptop 1. It controls pause and replay for both screens. The shorter clip stops at its last frame and continues receiving alerts.

If the session stays on **Waiting**, check the host address and that the Wi-Fi allows devices to reach each other. The host uses UDP port 50110. On a trusted private network allow the app through Windows Firewall if prompted. Use **Setup** to select new videos.

## How a detection becomes a warning

Both networks run on each frame. A detection can be displayed from a score of 0.25. Warnings require qualifying observations of the same track in two consecutive frames. A change between car and truck labels preserves a vehicle’s motion history. The usual forward region covers objects centered between 35% and 65% of the image width with their bottom edge in the lower half. Vehicles approaching rapidly can qualify earlier.

| Object | Minimum warning score | Additional evidence |
| --- | --- | --- |
| Vehicle in the forward region | 0.50 | Box area grows by at least 10% over five frames, with both dimensions growing by at least 3%. Wide boxes along the bottom resembling the camera vehicle’s hood are excluded. |
| Vehicle higher in the frame | 0.50 | The box center is between 40% and 60% of image width. Its bottom is 25% to 50% down the image. The box spans at least 4% of image width and 10% of image height. Over five frames, area grows by at least 20%, both dimensions grow by at least 7%, and the bottom moves down by at least 10% of the current box height. |
| Pedestrian | 0.50 | The center is in the forward region, or a nearby person is moving into it from either side as described below. |
| Pothole | 0.40 | Presence in the forward region |

For a pedestrian entering from either side, the bottom of the box must be in the lower half of the image, and the box must span at least 25% of image height. At least 10% of its width must overlap the central region. Over five uninterrupted frame intervals the center must move inward by at least 1% of image width. The same two-frame confirmation rule applies. This lets a person stepping into the road qualify before the center of their box crosses the boundary. Camera motion can also move a box, so this remains an estimate.

Warnings are sent once per qualifying track per replay. Multiple classes can trigger on the same frame. These thresholds are prototype choices. Occlusion, shadows, changes in viewpoint and video overlays can cause errors. **Approaching vehicle** means the image shows apparent closing motion. This calculation cannot determine the vehicle’s exact direction, lane or collision risk. The recordings show different roads. Each incoming warning describes the sender’s view and cannot establish the receiver’s distance to that hazard. Only synchronization messages, clip identifiers, hazard metadata and acknowledgments travel between laptops.

**How to verify delivery.** The app writes `03_Detection_Reports/VideoLink/vehicle-1.jsonl` and `vehicle-2.jsonl` beside the executable, one log per endpoint. Match a `sent` record with the same `message_id` in the other laptop’s `received` record and the sender’s `delivered` record. Replays receive fresh IDs. Two independent processes passed the localhost test. Physical Wi-Fi verification requires both laptops.

The [two-process test log](03_Detection_Reports/VideoIndex/udp_mixed_video_test.csv) shows nine acknowledgments from Vehicle 2 for the mixed file, covering two vehicle, one pedestrian and six pothole warnings. Vehicle 1 acknowledged three warnings from Crossing. These counts measure message delivery. The [camera sample](03_Detection_Reports/VideoIndex/camera_evaluation_summary.csv) separately matched 3 of 3 labeled vehicle boxes, 2 of 2 pedestrian boxes and 6 of 7 pothole boxes across nine held-out frames. Only the labeled class and region in each frame were scored. One missed pothole is visible in the [error report](03_Detection_Reports/VideoIndex/camera_evaluation_errors.csv).

## Run in VS Code on Windows

When cloning this project from GitHub, install Git LFS and run `git lfs install` before `git clone`. If you already cloned it, run `git lfs pull` in the project folder to download the Windows executable and `Videos/animated.mp4`.

Open a PowerShell terminal at the project root. Use the existing `.venv`. On a fresh checkout, create it with `py -3.13 -m venv .venv`, then run `.venv\Scripts\python.exe -m pip install -r requirements.txt`.

```powershell
.venv\Scripts\python.exe v2v_demo.py video-link
```

The original offline analysis and simulation tools are available separately.

```powershell
.venv\Scripts\python.exe v2v_demo.py video
.venv\Scripts\python.exe v2v_demo.py video --kind pedestrian
.venv\Scripts\python.exe v2v_demo.py video --kind pothole
.venv\Scripts\python.exe v2v_demo.py video Evaluation\mixed-road-test.mp4
.venv\Scripts\python.exe v2v_demo.py udp
.venv\Scripts\python.exe v2v_demo.py viewer
.venv\Scripts\python.exe v2v_demo.py evaluate
.venv\Scripts\python.exe v2v_demo.py camera-eval
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Use a positional path to analyze any recording. `--kind` only selects the bundled sample. Every run checks all three categories. `--output-dir` changes where video runs are saved. `--weights` overrides matching classes using a local YOLO model and keeps the other classes enabled. To rebuild the portable app in a separate Python 3.13 environment, install `pyinstaller opencv-python-headless pillow` there and run `python build_video_link.py` from that environment.

## Shared-road demo

**Space** plays or pauses, **1–3** change viewpoint, and **C** toggles the crest. **F1–F6** select slow vehicle, braking, stopped vehicle, pedestrian crossing, roadside pedestrian, or pothole. **V** resets the scene and toggles between local sensing and V2V. **R** resets, and **Esc** closes the viewer. For example, append `--scenario braking --local-only` to launch the braking baseline. The direct Step 11 command `.venv\Scripts\python.exe .\05_Shared_Environment\shared_road_v2v.py` opens the default slow-vehicle scene.

Each vehicle observes nearby objects through its simulated visibility. The hazard predictor interprets braking telemetry, projects pedestrian motion and attaches road positions. UDP reports carry a protocol version, a coordinate frame, units, timestamp, severity and confidence. The coordinator associates observations and proposes an action. The Safety Guardian checks the evidence, age, forward distance and lateral position. The HUD shows the current monitor or warning state, and the terminal records one approved warning per event per run.

For optional LLM proposals, run a local Ollama server with an installed model and append `--llm-model YOUR_MODEL` to the viewer command. The model receives only structured scene context. Its output can propose `MONITOR` or `WARN`. Invalid or unavailable replies fall back to rules, and the Safety Guardian still checks every proposal. [Ollama generation API](https://docs.ollama.com/api/generate)

## Read the results

| Workflow | What the output shows |
| --- | --- |
| Every video | Category-aware overlap tracking, apparent motion, track assessments and warnings for all three categories. The existing CSV column `vehicle_type` stores each detected object label. |
| Video cooperative CSV | Local hazards from the offline run. The actual exchange appears in the Dashcam Link JSONL logs. |
| UDP CSV and viewer | Three simulated vehicles exchange JSON datagrams on localhost. In the default scenario, peer evidence arrives at 0 seconds, the guardian warns at 4 seconds, and local sight corroborates at 5 seconds |
| Road evaluation | `road_evaluation_summary.csv`, `road_evaluation_ticks.csv` and `road_evaluation_udp.csv` compare 18 runs across six scenarios and three network modes |
| Camera evaluation | `camera_evaluation_summary.csv` and `camera_evaluation_errors.csv` score the tracking boxes against `Evaluation/camera_labels.json` |

Each offline video run gets a new tracking directory under `03_Detection_Reports`. The app uses the verified three-category CSVs under `03_Detection_Reports/VideoIndex` for the bundled clips. The camera evaluation uses the most recent tracking run or bundled index for each clip.

The app runs `Models/road_users.onnx`, exported from Ultralytics' pretrained `yolo11n.pt` at 640 pixels, for vehicles and people. It also runs `Models/pothole_demo.onnx`, a third-party YOLO11n road-damage model exported by Rishabh Aryan, and selects its `Pothole` class. The latter model's SHA-256 is `508ee3e7fa3c36a61e5ab5103202543a1bd1bd87dc7bd1d4ec0ef38ef4f024ff`. [Model source and validation results](https://github.com/Rishabh-bgp/machine-learning-part-3)

The camera evaluation uses a small, manually labeled sample of the bundled videos. It scores one-to-one bounding box matches at IoU ≥ 0.5 in the central lower image region and reports separate calibration and held-out rows. The held-out sample contains three frames per class. Sparse vehicle labels allow two comparisons of track identity. Pothole and pedestrian samples do not support an ID-switch estimate. The sample measures the supplied clips. The video-only pothole results use image coordinates. The simulation reports potholes in the shared road's metre-based frame. The packet associator can match independent observations once their positions and headings are supplied in that common frame.

## Earlier simulation-based LAN replay

Put the project and Python dependencies on both laptops. Connect them to the same Wi-Fi or hotspot and use `ipconfig` to read each Wi-Fi IPv4 address. On each laptop, set `$egoIp` to laptop 1's address and `$leadIp` to laptop 2's address. Start the ego endpoint first, then start the lead endpoint.

```powershell
# Laptop 1
.venv\Scripts\python.exe v2v_demo.py lan --role ego --vehicle-id VEHICLE_01 --peer-id VEHICLE_02 --bind $egoIp --port 50101 --peer-host $leadIp --peer-port 50102 --scenario slow --timeout 60

# Laptop 2
.venv\Scripts\python.exe v2v_demo.py lan --role lead --vehicle-id VEHICLE_02 --peer-id VEHICLE_01 --bind $leadIp --port 50102 --peer-host $egoIp --peer-port 50101 --scenario slow
```

Look for `Warning` on the ego terminal. Match the `message_id` in the `sent`, `received` and `approved_warning` records in `03_Detection_Reports/lan-lead.jsonl` and `03_Detection_Reports/lan-ego.jsonl`. The default lead sends three copies of the same packet to exercise duplicate suppression. Repeat with `--scenario crossing` and `--scenario pothole`. Swap `ego` and `lead` roles and keep each laptop's own ID, IP and port to verify the return direction. The receiver checks freshness against its own clock. Synchronize both clocks and use `--clocks-synced` on the receiver if recording one-way latency.

`03_Detection_Reports/lan_loopback_verification.csv` records six two-process exchanges run on one Windows machine, covering the three obstacle classes in both directions. The physical Wi-Fi run is the final acceptance check.

## Milestone verification

| Step | Files and verification |
| --- | --- |
| 11 · Shared-road UDP | `shared_road_env.py` and `shared_road_v2v.py` rendered on Windows with the SDL offscreen driver. Actual localhost sockets delivered 20 of 20 datagrams and local corroboration occurred at 5 s. |
| 12 · Guardian and notification | `safety_guardian.py`, `driver_notification.py` and `tests/test_shared_road.py` cover monitor, warning, corroboration, expiry and one notification per event. Run `unittest discover -s tests -v` as shown above. |
| 13 · Braking and stopped vehicle | `road_scenarios.py`, `shared_road_env.py` and `road_hazard_prediction.py` distinguish a scheduled brake event from ordinary closing and stopped obstacles. The replay detects the brake onset at 2 s over V2V. |
| 14 · Pedestrians | The pedestrian `video` command generates tracks. A crossing gets a high-priority warning, and the roadside control stays clear in all three evaluation modes. |
| 15 · Potholes | `Models/pothole_demo.onnx` and the `camera-eval` command matched six of seven held-out pothole boxes. The simulated pothole at 70 m produces a warning for the following vehicle. |
| 16 · Association and messages | `road_messages.py` and `udp_vehicle_simulation.py` support versioned packets and bounded association. Tests exercise malformed, stale, conflicting and missing evidence. The LAN replay exercises repeated datagrams. |
| 17 · Coordination and reasoning | `decision_coordinator.py` and `llm_proposal.py` route typed proposals to the Guardian. Stubbed Ollama responses verified validation and fallback. A live Ollama server was unavailable for this check. |
| 18 · Dashboard | The `viewer` command rendered the alert HUD. Windows offscreen checks exercised scenario switching and the local-only toggle. |
| 19 · Evaluation | `evaluate_road.py` and `evaluate_camera.py` write the CSVs above. The matched replays measured 1–3 s earlier approved warnings over localhost UDP, and total simulated packet loss preserved local warnings. |
| 20 · Two-laptop handoff | `lan_demo.py` has configurable endpoints and message-ID logs. Six two-process localhost runs passed, with one warning per run. The two-device Wi-Fi exchange is pending. |
