import os
from pathlib import Path
from roboflow import Roboflow


def download_football_dataset(api_key: str, output_dir: Path) -> Path:
    """Télécharge le dataset Roboflow Football au format YOLOv8/YOLOv11."""
    rf = Roboflow(api_key=api_key)
    project = rf.workspace("roboflow-jvuqo").project("football-players-detection-3zvbc")

    # On récupère dynamiquement la dernière version générée du projet
    versions = project.versions()
    latest_version = versions[0] if versions else project.version(1)
    print(f"Versions disponibles : {[v.version for v in versions]} -> Téléchargement v{latest_version.version}")

    dataset = latest_version.download("yolov8", location=str(output_dir))
    return Path(dataset.location)


if __name__ == "__main__":
    base_dir = Path(__file__).resolve().parents[1]
    target_dir = base_dir / "datasets" / "football-detection"

    api_key = os.getenv("ROBOFLOW_API_KEY")
    if not api_key:
        raise ValueError(
            "Clé API manquante. Définis-la dans ton terminal avant de lancer :\n"
            "export ROBOFLOW_API_KEY='ta_cle_ici'"
        )

    dataset_path = download_football_dataset(api_key=api_key, output_dir=target_dir)
    print(f"Dataset téléchargé avec succès dans : {dataset_path}")
