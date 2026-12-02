"""
Teste le modèle fine-tuné football_detector_best.pt sur sample_veo.mp4
avec des couleurs distinctes par classe et un seuil adapté pour le ballon.
"""

from pathlib import Path
import cv2
from ultralytics import YOLO

# Couleurs BGR par classe
CLASS_COLORS = {
    "ball": (0, 255, 255),       # Jaune vif
    "goalkeeper": (255, 0, 255), # Magenta
    "player": (0, 255, 0),       # Vert
    "referee": (255, 165, 0),    # Bleu-cyan
}


def run_finetuned_inference(weights_path: Path, video_path: Path, output_path: Path) -> None:
    model = YOLO(str(weights_path))
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Impossible d'ouvrir la vidéo : {video_path}")

    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    writer = cv2.VideoWriter(
        str(output_path),
        cv2.VideoWriter_fourcc(*"mp4v"),
        fps,
        (width, height),
    )

    frame_idx = 0
    while True:
        ret, frame = cap.read()
        if not ret:
            break

        # Seuil global bas (0.20) puis filtrage fin par classe
        results = model.predict(frame, imgsz=1280, conf=0.20, device=0, verbose=False)[0]

        for box in results.boxes:
            cls_id = int(box.cls[0])
            cls_name = model.names[cls_id]
            conf = float(box.conf[0])

            # Seuil plus permissif pour le ballon (0.20) vs joueurs/arbitres (0.45)
            min_conf = 0.20 if cls_name == "ball" else 0.45
            if conf < min_conf:
                continue

            x1, y1, x2, y2 = map(int, box.xyxy[0])
            color = CLASS_COLORS.get(cls_name, (255, 255, 255))

            cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
            label = f"{cls_name} {conf:.2f}"
            cv2.putText(
                frame,
                label,
                (x1, max(y1 - 8, 15)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                color,
                2,
            )

        writer.write(frame)
        frame_idx += 1
        if frame_idx % 50 == 0 or frame_idx == total_frames:
            print(f"-> {frame_idx}/{total_frames} frames traitées")

    cap.release()
    writer.release()
    print(f"Vidéo générée : {output_path}")


if __name__ == "__main__":
    base_dir = Path(__file__).resolve().parents[1]
    weights = base_dir / "weights" / "football_detector_best.pt"
    sample_video = base_dir / "datasets" / "sample_veo.mp4"
    out_video = base_dir / "outputs" / "finetuned_sample.mp4"

    run_finetuned_inference(weights_path=weights, video_path=sample_video, output_path=out_video)
