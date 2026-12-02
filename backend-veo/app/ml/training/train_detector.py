"""
Script de fine-tuning YOLOv11m pour la détection football (ball, goalkeeper, player, referee).
Optimisé pour GPU NVIDIA RTX 4060 (8 Go VRAM) à haute résolution (1280px) et petits objets.
"""

import shutil
from pathlib import Path
from ultralytics import YOLO


def train_football_detector(
    data_yaml: Path,
    weights_dir: Path,
    base_model: str = "yolo11m.pt",
    epochs: int = 80,
    imgsz: int = 1280,
    batch: int = 2,
) -> Path:
    """Entraîne YOLOv11m sur le dataset fusionné et copie les meilleurs poids dans weights/."""
    if not data_yaml.exists():
        raise FileNotFoundError(f"Fichier data.yaml introuvable : {data_yaml}")

    weights_dir.mkdir(parents=True, exist_ok=True)
    base_weights_path = weights_dir / base_model

    # Télécharge yolo11m.pt directement dans app/ml/weights/ s'il n'y est pas encore
    model = YOLO(str(base_weights_path))

    project_dir = weights_dir.parent / "outputs" / "training_runs"

    results = model.train(
        data=str(data_yaml),
        epochs=epochs,
        patience=20,
        imgsz=imgsz,
        batch=batch,
        device=0,
        amp=True,
        workers=2,
        optimizer="AdamW",
        lr0=0.0007,
        cos_lr=True,
        # Augmentations optimisées petits ballons & conditions nocturnes
        mosaic=1.0,
        close_mosaic=15,
        copy_paste=0.35,
        mixup=0.0,
        fliplr=0.5,
        flipud=0.0,
        scale=0.5,
        hsv_h=0.015,
        hsv_s=0.7,
        hsv_v=0.45,
        project=str(project_dir),
        name="yolo11m_football_v2",
        exist_ok=True,
    )

    best_trained_weights = Path(results.save_dir) / "weights" / "best.pt"
    target_best_weights = weights_dir / "football_detector_best.pt"

    if best_trained_weights.exists():
        shutil.copy2(best_trained_weights, target_best_weights)
        print(f"Meilleurs poids v2 copiés vers : {target_best_weights}")

    return target_best_weights


if __name__ == "__main__":
    base_dir = Path(__file__).resolve().parents[1]
    dataset_yaml = base_dir / "datasets" / "merged_football_v2" / "data.yaml"
    weights_folder = base_dir / "weights"

    train_football_detector(
        data_yaml=dataset_yaml,
        weights_dir=weights_folder,
        base_model="yolo11m.pt",
        epochs=80,
        imgsz=1280,
        batch=2,
    )
