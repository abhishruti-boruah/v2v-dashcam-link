"""Package the standalone Windows player using a Python environment with PyInstaller."""

import argparse
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent


def build(destination):
    with TemporaryDirectory() as folder:
        command = [
            sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile", "--windowed",
            "--log-level", "WARN", "--name", "V2V Dashcam Link", "--distpath", str(destination),
            "--workpath", str(Path(folder) / "work"), "--specpath", folder,
        ]
        for package in ("02_Perception", "04_V2V_Communication", "05_Agentic_Reasoning"):
            command.extend(["--paths", str(ROOT / package)])
        for stem in ("Class1_Vehicles", "Class2_Pedestrians", "Class3_Potholes"):
            for directory, extension in (("Videos", "mp4"), ("03_Detection_Reports/VideoIndex", "csv")):
                source = ROOT / directory / f"{stem}.{extension}"
                command.extend(["--add-data", f"{source};{directory}"])
        for asset in ("road_users.onnx", "pothole_demo.onnx", "pothole_roads.onnx", "pothole_roads.LICENSE.txt",
                      "indian_vehicles.onnx", "indian_vehicles.LICENSE.txt"):
            command.extend(["--add-data", f"{ROOT / 'Models' / asset};Models"])
        subprocess.run([*command, str(ROOT / "video_link.py")], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, default=ROOT)
    build(parser.parse_args().destination.resolve())
