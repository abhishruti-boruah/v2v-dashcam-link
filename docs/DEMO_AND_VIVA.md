# V2V prototype: demonstration and viva guide

This guide describes the academic team prototype at base commit `d5fa9275a2834e3ab54b0d51977b3c80620377e7`. It complements, rather than replaces, the detailed project README.

## Objective

Investigate whether a vehicle can receive early warnings about a hazard from a nearby vehicle and use local context to decide whether the report is relevant. The prototype demonstrates driver notifications, not vehicle control.

## Architecture

```mermaid
flowchart TD
    A[Dashcam video] --> B[Object detection and tracking]
    B --> C[Apparent motion and hazard evidence]
    C --> D[UDP hazard report]
    D --> E[Receiving vehicle]
    E --> F[Local context and relevance rules]
    F --> G[IGNORE, MONITOR or WARN]
    E --> H[Acknowledgment and replay logs]
    G --> H
```

The camera path and the shared-road simulation are separate modes:

| Component | Implementation |
| --- | --- |
| Sensing | `01_Sensing_Interface/` |
| Detection and apparent motion | `02_Perception/` |
| Network exchange, acknowledgments and fusion | `04_V2V_Communication/` |
| Relevance, coordinator and safety guardian | `05_Agentic_Reasoning/` |
| Simulated visibility, positions and scenarios | `05_Shared_Environment/` |
| Entry points | `video_link.py`, `v2v_demo.py` |
| Evidence and test results | `03_Detection_Reports/`, `Evaluation/`, `tests/` |

The camera path uses rule-based relevance decisions. The shared-road viewer can optionally request a constrained MONITOR or WARN proposal from local Ollama; invalid or unavailable model responses fall back to rules. Do not describe this as an LLM running the camera detector.

## Prepare both laptops

The documented source setup targets Windows and Python 3.13. Install Git and Git LFS first. From PowerShell:

```powershell
git lfs install
git clone https://github.com/abhishruti-boruah/v2v-dashcam-link.git
cd v2v-dashcam-link
git lfs pull
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe v2v_demo.py video-link
```

If the dependency installation or executable fails, check the main README and confirm the Python version, operating system and Git LFS assets. The Windows executable is not a macOS application. Other operating systems and dependency versions need separate verification.

## Two-laptop experiment

1. Connect both laptops to the same trusted private Wi-Fi or hotspot.
2. Start the same application version on both laptops.
3. On laptop 1 choose Vehicle 1 / Host and a leader recording, then host a session. Note the displayed IPv4 address.
4. On laptop 2 choose Vehicle 2 / Join and a different follower recording. Enter laptop 1's address. Select the same-lane following context on both when that assumption matches the test.
5. Confirm both endpoints are connected before playing on the host. UDP port 50110 must be reachable on the host; verify Wi-Fi client isolation and firewall rules if needed.
6. Play, pause and replay; inspect the alert history and export CSV. Look for the matching message ID in sent, received and delivered JSONL rows.
7. Repeat with Unknown and Separate roads contexts to verify that receiving a report does not automatically mean issuing a warning.

For the paired 40-second clips, use the Git LFS files `Videos/V1_Leader_40sec.mp4` and `Videos/V2_Follower_40sec.mp4`. Verify that the files are actual videos, not small LFS pointer text files. Use time-aligned recordings of the same journey for physically meaningful comparisons. The application does not infer common GPS coordinates from video.

## Demonstrate the shared-road baseline

```powershell
.venv\Scripts\python.exe v2v_demo.py viewer
.venv\Scripts\python.exe v2v_demo.py evaluate
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The viewer has slow, braking, stopped, crossing, roadside and pothole scenarios. Toggle V2V versus local-only sensing with V. Compare the first correct warning times, duplicate warnings, false warnings and attempted/received packets across the same scenario. Optional local LLM proposals are configured with `--llm-model YOUR_MODEL` in the viewer; an Ollama server and installed model are prerequisites.

## Suggested experiment log

Record the clip IDs, playback context, model versions, repository commit, frame rate, device and network setup. Use the same inputs and settings for baseline and V2V trials.

| Metric | Meaning |
| --- | --- |
| Warning lead time | First local-only warning time minus first cooperative warning time |
| Acknowledged delivery ratio | Delivered distinct messages divided by sent distinct messages |
| ACK round-trip elapsed time | Time from first send to acknowledgment, including retries and processing |
| Correct / false / missed warnings | Compare against independently labeled expected hazards |
| Duplicate warnings | Repeated driver warnings for the same physical event |

An ACK is not one-way latency and does not establish that a hazard is real. The small labeled camera sample is not a general accuracy claim.

## Viva explanation

Vehicle 1 first detects a possible road hazard in its view and sends a structured message. Vehicle 2 checks whether the report is recent, relevant to its configured road relationship and supported by sufficient evidence. It can ignore, monitor or warn instead of blindly accepting the message. Acknowledgments and logs let us evaluate whether the exchange worked.

## Limitations and next steps

- Video bounding-box growth is apparent motion, not directly measured speed or acceleration.
- The camera classes cover vehicles, pedestrians and potholes; a dedicated speed-breaker class is not implemented in the reviewed code.
- Sudden braking is represented by simulation telemetry; braking-specific camera validation remains future work.
- Positions, heading, lane and distance in the road model are assumed. Independent camera views do not automatically prove that two observations describe the same hazard.
- Physical two-laptop Wi-Fi testing and broader held-out camera evaluation are still needed.
- The transport is for a trusted prototype network, not a production authenticated vehicle network.
