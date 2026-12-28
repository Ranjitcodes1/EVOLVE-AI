"""
Distance- & Scale-Aware Face Recognition Benchmark for EVOLVE / SnapClass AI
---------------------------------------------------------------------------
Measures YuNet detection rate, face pixel width, ArcFace (512-d) accuracy,
precision, recall, F1, FAR, FRR, and CPU latency across ANY number of
identities and ANY distance buckets.

Expected dataset layout:
  benchmark_dataset/
    enroll/
      <student_id>.jpg   (or <student_id>/photo.jpg)
    distance/
      2m/
        <student_id>.jpg (or <student_id>_anything.jpg)
      5m/
        ...
      8m/
        ...
      12m/
        ...

Usage:
  python benchmark/evaluate_distance.py [dataset_dir]
"""

import json
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np
import onnxruntime as ort

BASE_DIR = Path(__file__).resolve().parent.parent
WEIGHTS_DIR = BASE_DIR / "backend" / "weights"
YUNET_PATH = str(WEIGHTS_DIR / "face_detection_yunet_2023mar.onnx")
SFACE_PATH = str(WEIGHTS_DIR / "face_recognition_sface_2021dec.onnx")
ARCFACE_PATH = str(WEIGHTS_DIR / "arcface_512d.onnx")

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
MIN_CLASSROOM_FACE_PX = 28
MIN_CLASSROOM_CONF = 0.45


class DistanceBenchmarkPipeline:
    def __init__(self):
        if not Path(YUNET_PATH).exists() or not Path(SFACE_PATH).exists() or not Path(ARCFACE_PATH).exists():
            raise FileNotFoundError(
                f"Missing ONNX weights in {WEIGHTS_DIR}. "
                "Ensure YuNet, SFace, and ArcFace ONNX files exist."
            )
        self.detector = cv2.FaceDetectorYN.create(
            YUNET_PATH, "", (320, 320), score_threshold=0.4, nms_threshold=0.3
        )
        self.sface = cv2.FaceRecognizerSF.create(SFACE_PATH, "")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        opts.enable_cpu_mem_arena = False
        self.arcface = ort.InferenceSession(
            ARCFACE_PATH, sess_options=opts, providers=["CPUExecutionProvider"]
        )
        self.arc_input = self.arcface.get_inputs()[0].name
        self.arc_output = self.arcface.get_outputs()[0].name

    def extract_primary_face(
        self, img: np.ndarray, min_px: int = 28, min_conf: float = 0.45
    ) -> Tuple[Optional[np.ndarray], Optional[Tuple[int, int]], float, float]:
        h, w = img.shape[:2]
        self.detector.setInputSize((w, h))
        t0 = time.perf_counter()
        _, faces = self.detector.detect(img)
        det_ms = (time.perf_counter() - t0) * 1000.0

        if faces is None or len(faces) == 0:
            return None, None, det_ms, 0.0

        # Pick largest valid face
        valid = [
            f for f in faces
            if int(f[2]) >= min_px and int(f[3]) >= min_px and float(f[14]) >= min_conf
        ]
        if not valid:
            return None, None, det_ms, 0.0

        face = max(valid, key=lambda f: f[2] * f[3])
        fw, fh = int(face[2]), int(face[3])

        t1 = time.perf_counter()
        aligned = self.sface.alignCrop(img, face)
        rgb = cv2.cvtColor(aligned, cv2.COLOR_BGR2RGB)
        resized = cv2.resize(rgb, (112, 112)).astype(np.float32)
        blob = np.expand_dims((resized - 127.5) / 128.0, axis=0)
        vec = self.arcface.run([self.arc_output], {self.arc_input: blob})[0].flatten()
        norm = np.linalg.norm(vec)
        if norm > 0:
            vec = vec / norm
        emb_ms = (time.perf_counter() - t1) * 1000.0
        return vec.astype(np.float32), (fw, fh), det_ms, emb_ms


