"""Read the road video frame by frame for the V2V sensing interface."""

import argparse
from pathlib import Path

import cv2


def main():
    project_dir = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "video",
        nargs="?",
        type=Path,
        default=project_dir / "Videos" / "Class1_Vehicles.mp4",
        help="Path to a road video. The default is Videos/Class1_Vehicles.",
    )
    video_path = parser.parse_args().video.resolve()
    if not video_path.is_file():
        raise SystemExit(f"Road video not found at {video_path}")

    video = cv2.VideoCapture(str(video_path))
    frame_count = 0
    try:
        if not video.isOpened():
            raise SystemExit(f"OpenCV could not open {video_path}")

        print(f"Reading {video_path.name}")
        while True:
            success, frame = video.read()
            if not success:
                break

            if frame_count == 0:
                height, width = frame.shape[:2]
                print(f"First frame size is {width} x {height} pixels")

            frame_count += 1
    finally:
        video.release()

    if frame_count == 0:
        raise SystemExit(f"No frames could be read from {video_path.name}")

    print(f"Total frames read: {frame_count}")


if __name__ == "__main__":
    main()
