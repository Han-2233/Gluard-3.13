"""Export a fixed ONNX pose model. Use --wide for 16:9 feeds."""
from pathlib import Path
import argparse
from shutil import copyfile


def export(name, size, wide, folder):
    from ultralytics import YOLO
    if size < 320 or size % 32:
        raise ValueError("width must be a multiple of 32")
    height = ((size * 9 + 511) // 512 * 32) if wide else size
    model = YOLO(name + ".pt")
    if model.task != "pose":
        raise ValueError("pose model required")
    path = Path(model.export(format="onnx", imgsz=(height, size), opset=17,
                             dynamic=False, half=False, simplify=False, device="cpu"))
    folder.mkdir(parents=True, exist_ok=True)
    dst = folder / (name + (f"-{size}x{height}" if wide or size != 640 else "") + ".onnx")
    if path.resolve() != dst.resolve():
        copyfile(path, dst)
    print("EXPORTED", dst, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("name", nargs="?", default="yolo11n-pose",
                        choices=["yolo11" + k + "-pose" for k in "nsmlx"])
    parser.add_argument("--size", type=int, default=640)
    parser.add_argument("--wide", action="store_true")
    args = parser.parse_args()
    export(args.name, args.size, args.wide, Path(__file__).resolve().parents[1] / "models_data")
