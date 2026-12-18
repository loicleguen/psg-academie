from pathlib import Path
from types import SimpleNamespace
import subprocess
import time

import cv2
import numpy as np
from ultralytics import YOLO
from ultralytics.trackers.byte_tracker import BYTETracker

PITCH_WIDTH_CM = 10500.0
PITCH_HEIGHT_CM = 6800.0

# 32 repères FIFA (105m x 68m) avec base des poteaux de but (7.32m) en 2, 3, 27, 28
KEYPOINT_DEFS = [
    (0, "Coin haut-gauche", (0.0, 0.0)),
    (1, "Surface gauche - haut ligne de but", (0.0, 1384.0)),
    (2, "Poteau haut - but gauche", (0.0, 3034.0)),
    (3, "Poteau bas - but gauche", (0.0, 3766.0)),
    (4, "Surface gauche - bas ligne de but", (0.0, 5416.0)),
    (5, "Coin bas-gauche", (0.0, 6800.0)),
    (6, "6m gauche - coin haut", (550.0, 2484.0)),
    (7, "6m gauche - coin bas", (550.0, 4316.0)),
    (8, "Point de penalty gauche", (1100.0, 3400.0)),
    (9, "Surface gauche - coin haut", (1650.0, 1384.0)),
    (10, "Arc surface gauche - haut", (1650.0, 2669.0)),
    (11, "Arc surface gauche - bas", (1650.0, 4131.0)),
    (12, "Surface gauche - coin bas", (1650.0, 5416.0)),
    (13, "Ligne mediane - haut", (5250.0, 0.0)),
    (14, "Rond central - haut", (5250.0, 2485.0)),
    (15, "Point central", (5250.0, 3400.0)),
    (16, "Rond central - bas", (5250.0, 4315.0)),
    (17, "Ligne mediane - bas", (5250.0, 6800.0)),
    (18, "Surface droite - coin haut", (8850.0, 1384.0)),
    (19, "Arc surface droite - haut", (8850.0, 2669.0)),
    (20, "Arc surface droite - bas", (8850.0, 4131.0)),
    (21, "Surface droite - coin bas", (8850.0, 5416.0)),
    (22, "Point de penalty droit", (9400.0, 3400.0)),
    (23, "6m droit - coin haut", (9950.0, 2484.0)),
    (24, "6m droit - coin bas", (9950.0, 4316.0)),
    (25, "Coin haut-droit", (10500.0, 0.0)),
    (26, "Surface droite - haut ligne de but", (10500.0, 1384.0)),
    (27, "Poteau haut - but droit", (10500.0, 3034.0)),
    (28, "Poteau bas - but droit", (10500.0, 3766.0)),
    (29, "Surface droite - bas ligne de but", (10500.0, 5416.0)),
    (30, "Coin bas-droit", (10500.0, 6800.0)),
    (31, "Rond central - gauche", (4335.0, 3400.0)),
]

PITCH_KEYPOINTS_CM = np.array([pt for _, _, pt in KEYPOINT_DEFS], dtype=np.float32)


def draw_pitch_radar(width_px: int = 420, height_px: int = 272, pad: int = 0) -> np.ndarray:
    radar = np.full((height_px, width_px, 3), (34, 110, 46), dtype=np.uint8)
    pw = width_px - 2 * pad
    ph = height_px - 2 * pad
    sx = pw / PITCH_WIDTH_CM
    sy = ph / PITCH_HEIGHT_CM

    def pt(x_cm: float, y_cm: float) -> tuple[int, int]:
        return int(round(pad + x_cm * sx)), int(round(pad + y_cm * sy))

    white = (240, 240, 240)
    cv2.rectangle(radar, pt(0, 0), pt(10500, 6800), white, 2)
    cv2.line(radar, pt(5250, 0), pt(5250, 6800), white, 2)
    cv2.circle(radar, pt(5250, 3400), int(round(915 * sx)), white, 2)
    cv2.circle(radar, pt(5250, 3400), 3, white, -1)

    # Surfaces, 6m et poteaux de but
    cv2.rectangle(radar, pt(0, 1384), pt(1650, 5416), white, 2)
    cv2.rectangle(radar, pt(0, 2484), pt(550, 4316), white, 2)
    cv2.circle(radar, pt(1100, 3400), 2, white, -1)
    cv2.circle(radar, pt(0, 3034), 4, (0, 220, 255), -1)
    cv2.circle(radar, pt(0, 3766), 4, (0, 220, 255), -1)

    cv2.rectangle(radar, pt(8850, 1384), pt(10500, 5416), white, 2)
    cv2.rectangle(radar, pt(9950, 2484), pt(10500, 4316), white, 2)
    cv2.circle(radar, pt(9400, 3400), 2, white, -1)
    cv2.circle(radar, pt(10500, 3034), 4, (0, 220, 255), -1)
    cv2.circle(radar, pt(10500, 3766), 4, (0, 220, 255), -1)
    return radar