def _discover_enrollment_images(enroll_dir: Path) -> Dict[str, Path]:
    identities: Dict[str, Path] = {}
    if not enroll_dir.exists():
        return identities
    for item in sorted(enroll_dir.iterdir()):
        if item.is_file() and item.suffix.lower() in IMAGE_EXTS:
            identities[item.stem] = item
        elif item.is_dir():
            imgs = sorted(p for p in item.iterdir() if p.suffix.lower() in IMAGE_EXTS)
            if imgs:
                identities[item.name] = imgs[0]
    return identities


def _infer_label(img_path: Path, known_ids: List[str]) -> str:
    stem = img_path.stem
    if stem in known_ids:
        return stem
    prefix = stem.split("_")[0]
    if prefix in known_ids:
        return prefix
    parent_name = img_path.parent.name
    if parent_name in known_ids:
        return parent_name
    return stem


def _compute_metrics(y_true_match: List[bool], y_pred_match: List[bool], top1_correct: int, detected: int, total: int) -> Dict[str, float]:
    tp = sum(1 for t, p in zip(y_true_match, y_pred_match) if t and p)
    fp = sum(1 for t, p in zip(y_true_match, y_pred_match) if not t and p)
    fn = sum(1 for t, p in zip(y_true_match, y_pred_match) if t and not p)
    tn = sum(1 for t, p in zip(y_true_match, y_pred_match) if not t and not p)

    precision = (tp / (tp + fp) * 100.0) if (tp + fp) > 0 else 0.0
    recall = (tp / (tp + fn) * 100.0) if (tp + fn) > 0 else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    far = (fp / (fp + tn) * 100.0) if (fp + tn) > 0 else 0.0
    frr = (fn / (tp + fn) * 100.0) if (tp + fn) > 0 else 0.0
    det_rate = (detected / total * 100.0) if total > 0 else 0.0
    top1_acc = (top1_correct / total * 100.0) if total > 0 else 0.0

    return {
        "total_images": total,
        "detected": detected,
        "detection_rate_pct": round(det_rate, 2),
        "top1_accuracy_pct": round(top1_acc, 2),
        "precision_pct": round(precision, 2),
        "recall_pct": round(recall, 2),
        "f1_pct": round(f1, 2),
        "far_pct": round(far, 2),
        "frr_pct": round(frr, 2),
    }


