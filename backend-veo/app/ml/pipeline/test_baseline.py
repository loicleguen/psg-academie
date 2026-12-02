"""
Script de test Baseline (pré-entraînement générique) sur un extrait vidéo Veo.
Permet de vérifier le pipeline GPU (RTX 4060) et d'observer les limites
d'un modèle standard avant le fine-tuning sur données football.
"""

from pathlib import Path
import cv2
import supervision as sv
from ultralytics import YOLO


def run_baseline_detection(
    video_path: Path,
    output_path: Path,
    model_name: str = "yolo11n.pt",
    max_seconds: int = 10,
) -> None:
    """Exécute une détection YOLOv11 générique sur les premières secondes d'une vidéo."""
    if not video_path.exists():
        raise FileNotFoundError(f"Vidéo introuvable : {video_path}")

    # Chargement du modèle pré-entraîné sur COCO (classe 0 = person, classe 32 = sports ball)
    model = YOLO(model_name)

    cap = cv2.VideoCapture(str(video_path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    max_frames = int(fps * max_seconds)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(output_path), fourcc, fps, (width, height))

    # Annotateurs Supervision pour un rendu visuel propre
    box_annotator = sv.BoxAnnotator(thickness=2)
    label_annotator = sv.LabelAnnotator(text_scale=0.5, text_thickness=1)

    print(f"Traitement de {max_frames} frames ({max_seconds}s) sur GPU...")

    frame_idx = 0
    while cap.isOpened() and frame_idx < max_frames:
        ret, frame = cap.read()
        if not ret:
            break

        # Inférence à haute résolution (1280px) en filtrant uniquement personnes (0) et ballons (32)
        results = model(frame, imgsz=1280, classes=[0, 32], conf=0.25, verbose=False)[0]
        detections = sv.Detections.from_ultralytics(results)

        labels = [
            f"{model.model.names[class_id]} {conf:.2f}"
            for class_id, conf in zip(detections.class_id, detections.confidence)
        ]

        annotated_frame = box_annotator.annotate(scene=frame.copy(), detections=detections)
        annotated_frame = label_annotator.annotate(
            scene=annotated_frame, detections=detections, labels=labels
        )

        writer.write(annotated_frame)
        frame_idx += 1

        if frame_idx % 50 == 0:
            print(f"  -> {frame_idx}/{max_frames} frames traitées")

    cap.release()
    writer.release()
    print(f"Terminé ! Vidéo générée : {output_path}")


if __name__ == "__main__":
    base_dir = Path(__file__).resolve().parents[1]
    input_video = base_dir / "datasets" / "sample_veo.mp4"
    output_video = base_dir / "outputs" / "baseline_sample.mp4"

    run_baseline_detection(video_path=input_video, output_path=output_video)
