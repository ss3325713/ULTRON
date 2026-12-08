"""ULTRON Real-Time Vision & Attention Detector.

Lightweight, optimized for HP EliteBook 745 G2 (AMD A10 APU):
- Haar cascades for face & eye tracking (< 3% CPU)
- YOLOv8n ONNX model for phone / distraction object detection
- Thread-safe state & JPEG stream for mobile/web monitoring
"""

import cv2
import numpy as np
import threading
import time
import os
from typing import Dict, Any, Optional
from config import MODELS_DIR, CAMERA_INDEX, VISION_FPS

# COCO class indexes for YOLOv8
CLS_PERSON = 0
CLS_CELL_PHONE = 67
CLS_BOOK = 73


class VisionDetector:
    def __init__(self, camera_idx: int = CAMERA_INDEX, target_fps: int = VISION_FPS):
        self.camera_idx = camera_idx
        self.target_fps = target_fps
        self.frame_delay = 1.0 / max(target_fps, 1)

        # Paths
        self.face_cascade_path = str(MODELS_DIR / "haarcascade_frontalface_default.xml")
        self.eye_cascade_path = str(MODELS_DIR / "haarcascade_eye.xml")
        self.yolo_path = str(MODELS_DIR / "yolov8n.onnx")

        # Load classifiers
        self.face_cascade = cv2.CascadeClassifier(self.face_cascade_path)
        self.eye_cascade = cv2.CascadeClassifier(self.eye_cascade_path)

        # Load YOLO ONNX if available
        self.yolo_net = None
        if os.path.exists(self.yolo_path):
            try:
                self.yolo_net = cv2.dnn.readNetFromONNX(self.yolo_path)
                self.yolo_net.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
                self.yolo_net.setPreferableTarget(cv2.dnn.DNN_TARGET_CPU)
            except Exception as e:
                print(f"[Vision] Warning: Could not load YOLO ONNX: {e}")

        # State tracking
        self.lock = threading.Lock()
        self.running = False
        self._stop_event = threading.Event()
        self._stop_event.set()
        self.thread: Optional[threading.Thread] = None

        self.latest_frame_jpeg: Optional[bytes] = None
        self.latest_raw_jpeg: Optional[bytes] = None
        self.latest_state: Dict[str, Any] = {
            "camera_active": False,
            "present": False,
            "looking_at_screen": False,
            "eyes_open": True,
            "phone_detected": False,
            "reading_book": False,
            "fatigue_level": "normal",  # normal, drowsy, sleeping
            "last_seen_sec_ago": 0.0,
            "distraction_sec": 0,
            "fps": 0.0,
        }

        # Timers
        self.last_seen_time = time.time()
        self.eyes_closed_since: Optional[float] = None
        self.phone_seen_since: Optional[float] = None

    def _reset_stopped_state_locked(self):
        self.latest_frame_jpeg = None
        self.latest_raw_jpeg = None
        self.latest_state.update({
            "camera_active": False,
            "present": False,
            "looking_at_screen": False,
            "phone_detected": False,
            "reading_book": False,
            "fatigue_level": "normal",
            "distraction_sec": 0,
            "fps": 0.0,
        })

    def start(self):
        with self.lock:
            if self.running:
                return
            cv2.setNumThreads(1)
            self._stop_event.clear()
            self.running = True
            self.latest_state["camera_active"] = True
            self.thread = threading.Thread(target=self._run_loop, daemon=True)
            self.thread.start()
        print(f"[Vision] Live camera started on index {self.camera_idx}")

    def stop(self):
        self.running = False
        self._stop_event.set()
        t = self.thread
        if t and t.is_alive():
            t.join(timeout=3.5)
        with self.lock:
            self._reset_stopped_state_locked()
            self.thread = None
        print("[Vision] Live camera stopped & hardware released.")

    def get_state(self) -> Dict[str, Any]:
        with self.lock:
            st = dict(self.latest_state)
            st["camera_active"] = bool(self.running and not self._stop_event.is_set())
            return st

    def get_jpeg(self) -> Optional[bytes]:
        if not self.running or self._stop_event.is_set():
            return None
        with self.lock:
            return self.latest_frame_jpeg

    def get_raw_jpeg(self) -> Optional[bytes]:
        if not self.running or self._stop_event.is_set():
            return None
        with self.lock:
            return self.latest_raw_jpeg

    def _run_loop(self):
        cap = cv2.VideoCapture(self.camera_idx)
        try:
            if not cap.isOpened():
                print(f"[Vision] Error: Could not open camera {self.camera_idx}")
                self.running = False
                self._stop_event.set()
                return

            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)

            frame_counter = 0
            yolo_cached_detections = {"phone": False, "book": False, "person": False}

            while self.running and not self._stop_event.is_set():
                start_t = time.time()
                ret, frame = cap.read()
                if not ret:
                    time.sleep(0.1)
                    continue
                if not self.running or self._stop_event.is_set():
                    break

                frame_counter += 1
                # Mirror horizontally for natural webcam feel
                frame = cv2.flip(frame, 1)
                raw_ret, raw_jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
                h, w = frame.shape[:2]

                # 1. Face & Eye tracking (using 320x240 for max efficiency)
                small_gray = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (320, 240))
                faces = self.face_cascade.detectMultiScale(small_gray, scaleFactor=1.2, minNeighbors=4, minSize=(30, 30))

                face_detected = len(faces) > 0
                eyes_found = False
                now = time.time()

                if face_detected:
                    self.last_seen_time = now
                    # Pick largest face
                    fx, fy, fw, fh = max(faces, key=lambda f: f[2] * f[3])
                    # Scale coordinates back to original frame
                    scale_x, scale_y = w / 320.0, h / 240.0
                    real_fx, real_fy, real_fw, real_fh = int(fx * scale_x), int(fy * scale_y), int(fw * scale_x), int(fh * scale_y)

                    # Draw bounding box
                    cv2.rectangle(frame, (real_fx, real_fy), (real_fx + real_fw, real_fy + real_fh), (0, 255, 128), 2)

                    # Eyes inside upper 60% of face
                    face_gray_roi = small_gray[fy:fy + int(fh * 0.65), fx:fx + fw]
                    eyes = self.eye_cascade.detectMultiScale(face_gray_roi, scaleFactor=1.15, minNeighbors=3, minSize=(12, 12))
                    eyes_found = len(eyes) > 0

                    if not eyes_found:
                        if self.eyes_closed_since is None:
                            self.eyes_closed_since = now
                    else:
                        self.eyes_closed_since = None

                # 2. YOLO object detection periodically (every 18 frames = ~6 sec)
                if self.yolo_net is not None and frame_counter % 18 == 0 and self.running and not self._stop_event.is_set():
                    yolo_cached_detections = self._run_yolo(frame)

                if not self.running or self._stop_event.is_set():
                    break

                # Compute Fatigue Level (generous thresholds to prevent false alarms)
                fatigue = "normal"
                if face_detected and self.eyes_closed_since:
                    closed_sec = now - self.eyes_closed_since
                    if closed_sec > 40.0:
                        fatigue = "sleeping"
                    elif closed_sec > 15.0:
                        fatigue = "drowsy"

                # Compute Distraction
                phone_present = yolo_cached_detections.get("phone", False)
                if phone_present:
                    if self.phone_seen_since is None:
                        self.phone_seen_since = now
                    distraction_sec = int(now - self.phone_seen_since)
                else:
                    self.phone_seen_since = None
                    distraction_sec = 0

                # State summary
                state = {
                    "camera_active": True,
                    "present": face_detected or yolo_cached_detections.get("person", False),
                    "looking_at_screen": face_detected,
                    "eyes_open": eyes_found or (fatigue == "normal"),
                    "phone_detected": phone_present,
                    "reading_book": yolo_cached_detections.get("book", False),
                    "fatigue_level": fatigue,
                    "last_seen_sec_ago": round(now - self.last_seen_time, 1),
                    "distraction_sec": distraction_sec,
                    "fps": round(1.0 / max(now - start_t, 0.001), 1),
                }

                # Overlay HUD status on video preview
                self._draw_hud(frame, state)

                # Encode JPEG for Web/Mobile UI
                ret_enc, jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 65])

                with self.lock:
                    if not self.running or self._stop_event.is_set():
                        break
                    self.latest_state = state
                    if ret_enc:
                        self.latest_frame_jpeg = jpeg.tobytes()
                    if raw_ret:
                        self.latest_raw_jpeg = raw_jpeg.tobytes()

                # Throttle to target FPS
                elapsed = time.time() - start_t
                sleep_time = self.frame_delay - elapsed
                if sleep_time > 0:
                    self._stop_event.wait(timeout=sleep_time)
        finally:
            cap.release()
            self.running = False
            self._stop_event.set()
            with self.lock:
                self._reset_stopped_state_locked()

    def analyze_image_local(self, image_bytes: bytes) -> Dict[str, Any]:
        """Local OpenCV + YOLOv8n offline image analyzer fallback."""
        try:
            arr = np.frombuffer(image_bytes, dtype=np.uint8)
            img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            if img is None:
                return {"success": False, "error": "Could not decode image."}
            h, w = img.shape[:2]
            dets = self._run_yolo(img)
            found = [k for k, v in dets.items() if v]
            return {
                "success": True,
                "width": w,
                "height": h,
                "objects": found,
                "summary": f"Image ({w}x{h}) analyzed locally." + (f" Detected: {', '.join(found)}." if found else "")
            }
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _run_yolo(self, frame: np.ndarray) -> Dict[str, bool]:
        """Runs fast YOLOv8n inference on 640x640 input."""
        res = {"phone": False, "book": False, "person": False}
        if self.yolo_net is None:
            return res

        try:
            blob = cv2.dnn.blobFromImage(
                cv2.resize(frame, (640, 640)),
                1.0 / 255.0,
                (640, 640),
                swapRB=True,
                crop=False
            )
            self.yolo_net.setInput(blob)
            preds = self.yolo_net.forward()

            # YOLOv8 output shape is [1, 84, 8400] -> transpose to [8400, 84]
            output = preds[0].transpose()
            for row in output:
                scores = row[4:]
                class_id = int(np.argmax(scores))
                confidence = float(scores[class_id])
                if confidence > 0.40:
                    if class_id == CLS_CELL_PHONE:
                        res["phone"] = True
                    elif class_id == CLS_BOOK:
                        res["book"] = True
                    elif class_id == CLS_PERSON:
                        res["person"] = True
        except Exception as e:
            pass
        return res

    def _draw_hud(self, frame: np.ndarray, state: Dict[str, Any]):
        """Renders subtle HUD status on the preview frame."""
        h, w = frame.shape[:2]
        # Top banner
        cv2.rectangle(frame, (0, 0), (w, 36), (15, 15, 20), -1)
        status_txt = f"ULTRON VISION | Pres: {'YES' if state['present'] else 'NO'} | Fatigue: {state['fatigue_level'].upper()}"
        if state["phone_detected"]:
            status_txt += " | [PHONE ALERT!]"

        color = (0, 255, 0)
        if state["phone_detected"] or state["fatigue_level"] == "sleeping":
            color = (0, 0, 255)
        elif state["fatigue_level"] == "drowsy":
            color = (0, 165, 255)

        cv2.putText(frame, status_txt, (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2)
