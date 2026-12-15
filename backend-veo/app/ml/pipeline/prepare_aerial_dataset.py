from pathlib import Path
import cv2
from ultralytics import YOLO


def hms_to_sec(hms: str) -> float:
    h, m, s = map(float, hms.split(":"))
    return h * 3600 + m * 60 + s


def export_for_roboflow(
    video_path: Path,
    weights_path: Path,
    out_dir: Path,
    time_ranges_hms: list[tuple[str, str]],
    step: int = 3,
) -> None:
    if not video_path.exists():
        raise FileNotFoundError(f"Vidéo introuvable : {video_path}")

    images_dir = out_dir / "images"
    labels_dir = out_dir / "labels"
    images_dir.mkdir(parents=True, exist_ok=True)
    labels_dir.mkdir(parents=True, exist_ok=True)

    model = YOLO(str(weights_path))
    (out_dir / "classes.txt").write_text(
        "\n".join(model.names[i] for i in sorted(model.names.keys())) + "\n",
        encoding="utf-8",
    )

    cap = cv2.VideoCapture(str(video_path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    saved = 0

    for idx, (start_hms, end_hms) in enumerate(time_ranges_hms):
        start_f = int(hms_to_sec(start_hms) * fps)
        end_f = int(hms_to_sec(end_hms) * fps)
        cap.set(cv2.CAP_PROP_POS_FRAMES, start_f)
        print(f"Extraction séquence {idx + 1}/{len(time_ranges_hms)} ({start_hms} -> {end_hms})...")

        for f in range(start_f, end_f + 1):
            ret, frame = cap.read()
            if not ret:
                break
            if (f - start_f) % step != 0:
                continue

            results = model.predict(
                frame,
                imgsz=1280,
                conf=0.35,
                device=0,
                quantize="fp16",
                verbose=False,
            )[0]

            stem = f"aerial_seq{idx + 1:02d}_f{f:06d}"
            cv2.imwrite(str(images_dir / f"{stem}.jpg"), frame)

            lines = []
            if results.boxes is not None:
                for box in results.boxes:
                    cls_id = int(box.cls[0])
                    x, y, w, h = box.xywhn[0].tolist()
                    lines.append(f"{cls_id} {x:.6f} {y:.6f} {w:.6f} {h:.6f}")

            (labels_dir / f"{stem}.txt").write_text("\n".join(lines), encoding="utf-8")
            saved += 1

    cap.release()
    print(f"\nTerminé : {saved} images + labels pré-remplis dans {out_dir}")


if __name__ == "__main__":
    base_dir = Path(__file__).resolve().parents[1]
    video = base_dir / "datasets" / "tegg-fc-racing-besancon-2026-01-17_match_actif.mp4"
    weights = base_dir / "weights" / "football_detector_best.pt"
    output = base_dir / "datasets" / "roboflow_aerial_import"

    sequences = [
        ("00:07:11", "00:07:16"),
        ("00:07:21", "00:07:23"),
        ("00:15:04", "00:15:08"),
        ("00:15:14", "00:15:17"),
        ("00:15:22", "00:15:26"),
        ("00:42:15", "00:42:19"),
        ("00:42:21", "00:42:25"),
        ("00:42:30", "00:42:34"),
        ("01:03:17", "01:03:22"),
        ("01:07:26", "01:07:28"),
        ("01:14:00", "01:14:02"),
        ("01:15:44", "01:15:53"),
    ]

    export_for_roboflow(
        video_path=video,
        weights_path=weights,
        out_dir=output,
        time_ranges_hms=sequences,
        step=3,  # 1 image toutes les 3 frames (~10 images/sec -> ~480 images variées)
    )
