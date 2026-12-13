# Code review and engineering backlog

Review date: 2026-12-13. Base commit: `d5fa9275a2834e3ab54b0d51977b3c80620377e7`.

This is a targeted static review of the perception, communication and reasoning modules and selected existing tests, not a complete security audit or an end-to-end validation.

## Addressed in this branch

`04_V2V_Communication/cooperative_fusion.py` previously calculated `now - sent_at` before validating the timestamp. A string or excessively large integer passed directly to the fusion function could raise an exception; non-finite ages could also reach the report path. The UDP entry point has its own validation, but the fusion boundary should remain defensive when called independently.

The new age helper rejects non-numeric values (including booleans), non-finite results and arithmetic overflow. Invalid timestamps are classified as INSUFFICIENT_EVIDENCE rather than generating a warning or terminating fusion. The ordinary two-second freshness boundary is unchanged.

`tests/test_fusion_validation.py` covers invalid timestamps, valid timestamps, the freshness boundary, stale and future reports. Both test methods passed in an isolated standard-library test run. Full GUI, model, integration and physical network tests have not been run as part of this review.

## Remaining work

| Priority | Finding | Proposed acceptance criteria |
| --- | --- | --- |
| High | Speed breakers are not a dedicated camera hazard class in `02_Perception/video_hazards.py`. | Collect labeled speed-breaker footage; define a distinct class and warning message; measure held-out precision, recall and missed detections before adding notifications. |
| High | Camera apparent closing is not a measurement of braking or relative speed. `02_Perception/motion_analysis.py` estimates box growth; the shared-road mode models braking telemetry separately. | Use calibrated geometry or synchronized telemetry; compare braking events with independently labeled ground truth. |
| High | Actual hazard position and lane association are not inferred from dashcam footage; `README.md` explains the assumed context. | Use synchronized same-road recordings and calibrated positions; test wrong-lane, opposite-direction and passed-hazard cases. |
| High | Physical Wi-Fi performance and real-world accuracy remain unverified by this review. | Run repeatable host/join tests on both laptops; preserve packet logs, delivery outcomes and baseline/peer warning times. |
| Medium | `05_Agentic_Reasoning/decision_coordinator.py` allows the optional proposer to return MONITOR even when deterministic evidence would warn. | Define the intended policy explicitly; test both valid and invalid LLM proposals. Do not change warning policy without team agreement. |
| Medium | The video protocol checks peer addresses, sessions, message IDs and timing, but the reviewed code does not implement cryptographic sender authentication. | Threat-model forged and replayed messages; restrict testing to a trusted network, and design authentication before any real deployment. |
| Medium | Repository contains large videos, executables and model weights, some managed with Git LFS. | Keep LFS configuration and asset licenses documented; avoid committing new generated reports or private recordings by default. |

## Review gates before merging

- Review the proposed diff and confirm it preserves team design choices.
- Run the full test suite with the documented environment.
- Re-run the two-laptop smoke test and verify the review logs.
- Do not claim roadworthiness, autonomous braking or general safety guarantees.
- Keep the fork main branch synchronized with the upstream; discuss changes with the team before submitting an upstream PR.
