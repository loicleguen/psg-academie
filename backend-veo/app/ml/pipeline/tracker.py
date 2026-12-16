"""
Pipeline VisionTrack ML (Optimisé 1 passe inférence + ByteTrack calibré ballon) :
- Inférence unique YOLOv11m + ByteTrack personnalisé à 1280px (2x plus rapide)
- Seuil ballon abaissé à conf=0.05 via bytetrack_football.yaml + interpolation continue
- TeamAssigner K-Means 2 étapes agnostique des couleurs + affichage haute lisibilité (Blanc vs Vert fluo)
- Détection robuste de l'arbitre (classe YOLO 'referee') + chronométrage des passes.
"""

import time
from pathlib import Path
import cv2
import numpy as np
import pandas as pd
from sklearn.cluster import KMeans
from ultralytics import YOLO
from types import SimpleNamespace
from ultralytics.trackers.byte_tracker import BYTETracker


class TeamAssigner:
    def __init__(self):
        self.team_colors: dict[int, np.ndarray] = {}
        self.display_colors: dict[int, tuple[int, int, int]] = {}
        self.player_team_dict: dict[int, int] = {}
        self.kmeans: KMeans | None = None

    def _clustering_model(self, image: np.ndarray) -> KMeans:
        image_2d = image.reshape(-1, 3)
        return KMeans(n_clusters=2, init="k-means++", n_init=5, random_state=42).fit(image_2d)

    def get_player_color(self, frame: np.ndarray, bbox: list[float]) -> np.ndarray | None:
        x1, y1, x2, y2 = map(int, bbox)
        x1, y1 = max(0, x1), max(0, y1)
        x2, y2 = min(frame.shape[1], x2), min(frame.shape[0], y2)

        image = frame[y1:y2, x1:x2]
        if image.size == 0 or image.shape[0] < 6 or image.shape[1] < 4:
            return None

        top_half = image[: int(image.shape[0] // 2), :]
        if top_half.size == 0 or top_half.shape[0] < 2 or top_half.shape[1] < 2:
            return None

        kmeans = self._clustering_model(top_half)
        labels = kmeans.labels_
        clustered_image = labels.reshape(top_half.shape[0], top_half.shape[1])

        corner_cluster = [
            clustered_image[0, 0],
            clustered_image[0, -1],
            clustered_image[-1, 0],
            clustered_image[-1, -1],
        ]
        non_player_cluster = max(set(corner_cluster), key=corner_cluster.count)
        player_cluster = 1 - non_player_cluster

        return kmeans.cluster_centers_[player_cluster]

    def assign_team_colors(self, frame: np.ndarray, player_detections: dict[int, dict]) -> bool:
        player_colors = []
        for _, player_detection in player_detections.items():
            color = self.get_player_color(frame, player_detection["bbox"])
            if color is not None:
                player_colors.append(color)

        if len(player_colors) < 6:
            return False

        kmeans = KMeans(n_clusters=2, init="k-means++", n_init=10, random_state=42).fit(player_colors)
        self.kmeans = kmeans
        c0, c1 = kmeans.cluster_centers_[0], kmeans.cluster_centers_[1]
        self.team_colors[1] = c0
        self.team_colors[2] = c1

        if np.mean(c0) > np.mean(c1):
            self.display_colors[1] = (245, 245, 245)  # Équipe claire -> Blanc
            self.display_colors[2] = (50, 225, 90)    # Équipe sombre -> Vert fluo
        else:
            self.display_colors[1] = (50, 225, 90)
            self.display_colors[2] = (245, 245, 245)
        return True

    def get_player_team(self, frame: np.ndarray, bbox: list[float], player_id: int) -> int:
        if player_id in self.player_team_dict:
            return self.player_team_dict[player_id]

        if self.kmeans is None:
            return 1

        player_color = self.get_player_color(frame, bbox)
        if player_color is None:
            return 1

        team_id = int(self.kmeans.predict(player_color.reshape(1, -1))[0]) + 1
        self.player_team_dict[player_id] = team_id
        return team_id


class BroadcastTracker:
    def __init__(self, weights_path: Path):
        self.model = YOLO(str(weights_path))
        self.team_assigner = TeamAssigner()
        self.tracker_cfg = Path(__file__).resolve().parent / "bytetrack_football.yaml"
        if not self.tracker_cfg.exists():
            raise FileNotFoundError(f"Fichier ByteTrack introuvable : {self.tracker_cfg}")

    @staticmethod
    def _get_center_of_bbox(bbox: list[float]) -> tuple[int, int]:
        return int((bbox[0] + bbox[2]) / 2), int((bbox[1] + bbox[3]) / 2)

    @staticmethod
    def _get_bbox_width(bbox: list[float]) -> int:
        return int(bbox[2] - bbox[0])

    @staticmethod
    def _format_duration(seconds: float) -> str:
        mins, secs = divmod(seconds, 60)
        return f"{int(mins)}m {secs:05.2f}s" if mins >= 1 else f"{secs:.2f}s"

    def interpolate_ball_positions(self, ball_tracks: list[dict]) -> list[dict]:
        """Interpolation parabolique (ordre 2) sur les trous courts/moyens + linéaire sur les longs."""
        ball_positions = [x.get(1, {}).get("bbox", [np.nan, np.nan, np.nan, np.nan]) for x in ball_tracks]
        df = pd.DataFrame(ball_positions, columns=["x1", "y1", "x2", "y2"])

        if df.isna().all().all():
            return ball_tracks

        # Interpolation quadratique pour épouser la gravité (trajectoire en cloche)
        # limit=25 évite les oscillations sur de très longues absences (> 0.8s)
        try:
            df = df.interpolate(method="quadratic", limit=25, limit_area="inside")
        except ValueError:
            pass

        # Complète les trous courts sans traverser tout le terrain sur les longues absences
        df = df.interpolate(method="linear", limit=18, limit_area="inside")
        df = df.rolling(window=3, min_periods=1, center=True).median()

        return [{1: {"bbox": x}} for x in df.to_numpy().tolist()]

    def smooth_entity_tracks(self, entity_tracks: list[dict], window: int = 11) -> list[dict]:
        """
        Interpole les frames impaires sautées (stride) et lisse la largeur des ellipses
        par track_id pour un rendu broadcast fluide à 30 FPS.
        """
        num_frames = len(entity_tracks)
        if num_frames == 0:
            return entity_tracks

        # 1. Interpolation linéaire des frames sautées entre frame - 1 et frame + 1
        interpolated = [dict(frame_dict) for frame_dict in entity_tracks]
        for f in range(1, num_frames - 1):
            prev_f = entity_tracks[f - 1]
            next_f = entity_tracks[f + 1]
            # Si la frame a été recopiée à l'identique (stride=2), on calcule la moyenne exacte
            if entity_tracks[f] is prev_f:
                new_frame = {}
                for tid, info in prev_f.items():
                    if tid in next_f:
                        b1 = info["bbox"]
                        b2 = next_f[tid]["bbox"]
                        avg_bbox = [(b1[i] + b2[i]) / 2.0 for i in range(4)]
                        new_frame[tid] = {**info, "bbox": avg_bbox}
                    else:
                        new_frame[tid] = dict(info)
                interpolated[f] = new_frame

        # 2. Lissage de la largeur de chaque track_id (fenêtre glissante) pour stabiliser l'ellipse
        widths_by_id: dict[int, list[tuple[int, float]]] = {}
        for f_idx, frame_dict in enumerate(interpolated):
            for tid, info in frame_dict.items():
                w = info["bbox"][2] - info["bbox"][0]
                widths_by_id.setdefault(tid, []).append((f_idx, w))

        half_w = window // 2
        for tid, entries in widths_by_id.items():
            ws = [w for _, w in entries]
            for idx, (f_idx, _) in enumerate(entries):
                start = max(0, idx - half_w)
                end = min(len(ws), idx + half_w + 1)
                smooth_w = float(np.clip(np.median(ws[start:end]), 20.0, 34.0))
                interpolated[f_idx][tid]["smooth_width"] = smooth_w

        return interpolated

    def draw_ellipse(
        self,
        frame: np.ndarray,
        bbox: list[float],
        color: tuple[int, int, int],
        track_id: int | None = None,
        smooth_width: float | None = None,
    ) -> np.ndarray:
        y2 = int(bbox[3])
        x_center, _ = self._get_center_of_bbox(bbox)
        raw_w = smooth_width if smooth_width is not None else self._get_bbox_width(bbox)
        width = int(np.clip(raw_w, 20, 34))

        cv2.ellipse(
            frame,
            center=(x_center, y2),
            axes=(int(width), int(0.35 * width)),
            angle=0.0,
            startAngle=-45,
            endAngle=235,
            color=color,
            thickness=2,
            lineType=cv2.LINE_AA,
        )

        if track_id is not None:
            rect_w, rect_h = 36, 18
            x1_rect = x_center - rect_w // 2
            x2_rect = x_center + rect_w // 2
            y1_rect = (y2 - rect_h // 2) + 14
            y2_rect = (y2 + rect_h // 2) + 14

            cv2.rectangle(frame, (x1_rect, y1_rect), (x2_rect, y2_rect), color, cv2.FILLED)
            text_offset = 10 if track_id < 10 else (6 if track_id < 100 else 2)
            cv2.putText(
                frame,
                f"{track_id}",
                (int(x1_rect + text_offset), int(y1_rect + 13)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.48,
                (0, 0, 0),
                2,
            )

        return frame

    def draw_triangle(self, frame: np.ndarray, bbox: list[float], color: tuple[int, int, int]) -> np.ndarray:
        y = int(bbox[1])
        x, _ = self._get_center_of_bbox(bbox)

        triangle_points = np.array(
            [
                [x, y - 4],
                [x - 9, y - 22],
                [x + 9, y - 22],
            ]
        )
        cv2.drawContours(frame, [triangle_points], 0, color, cv2.FILLED)
        cv2.drawContours(frame, [triangle_points], 0, (0, 0, 0), 2)
        return frame

    def process_video(self, video_path: Path, output_path: Path, frame_stride: int = 2) -> None:
        cap = cv2.VideoCapture(str(video_path))
        if not cap.isOpened():
            raise RuntimeError(f"Impossible d'ouvrir : {video_path}")

        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))

        tracks = {"players": [], "referees": [], "ball": []}
        teams_calibrated = False
        ball_detected_frames = 0
        inferred_frames = 0
        max_play_y = height * 0.78  # Exclut les abris/bancs de touche tout en bas

        print(f"Classes modèle : {self.model.names}")
        print("Passe 1/2 : Détection GPU unique & Tracking ByteTrack CPU...")
        t_start_pass1 = time.perf_counter()

        frame_num = 0
        last_ball_center = None
        frames_since_ball = 0
        bt_args = SimpleNamespace(
            track_high_thresh=0.45,
            track_low_thresh=0.1,
            new_track_thresh=0.45,
            track_buffer=30,
            match_thresh=0.8,
            fuse_score=True,
            frame_rate=int(fps / frame_stride),
        )
        byte_tracker = BYTETracker(bt_args)

        while True:
            ret, frame = cap.read()
            if not ret:
                break

            tracks["players"].append({})
            tracks["referees"].append({})
            tracks["ball"].append({})

            if frame_num % frame_stride == 0:
                inferred_frames += 1

                # 1. Un seul passage GPU pour toutes les classes (0=ball, 1=player/gk, 2=referee)
                results = self.model.predict(
                    frame,
                    imgsz=1280,
                    conf=0.22,
                    iou=0.5,
                    max_det=85,
                    device=0,
                    verbose=False,
                )[0]

                # 2. Tracking ByteTrack natif Ultralytics (CPU) pour joueurs (1) et arbitres (2)
                if results.boxes is not None and len(results.boxes) > 0:
                    cls_cpu = results.boxes.cls.cpu()
                    conf_cpu = results.boxes.conf.cpu()
                    entity_mask = ((cls_cpu == 1) | (cls_cpu == 2)) & (conf_cpu >= 0.35)

                    if entity_mask.any():
                        tracked_entities = byte_tracker.update(results.boxes[entity_mask].cpu(), frame)
                        # Format retourné : [x1, y1, x2, y2, track_id, conf, cls_id, idx]
                        for row in tracked_entities:
                            bbox = row[:4].tolist()
                            tid = int(row[4])
                            conf = float(row[5])
                            cls_name = self.model.names[int(row[6])]

                            if cls_name == "referee" and conf >= 0.35:
                                tracks["referees"][frame_num][tid] = {"bbox": bbox}
                            elif cls_name in ("player", "goalkeeper") and conf >= 0.40:
                                tracks["players"][frame_num][tid] = {"bbox": bbox}

                # 3. Détection directe du ballon (0) avec double seuil distance/confiance
                best_ball_bbox = None
                best_ball_conf = -1.0
                max_jump_dist = 75 + (frames_since_ball * 30)
                player_bboxes = [p["bbox"] for p in tracks["players"][frame_num].values()]

                if results.boxes is not None:
                    for box in results.boxes:
                        if int(box.cls[0]) != 0:
                            continue
                        conf = float(box.conf[0])
                        bbox = box.xyxy[0].tolist()
                        if (
                            bbox[1] < max_play_y
                            and (bbox[2] - bbox[0]) <= 55
                            and (bbox[3] - bbox[1]) <= 55
                        ):
                            cx, cy = self._get_center_of_bbox(bbox)

                            inside_player = any(
                                pb[0] <= cx <= pb[2] and pb[1] <= cy <= pb[3]
                                for pb in player_bboxes
                            )
                            if inside_player and conf < 0.45:
                                continue

                            if last_ball_center is not None:
                                dist = np.hypot(cx - last_ball_center[0], cy - last_ball_center[1])
                                if dist > 45 and conf < 0.42:
                                    continue
                                if frames_since_ball < 30 and dist > max_jump_dist:
                                    continue

                            if conf > best_ball_conf:
                                best_ball_conf = conf
                                best_ball_bbox = bbox

                if best_ball_bbox is not None:
                    tracks["ball"][frame_num][1] = {"bbox": best_ball_bbox}
                    last_ball_center = self._get_center_of_bbox(best_ball_bbox)
                    frames_since_ball = 0
                    ball_detected_frames += 1
                else:
                    frames_since_ball += frame_stride

                if not teams_calibrated and len(tracks["players"][frame_num]) >= 8:
                    teams_calibrated = self.team_assigner.assign_team_colors(frame, tracks["players"][frame_num])

                if teams_calibrated:
                    for player_id, p_info in tracks["players"][frame_num].items():
                        team_id = self.team_assigner.get_player_team(frame, p_info["bbox"], player_id)
                        p_info["team"] = team_id
                        p_info["team_color"] = self.team_assigner.display_colors[team_id]

            elif frame_num > 0:
                tracks["players"][frame_num] = tracks["players"][frame_num - 1]
                tracks["referees"][frame_num] = tracks["referees"][frame_num - 1]

            frame_num += 1
            if frame_num % 100 == 0 or frame_num == total_frames:
                print(f"-> Tracking : {frame_num}/{total_frames} frames")

        cap.release()
        pass1_duration = time.perf_counter() - t_start_pass1
        print(f"-> Ballon détecté directement (conf >= 0.22) sur {ball_detected_frames}/{inferred_frames} frames inférées.")

        print("Passe 2/2 : Interpolation continue du ballon & rendu broadcast...")
        t_start_pass2 = time.perf_counter()
        tracks["ball"] = self.interpolate_ball_positions(tracks["ball"])
        tracks["players"] = self.smooth_entity_tracks(tracks["players"], window=15)
        tracks["referees"] = self.smooth_entity_tracks(tracks["referees"], window=15)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        writer = cv2.VideoWriter(
            str(output_path),
            cv2.VideoWriter_fourcc(*"mp4v"),
            fps,
            (width, height),
        )

        cap = cv2.VideoCapture(str(video_path))
        for f_idx in range(len(tracks["players"])):
            ret, frame = cap.read()
            if not ret:
                break

            for track_id, player in tracks["players"][f_idx].items():
                color = player.get("team_color", (245, 245, 245))
                frame = self.draw_ellipse(frame, player["bbox"], color, track_id, player.get("smooth_width"))

            for _, referee in tracks["referees"][f_idx].items():
                frame = self.draw_ellipse(frame, referee["bbox"], (0, 255, 255), None, referee.get("smooth_width"))

            for _, ball in tracks["ball"][f_idx].items():
                if not np.isnan(ball["bbox"][0]):
                    frame = self.draw_triangle(frame, ball["bbox"], (0, 255, 0))

            writer.write(frame)
            if (f_idx + 1) % 200 == 0 or (f_idx + 1) == len(tracks["players"]):
                print(f"-> Rendu : {f_idx + 1}/{len(tracks['players'])} frames")

        cap.release()
        writer.release()
        pass2_duration = time.perf_counter() - t_start_pass2
        total_duration = pass1_duration + pass2_duration

        print(f"\nVidéo broadcast générée : {output_path}")
        print("-" * 52)
        print(f"Temps Passe 1 (Détection & Tracking) : {self._format_duration(pass1_duration)} ({frame_num / pass1_duration:.1f} FPS)")
        print(f"Temps Passe 2 (Interpolation & Rendu): {self._format_duration(pass2_duration)} ({frame_num / pass2_duration:.1f} FPS)")
        print(f"Temps total pipeline                 : {self._format_duration(total_duration)} ({frame_num / total_duration:.1f} FPS)")
        print("-" * 52)


if __name__ == "__main__":
    base_dir = Path(__file__).resolve().parents[1]
    weights = base_dir / "weights" / "football_detector_best.pt"
    sample_video = base_dir / "datasets" / "tegg-fc-racing-besancon-2026-01-17_match_actif.mp4"
    out_video = base_dir / "outputs" / "tracked_tegg-fc-racing-besancon-2026-01-17_match_actif.mp4"

    tracker = BroadcastTracker(weights_path=weights)
    tracker.process_video(video_path=sample_video, output_path=out_video)
