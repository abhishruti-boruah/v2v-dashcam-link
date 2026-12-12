"""Run the recorded-video pipeline or the shared-road V2V demo."""

import argparse
from pathlib import Path
import sys


PROJECT_DIR = Path(__file__).resolve().parent
REPORTS_DIR = PROJECT_DIR / "03_Detection_Reports"

# These directories also contain the standalone stage scripts.
sys.path[:0] = [str(PROJECT_DIR / folder) for folder in (
    "02_Perception", "04_V2V_Communication", "05_Agentic_Reasoning", "05_Shared_Environment",
)]

from video_clips import CLIPS


def analyze_video(args):
    from cooperative_fusion import write_cooperative_report
    from hazard_assessment import write_hazard_report
    from motion_analysis import write_motion_report
    from perception_interface import track_video
    from video_hazards import write_camera_events

    video = args.video or CLIPS[args.kind].path
    tracking = track_video(
        video.resolve(),
        weights_path=args.weights.resolve() if args.weights else None,
        reports_dir=args.output_dir.resolve(),
    )
    motion = write_motion_report(tracking.csv_path)
    events = write_camera_events(motion, tracking.width, tracking.height)
    write_hazard_report(motion, event_path=events)
    write_cooperative_report(events, simulate=False)


def main():
    from road_scenarios import SCENARIOS

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("video-link", help="Play two real recordings and exchange video alerts over UDP")
    video = commands.add_parser("video", help="Process a clip and generate detection and hazard reports")
    video.add_argument("video", metavar="VIDEO", type=Path, nargs="?", help="Override the bundled clip")
    video.add_argument("--kind", choices=CLIPS, default="vehicle", help="Choose a sample recording. All three classes are always checked.")
    video.add_argument("--weights", type=Path, help="Override the bundled YOLO detection model")
    video.add_argument("--output-dir", type=Path, default=REPORTS_DIR, help="Directory for tracking runs")

    udp = commands.add_parser("udp", help="Run the headless localhost V2V simulation")
    udp.add_argument("--report", type=Path, default=REPORTS_DIR / "demo_udp_report.csv", help="Output CSV path")
    viewer = commands.add_parser("viewer", help="Open the interactive shared-road UDP simulation")
    viewer.add_argument("--scenario", choices=SCENARIOS, default="slow", help="Initial shared-road scenario")
    viewer.add_argument("--local-only", action="store_true", help="Start with simulated local sensing only")
    viewer.add_argument("--llm-model", help="Optional model available in a local Ollama server")
    evaluation = commands.add_parser("evaluate", help="Compare local sensing, UDP, and packet-loss scenarios")
    evaluation.add_argument("--output-dir", type=Path, default=REPORTS_DIR, help="Directory for evaluation CSVs")
    camera_eval = commands.add_parser("camera-eval", help="Score tracking results against the labeled clip sample")
    camera_eval.add_argument("--runs-dir", type=Path, default=REPORTS_DIR, help="Directory containing video tracking runs")
    camera_eval.add_argument("--output-dir", type=Path, default=REPORTS_DIR, help="Directory for evaluation CSVs")
    lan = commands.add_parser("lan", help="Run one vehicle endpoint of the two-laptop UDP replay")
    lan.add_argument("--role", choices=("ego", "lead"), required=True)
    lan.add_argument("--vehicle-id", required=True)
    lan.add_argument("--peer-id", required=True)
    lan.add_argument("--bind", required=True, help="Local IPv4 address")
    lan.add_argument("--port", type=int, required=True, help="Local UDP port")
    lan.add_argument("--peer-host", required=True, help="Peer IPv4 address or hostname")
    lan.add_argument("--peer-port", type=int, required=True)
    lan.add_argument("--scenario", choices=tuple(key for key in SCENARIOS if key != "roadside"), default="slow")
    lan.add_argument("--timeout", type=float, default=30, help="Seconds for the ego to wait for a warning")
    lan.add_argument("--repeat", type=int, default=3, help="Identical datagrams to send from the lead")
    lan.add_argument("--clocks-synced", action="store_true", help="Record one-way latency when both clocks are synchronized")
    lan.add_argument("--log", type=Path, help="Path for the JSONL packet and decision log")

    args = parser.parse_args()
    if args.command == "video-link":
        from video_link import main as open_video_link

        open_video_link()
    elif args.command == "video":
        analyze_video(args)
    elif args.command == "udp":
        from udp_vehicle_simulation import run_udp_simulation

        run_udp_simulation(report_name=args.report.resolve(), real_time=False)
    elif args.command == "viewer":
        from shared_road_v2v import main as open_viewer

        open_viewer(args.scenario, v2v=not args.local_only, llm_model=args.llm_model)
    elif args.command == "evaluate":
        from evaluate_road import evaluate_all

        evaluate_all(args.output_dir.resolve())
    elif args.command == "camera-eval":
        from evaluate_camera import evaluate_camera

        evaluate_camera(PROJECT_DIR / "Evaluation" / "camera_labels.json", args.runs_dir.resolve(), args.output_dir.resolve())
    else:
        from lan_demo import run_lan

        if args.log is None:
            args.log = REPORTS_DIR / f"lan-{args.role}.jsonl"
        run_lan(args)


if __name__ == "__main__":
    main()