def evaluate_distance(dataset_dir: str, default_threshold: float = 0.32):
    root = Path(dataset_dir)
    enroll_dir = root / "enroll"
    distance_dir = root / "distance"

    if not enroll_dir.exists() or not distance_dir.exists():
        print("=" * 72)
        print("Distance benchmark dataset not found.")
        print(f"Expected:\n  {enroll_dir}/<student_id>.jpg\n  {distance_dir}/<distance_label>/<student_id>.jpg")
        print("=" * 72)
        return

    pipe = DistanceBenchmarkPipeline()
    enroll_map = _discover_enrollment_images(enroll_dir)
    if not enroll_map:
        print(f"No enrollment images found in {enroll_dir}")
        return

    print(f"Enrolling {len(enroll_map)} identities from {enroll_dir}...")
    gallery_ids: List[str] = []
    gallery_vecs: List[np.ndarray] = []
    for sid, path in enroll_map.items():
        img = cv2.imread(str(path))
        if img is None:
            continue
        vec, _, _, _ = pipe.extract_primary_face(img, min_px=50, min_conf=0.45)
        if vec is not None:
            gallery_ids.append(sid)
            gallery_vecs.append(vec)
        else:
            print(f"  [WARN] No valid enrollment face in {path.name}")

    if not gallery_vecs:
        print("No valid enrollment embeddings extracted.")
        return

    gallery_mat = np.stack(gallery_vecs, axis=0)
    print(f"Enrolled gallery size: {len(gallery_ids)} students (dynamic — no fixed cap).\n")

    distance_buckets = sorted(d for d in distance_dir.iterdir() if d.is_dir())
    report = {
        "gallery_size": len(gallery_ids),
        "default_threshold": default_threshold,
        "buckets": {},
    }

    print("=" * 92)
    print(f"{'Distance':<10} | {'Det%':>6} | {'AvgPx':>6} | {'Top1%':>6} | {'Prec%':>6} | {'Rec%':>6} | {'F1%':>6} | {'FAR%':>6} | {'BestTh':>6} | {'MatchMs':>7}")
    print("-" * 92)

    for bucket in distance_buckets:
        imgs = sorted(p for p in bucket.rglob("*") if p.is_file() and p.suffix.lower() in IMAGE_EXTS)
        if not imgs:
            continue

        total = len(imgs)
        detected = 0
        top1_correct_default = 0
        face_widths: List[int] = []
        det_latencies: List[float] = []
        emb_latencies: List[float] = []
        probe_vecs: List[np.ndarray] = []
        probe_labels: List[str] = []

        for p in imgs:
            img = cv2.imread(str(p))
            if img is None:
                continue
            label = _infer_label(p, gallery_ids)
            vec, dims, det_ms, emb_ms = pipe.extract_primary_face(
                img, min_px=MIN_CLASSROOM_FACE_PX, min_conf=MIN_CLASSROOM_CONF
            )
            det_latencies.append(det_ms)
            if vec is None or dims is None:
                continue
            detected += 1
            face_widths.append(min(dims[0], dims[1]))
            emb_latencies.append(emb_ms)
            probe_vecs.append(vec)
            probe_labels.append(label)

        # Vectorized matching
        y_true_all: List[bool] = []
        y_pred_default: List[bool] = []
        best_th = default_threshold
        best_f1 = -1.0
        match_ms = 0.0

        if probe_vecs:
            probe_mat = np.stack(probe_vecs, axis=0)
            t_m = time.perf_counter()
            sim_mat = probe_mat @ gallery_mat.T
            match_ms = (time.perf_counter() - t_m) * 1000.0
            best_idx = np.argmax(sim_mat, axis=1)
            best_sim = sim_mat[np.arange(len(probe_vecs)), best_idx]

            # Default threshold metrics
            for i, label in enumerate(probe_labels):
                pred_id = gallery_ids[int(best_idx[i])]
                score = float(best_sim[i])
                is_known = label in gallery_ids
                is_correct_id = is_known and (pred_id == label)
                if score >= default_threshold and is_correct_id:
                    top1_correct_default += 1
                y_true_all.append(is_correct_id)
                y_pred_default.append(score >= default_threshold)

            # Threshold sweep for optimal F1 in this distance bucket
            for t_int in range(15, 75):
                th = t_int / 100.0
                preds = [float(s) >= th for s in best_sim]
                m = _compute_metrics(y_true_all, preds, 0, detected, total)
                if m["f1_pct"] > best_f1:
                    best_f1 = m["f1_pct"]
                    best_th = th

        metrics = _compute_metrics(y_true_all, y_pred_default, top1_correct_default, detected, total)
        avg_px = round(float(np.mean(face_widths)), 1) if face_widths else 0.0
        metrics.update({
            "min_face_px": min(face_widths) if face_widths else 0,
            "avg_face_px": avg_px,
            "max_face_px": max(face_widths) if face_widths else 0,
            "avg_det_ms": round(float(np.mean(det_latencies)), 2) if det_latencies else 0.0,
            "avg_arcface_ms": round(float(np.mean(emb_latencies)), 2) if emb_latencies else 0.0,
            "vectorized_match_ms": round(match_ms, 3),
            "optimal_f1_threshold": best_th,
            "optimal_f1_pct": best_f1 if best_f1 >= 0 else 0.0,
        })
        report["buckets"][bucket.name] = metrics

        print(
            f"{bucket.name:<10} | {metrics['detection_rate_pct']:>5.1f}% | {avg_px:>5.1f} | "
            f"{metrics['top1_accuracy_pct']:>5.1f}% | {metrics['precision_pct']:>5.1f}% | "
            f"{metrics['recall_pct']:>5.1f}% | {metrics['f1_pct']:>5.1f}% | "
            f"{metrics['far_pct']:>5.1f}% | {best_th:>6.2f} | {match_ms:>6.2f}"
        )

    print("=" * 92)
    out_path = BASE_DIR / "benchmark" / "distance_benchmark_results.json"
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Saved report to: {out_path}")


if __name__ == "__main__":
    dataset_arg = sys.argv[1] if len(sys.argv) > 1 else "benchmark_dataset"
    evaluate_distance(dataset_arg)