def calibrate_first_frame(first_frame: np.ndarray) -> np.ndarray:
    """Calibration initiale sur frame 0 avec carte 2D alignée et zoom natif Ctrl+Molette."""
    orig_h, orig_w = first_frame.shape[:2]
    disp_w, disp_h = 1280, 720
    guide_w = 520
    map_w, map_h = guide_w - 20, 340
    pad = 24
    pw, ph = map_w - 2 * pad, map_h - 2 * pad

    # Même fonction de projection que draw_pitch_radar(..., pad=pad) -> zéro décalage
    map_pts = {
        idx: (int(round(pad + x_cm / PITCH_WIDTH_CM * pw)), int(round(pad + y_cm / PITCH_HEIGHT_CM * ph)))
        for idx, _, (x_cm, y_cm) in KEYPOINT_DEFS
    }

    state = {"kp": 13, "placed": {}}
    win_name = "Calibration Frame 0 (Ctrl+Molette = Zoom | Clic carte droite = Choisir point | Entree = Lancer)"
    cv2.namedWindow(win_name, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(win_name, disp_w + guide_w, disp_h)

    def on_mouse(event: int, x: int, y: int, flags: int, param: object) -> None:
        if x < disp_w:
            if event == cv2.EVENT_LBUTTONDOWN:
                state["placed"][state["kp"]] = (x / disp_w * orig_w, y / disp_h * orig_h)
                state["kp"] = (state["kp"] + 1) % 32
        elif event == cv2.EVENT_LBUTTONDOWN:
            mx, my = x - disp_w - 10, y - 20
            if 0 <= mx <= map_w and 0 <= my <= map_h:
                state["kp"] = min(map_pts, key=lambda k: (map_pts[k][0] - mx) ** 2 + (map_pts[k][1] - my) ** 2)

    cv2.setMouseCallback(win_name, on_mouse)
    base_disp = cv2.resize(first_frame, (disp_w, disp_h))
    base_map = draw_pitch_radar(map_w, map_h, pad=pad)

    while True:
        view = base_disp.copy()
        for k, (ox, oy) in state["placed"].items():
            px, py = int(ox / orig_w * disp_w), int(oy / orig_h * disp_h)
            cv2.circle(view, (px, py), 5, (0, 255, 0), -1)
            cv2.putText(view, str(k), (px + 7, py - 5), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 0), 2)

        kp_id, kp_name, _ = KEYPOINT_DEFS[state["kp"]]
        status = f"OK ({len(state['placed'])} pts) - Appuie sur [Entree]" if len(state["placed"]) >= 4 else f"Places: {len(state['placed'])}/4 min"
        cv2.rectangle(view, (0, 0), (disp_w, 38), (20, 20, 20), -1)
        cv2.putText(view, f"{status} | Cible [{kp_id}]: {kp_name}", (12, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.62, (0, 230, 255), 2)

        side = np.full((disp_h, guide_w, 3), (30, 30, 30), dtype=np.uint8)
        gmap = base_map.copy()
        for idx, pt in map_pts.items():
            col = (0, 0, 255) if idx == state["kp"] else ((0, 230, 80) if idx in state["placed"] else (210, 210, 210))
            rad = 8 if idx == state["kp"] else 4
            cv2.circle(gmap, pt, rad, col, -1)
            cv2.putText(gmap, str(idx), (pt[0] + 6, pt[1] - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.40, (255, 255, 255), 1)
        side[20:20 + map_h, 10:10 + map_w] = gmap

        help_txts = [
            "1. Clique sur un numero de la carte ci-dessus",
            "2. Zoome sur l'image (Ctrl + Molette) et clique",
            "   (2, 3 = poteaux gauche | 27, 28 = poteaux droit)",
            "[Z] Annuler dernier point",
            "[Entree] Valider et lancer le suivi automatique",
        ]
        for i, t in enumerate(help_txts):
            cv2.putText(side, t, (16, map_h + 60 + i * 32), cv2.FONT_HERSHEY_SIMPLEX, 0.50, (230, 230, 230), 1)

        cv2.imshow(win_name, np.hstack([view, side]))
        # Ferme proprement si l'utilisateur clique sur la croix [X] de la fenêtre
        if cv2.getWindowProperty(win_name, cv2.WND_PROP_VISIBLE) < 1:
            cv2.destroyAllWindows()
            raise SystemExit("Calibration annulée par l'utilisateur.")

        key = cv2.waitKey(25) & 0xFF
        if key in (ord("q"), ord("Q"), 27):  # Q ou Echap -> quitter immédiatement
            cv2.destroyAllWindows()
            raise SystemExit("Calibration annulée par l'utilisateur.")
        elif key in (ord("z"), ord("Z")) and state["placed"]:
            last_k = list(state["placed"].keys())[-1]
            del state["placed"][last_k]
            state["kp"] = last_k
        elif key in (13, 10, 141, 32) and len(state["placed"]) >= 4:  # Entrée, Pavé num ou Espace
            break

    cv2.destroyAllWindows()
    src = np.array([state["placed"][k] for k in state["placed"]], dtype=np.float32)
    dst = np.array([PITCH_KEYPOINTS_CM[k] for k in state["placed"]], dtype=np.float32)
    H, _ = cv2.findHomography(src, dst, method=cv2.RANSAC, ransacReprojThreshold=50.0)
    return H / H[2, 2]


def build_background_mask(shape: tuple[int, int], boxes_xyxy: np.ndarray | None) -> np.ndarray:
    """Masque à 255 partout sauf autour des joueurs/ballon et du logo Veo."""
    h, w = shape
    mask = np.full((h, w), 255, dtype=np.uint8)
    # Exclut les bords très bas (watermark Veo / abris)
    mask[int(h * 0.88):, :] = 0
    if boxes_xyxy is not None:
        for b in boxes_xyxy:
            x1 = max(0, int(b[0]) - 15)
            y1 = max(0, int(b[1]) - 15)
            x2 = min(w, int(b[2]) + 15)
            y2 = min(h, int(b[3]) + 15)
            mask[y1:y2, x1:x2] = 0
    return mask


def run_homography_test(det_weights: Path, video_path: Path, output_path: Path) -> None:
    det_model = YOLO(str(det_weights))
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Impossible d'ouvrir : {video_path}")

    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))

    ret, first_frame = cap.read()
    if not ret:
        raise RuntimeError("Vidéo vide.")

    # 1. Calibration initiale sur la frame 0 (4 à 6 points)
    H_curr = calibrate_first_frame(first_frame)

    # Revenir à la frame 0 pour traiter toute la vidéo
    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)

    bt_args = SimpleNamespace(
        track_high_thresh=0.45,
        track_low_thresh=0.1,
        new_track_thresh=0.45,
        track_buffer=30,
        match_thresh=0.8,
        fuse_score=True,
        frame_rate=int(fps),
    )
    byte_tracker = BYTETracker(bt_args)

    radar_w, radar_h = 420, 272
    base_radar = draw_pitch_radar(radar_w, radar_h)
    prev_gray: np.ndarray | None = None
    track_pts: np.ndarray | None = None
    lk_params = dict(winSize=(21, 21), maxLevel=3, criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    raw_tmp = output_path.with_name(f"{output_path.stem}_raw.mp4")
    writer = cv2.VideoWriter(str(raw_tmp), cv2.VideoWriter_fourcc(*"mp4v"), fps, (width, height))

    t0 = time.perf_counter()
    frame_num = 0

    while True:
        ret, frame = cap.read()
        if not ret:
            break

        # Détection joueurs & ballon
        det_res = det_model.predict(frame, imgsz=1280, conf=0.35, iou=0.5, classes=[0, 1, 2], max_det=60, device=0, verbose=False)[0]
        boxes_xyxy = det_res.boxes.xyxy.cpu().numpy() if (det_res.boxes is not None and len(det_res.boxes) > 0) else None
        boxes_cls = det_res.boxes.cls.cpu().numpy().astype(int) if boxes_xyxy is not None else np.array([], dtype=int)

        # 2. Suivi optique de la caméra (flux optique Lucas-Kanade hors joueurs)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        bg_mask = build_background_mask((height, width), boxes_xyxy)

        if prev_gray is not None and track_pts is not None and len(track_pts) >= 20:
            next_pts, status, _ = cv2.calcOpticalFlowPyrLK(prev_gray, gray, track_pts, None, **lk_params)
            if next_pts is not None and status is not None:
                good_mask = status.flatten() == 1
                p_prev = track_pts[good_mask].reshape(-1, 2)
                p_next = next_pts[good_mask].reshape(-1, 2)

                if len(p_prev) >= 12:
                    # Transformation caméra entre frame t-1 et frame t
                    H_cam, inliers = cv2.findHomography(p_next, p_prev, method=cv2.RANSAC, ransacReprojThreshold=2.0)
                    if H_cam is not None and inliers is not None and int(inliers.sum()) >= 10:
                        H_curr = H_curr @ H_cam
                        H_curr = H_curr / H_curr[2, 2]
                    track_pts = p_next.reshape(-1, 1, 2)
                else:
                    track_pts = None

        # Rafraîchit les points de repère du décor toutes les 15 frames
        if track_pts is None or len(track_pts) < 80 or frame_num % 15 == 0:
            track_pts = cv2.goodFeaturesToTrack(gray, maxCorners=250, qualityLevel=0.01, minDistance=20, mask=bg_mask)

        prev_gray = gray

        # 3. Projection des joueurs et du ballon sur le radar 2D
        radar = base_radar.copy()
        if boxes_xyxy is not None:
            for box, cls_id in zip(boxes_xyxy, boxes_cls):
                if cls_id == 0:
                    foot = np.array([[[(box[0] + box[2]) / 2.0, box[3]]]], dtype=np.float32)
                    proj = cv2.perspectiveTransform(foot, H_curr)[0][0]
                    rx = int(np.clip(proj[0] / PITCH_WIDTH_CM * radar_w, 0, radar_w - 1))
                    ry = int(np.clip(proj[1] / PITCH_HEIGHT_CM * radar_h, 0, radar_h - 1))
                    cv2.circle(radar, (rx, ry), 5, (0, 255, 255), -1)

            player_mask = np.isin(boxes_cls, [1, 2])
            if player_mask.any():
                tracked = byte_tracker.update(det_res.boxes[player_mask].cpu(), frame)
                for row in tracked:
                    x1, y1, x2, y2, tid = row[:5]
                    cv2.rectangle(frame, (int(x1), int(y1)), (int(x2), int(y2)), (255, 255, 255), 1)
                    foot = np.array([[[(x1 + x2) / 2.0, y2]]], dtype=np.float32)
                    proj = cv2.perspectiveTransform(foot, H_curr)[0][0]
                    rx = int(np.clip(proj[0] / PITCH_WIDTH_CM * radar_w, 0, radar_w - 1))
                    ry = int(np.clip(proj[1] / PITCH_HEIGHT_CM * radar_h, 0, radar_h - 1))
                    cv2.circle(radar, (rx, ry), 6, (255, 120, 40), -1)
                    cv2.circle(radar, (rx, ry), 6, (255, 255, 255), 1)

        # Incrustation du radar 2D
        rx0 = (width - radar_w) // 2
        ry0 = height - radar_h - 16
        frame[ry0:ry0 + radar_h, rx0:rx0 + radar_w] = radar
        n_anchors = len(track_pts) if track_pts is not None else 0
        cv2.putText(frame, f"Ancres suivi camera: {n_anchors}", (rx0, ry0 - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 255), 2)

        writer.write(frame)
        frame_num += 1
        if frame_num % 300 == 0 or frame_num == total_frames:
            print(f"-> Suivi & Homographie : {frame_num}/{total_frames} frames")

    cap.release()
    writer.release()

    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(raw_tmp), "-vcodec", "libx264", "-pix_fmt", "yuv420p", str(output_path)],
        check=True,
    )
    raw_tmp.unlink(missing_ok=True)
    print(f"\nTerminé en {time.perf_counter() - t0:.1f}s. Aperçu H.264 : {output_path}")


if __name__ == "__main__":
    base_dir = Path(__file__).resolve().parents[1]
    run_homography_test(
        det_weights=base_dir / "weights" / "football_detector_best.pt",
        video_path=base_dir / "datasets" / "sample_veo.mp4",
        output_path=base_dir / "outputs" / "homography_test_sample.mp4",
    )
