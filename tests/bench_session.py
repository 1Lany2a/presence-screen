"""Measure steady-state CPU of the person model at 1 inference/second.

Thread-pool spin-waiting is the usual suspect for idle CPU burn, so this lets
you toggle it:

    python tests\\bench_session.py --spin 1 --threads 4
    python tests\\bench_session.py --spin 0 --threads 1
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from presence_screen.detector import _letterbox  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--spin", default="1", choices=["0", "1"])
    ap.add_argument("--threads", default="4")
    ap.add_argument("--seconds", default="10")
    args = ap.parse_args()

    frame = cv2.imread(str(ROOT / "tests" / "sample_frame.jpg"))
    if frame is None:
        # No sample picture is shipped (it would be a photo of a person), so
        # synthesise one: timing depends on the tensor shape, not on content.
        rng = np.random.default_rng(0)
        frame = rng.normal(128, 40, (480, 640, 3)).clip(0, 255).astype(np.uint8)

    so = ort.SessionOptions()
    so.intra_op_num_threads = int(args.threads)
    so.inter_op_num_threads = 1
    so.add_session_config_entry("session.intra_op.allow_spinning", args.spin)
    so.add_session_config_entry("session.inter_op.allow_spinning", "0")
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    sess = ort.InferenceSession(
        str(ROOT / "models" / "yolo26n.onnx"), sess_options=so,
        providers=["CPUExecutionProvider"],
    )
    blob, _, _, _ = _letterbox(frame, 640)
    tensor = np.ascontiguousarray(blob[:, :, ::-1].astype(np.float32).transpose(2, 0, 1)[None]) / 255.0
    name = sess.get_inputs()[0].name

    sess.run(None, {name: tensor})  # warmup
    time.sleep(0.5)

    seconds = float(args.seconds)
    c0, t0 = time.process_time(), time.time()
    runs = 0
    while time.time() - t0 < seconds:
        sess.run(None, {name: tensor})
        runs += 1
        time.sleep(1.0)
    elapsed = time.time() - t0
    cpu = time.process_time() - c0
    print(
        f"spin={args.spin} threads={args.threads}: "
        f"{runs} runs in {elapsed:.1f}s, cpu {cpu:.2f}s "
        f"-> {cpu / elapsed * 100:.1f}% of one core, {cpu / max(runs,1)*1000:.0f} ms cpu/run",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
