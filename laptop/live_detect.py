"""Nicla Vision 실시간 배변 탐지 보기 (USB 유선, Wi-Fi·OpenMV IDE 불필요).

보드: 저장소와 같은 검출 파이프라인(FOMO 모델 → ROI 색 보정 → 5프레임 중 3번 합의)과
      접근 제어기(신호 0~5)를 보드 메모리에서 실행하고, 프레임마다 영상 + 검출 결과를 USB로 보낸다.
      보드 드라이브에 camlib.py, tinyml_roi.py, detection_config.py, labels.txt,
      approach_control.py, fomo_stool_v1.tflite가 있어야 한다. 보드 파일은 바꾸지 않는다.
      OpenMV 5.x 펌웨어에서는 tinyml_roi.py가 v5 블롭 형식을 지원하는 판이어야 한다
      (이 저장소의 nicla/tinyml_roi.py). 실행할 때마다 보드를 소프트 리셋한다.
맥:   박스를 그리고, 박스 좌표와 바닥까지의 거리를 계산해 터미널에 실시간으로 출력한다.

배변 인정: FOMO 신뢰도 >= --min-conf(0.60) 이고, 그 주변에서 갈색 영역(색 보정)이 잡혀야 한다.
      (어두운 회색 바닥·화면 모서리를 FOMO가 배변으로 보는 오탐을 막는다. 끄려면 --allow-fomo-only)
      보드에서 시간 필터 전에 거르므로 3/5 합의와 접근 신호에도 오탐이 섞이지 않는다.
타겟: 남은 것 중 신뢰도가 가장 높은 박스 하나만 추적한다.
      박스: 색 보정 성공 = 색 영역(초록), 실패 = FOMO 칸(주황).
ToF:  영상 아래에 최근 15초 ToF(mm) 그래프를 그린다. ToF는 화면 가운데 원(약 27° 화각) 안만 잰다.
      점 색: 초록 = 타겟이 원 안(ToF 값 ≈ 타겟까지 거리), 주황 = 타겟이 원 밖(다른 곳 거리), 회색 = 타겟 없음.
거리 기준점은 화면 맨 아래 가운데(= 카메라 시야 시작점 = 롤러 앞)다.
  앞 = 그 점에서 배변 중심까지 바닥 위 앞쪽 거리(mm), 옆 = 좌우 거리(mm, +가 오른쪽)
카메라 각도: --cam-height-mm가 있으면 ToF가 바닥을 잴 때 각도 = asin(높이 / ToF)로 역산해
      화면 둘째 줄과 터미널에 실시간으로 보여 준다 (수평 0°, 바로 아래 90°).
거리 계산 방법 (둘 중 하나):
  --floor-calib FILE : laptop/calibrate.py floor 결과 JSON (정확)
  --cam-height-mm H --cam-tilt-deg T : 카메라 높이·내려다보는 각도로 근사 (80° 화각 사양 사용)
둘 다 없으면 픽셀 좌표와 ToF만 나온다.

  python laptop/live_detect.py --cam-height-mm 120 --cam-tilt-deg 45

--attach: 보드의 main.py(edge_main, 로봇 주행 중)가 보내는 화면을 엿보기만 한다.
      보드에 아무것도 보내지 않으므로 UNO로 가는 신호가 끊기지 않고, 창을 닫아도 로봇은 계속 돈다.
      이때 배변 인정 기준은 보드의 detection_config(FOMO_CONFIDENCE, REQUIRE_COLOR_CONFIRM)다.
  python laptop/live_detect.py --attach
  키: Q/Esc 종료, C 사진 저장   옵션: --csv log.csv  --headless --frames N  --graph-span 15
"""

import argparse
import collections
import csv
import json
import math
import os
import struct
import sys
import time

import cv2
import numpy as np
import serial
from serial.tools import list_ports


def find_port():
    ports = [p.device for p in list_ports.comports() if p.vid == 0x2341]
    if not ports:
        sys.exit("Nicla 포트를 못 찾았습니다. USB 데이터 케이블로 연결됐는지, OpenMV IDE가 꺼져 있는지 확인하세요.")
    return ports[0]


def read_exact(port, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = port.read(n - len(buf))
        if not chunk:
            raise TimeoutError("프레임 수신 시간 초과")
        buf.extend(chunk)
    return bytes(buf)


MAGIC = b"NVD1"

BOARD_PROGRAM = b"""import sys, gc
for _m in ("camlib", "tinyml_roi", "approach_control", "detection_config"):
    if _m in sys.modules:
        del sys.modules[_m]          # reload board files, not modules cached in the REPL
gc.collect()
import camlib, tinyml_roi, approach_control, struct, time, pyb, json
import detection_config as cfg
cam = camlib.Camera(framesize="QVGA", pixformat="RGB565", warmup_ms=1500)
det = tinyml_roi.create_detector(cfg)
# this tool filters (and shows) rejected hits itself
det.require_color_confirm = False
tfilt = tinyml_roi.TemporalConsensus(getattr(cfg, "TEMPORAL_WINDOW", 5),
                                     getattr(cfg, "TEMPORAL_MIN_HITS", 3),
                                     getattr(cfg, "TEMPORAL_MAX_DISTANCE_PX", 32))
tof = camlib.open_tof()
usb = pyb.USB_VCP()
steer = None
info = det.describe()
def wa(d):
    m = memoryview(d)
    while len(m):
        n = usb.write(m)
        if not n:
            time.sleep_ms(5)
            continue
        m = m[n:]
def jpg(img):
    for q in (40, 25):
        try:
            return camlib.jpeg_bytes(img, q)
        except Exception:
            gc.collect()
    return b""
seq = 0
tof_mm = None
fps = 0.0
t_prev = time.ticks_ms()
while True:
    img = cam.snapshot()
    t = time.ticks_ms()
    if det.name == "tinyml_roi":
        raw = det.detect(img, refine=True)
        pipe = "fomo_roi"
    else:
        raw = det.detect(img)
        pipe = "color_demo"
    keep, drop = [], []
    for d in raw:
        if d.get("conf", 1.0) >= MIN_CONF and (d.get("refined", True) or not NEED_COLOR):
            keep.append(d)
        elif len(drop) < 4:
            drop.append([d.get("cx"), d.get("cy"), round(d.get("conf", 0), 2), d.get("refined")])
    dets = tfilt.update(keep)
    if steer is None:
        steer = approach_control.ApproachController(img.width(), img.height(),
                                                    **getattr(cfg, "APPROACH_CONTROL", {}))
    sig = steer.update(dets, t) if pipe == "fomo_roi" else 0
    tof_mm = camlib.tof_read(tof)
    dt = time.ticks_diff(t, t_prev)
    t_prev = t
    if dt > 0:
        fps = 0.8 * fps + 0.2 * (1000.0 / dt)
    hdr = {"seq": seq, "ms": t, "w": img.width(), "h": img.height(), "det": dets,
           "raw_n": len(raw), "drop_n": len(raw) - len(keep), "drop": drop, "tof_mm": tof_mm, "sig": sig, "steer": steer.status(),
           "detector": det.name, "pipe": pipe, "fps": round(fps, 1)}
    if seq < 3:
        hdr["info"] = info
    h = json.dumps(hdr).encode()
    j = jpg(img)
    wa(b"NVD1")
    wa(struct.pack("<III", seq, len(h), len(j)))
    wa(h)
    wa(j)
    seq += 1
"""

SIG_NAMES = {0: "stop", 1: "left", 2: "right", 3: "forward", 4: "backward", 5: "arrived"}


# ------------------------------------------------------------------ distance
class FloorModel:
    """Image pixel -> floor position (mm) relative to the bottom-centre of the image."""

    def __init__(self, w, h, H=None, height_mm=None, tilt_deg=None, dfov_deg=80.0):
        self.w, self.h = w, h
        self.H = np.array(H, dtype=float) if H is not None else None
        self.height = height_mm
        self.tilt = math.radians(tilt_deg) if tilt_deg is not None else None
        self.f = math.hypot(w, h) / 2.0 / math.tan(math.radians(dfov_deg) / 2.0)
        self.ok = self.H is not None or (self.height is not None and self.tilt is not None)
        if not self.ok:
            return
        self.p0 = self._floor(w / 2.0, h - 1.0)
        ahead = self._floor(w / 2.0, h / 2.0)
        side = self._floor(w / 2.0 + 10.0, h - 1.0)
        if self.p0 is None or ahead is None or side is None:
            self.ok = False
            return
        self.f_hat = (ahead - self.p0) / np.linalg.norm(ahead - self.p0)
        r = side - self.p0
        r = r - np.dot(r, self.f_hat) * self.f_hat
        self.r_hat = r / np.linalg.norm(r)
        self.method = "calib" if self.H is not None else "approx"

    def _floor(self, u, v):
        if self.H is not None:
            p = self.H @ np.array([u, v, 1.0])
            if abs(p[2]) < 1e-9:
                return None
            return np.array([p[0] / p[2], p[1] / p[2]])
        xn, yn = (u - self.w / 2.0) / self.f, (v - self.h / 2.0) / self.f
        s, c = math.sin(self.tilt), math.cos(self.tilt)
        denom = s + yn * c
        if denom <= 1e-6:
            return None              # above the horizon: never reaches the floor
        t = self.height / denom
        return np.array([t * xn, t * (c - yn * s)])

    def locate(self, u, v):
        """(forward_mm, side_mm) from the bottom-centre of the image, or None."""
        if not self.ok:
            return None
        p = self._floor(u, v)
        if p is None:
            return None
        d = p - self.p0
        return float(np.dot(d, self.f_hat)), float(np.dot(d, self.r_hat))


# ------------------------------------------------------------------ board I/O
def board_program(min_conf=0.60, need_color=True):
    """보드에 보낼 코드. MIN_CONF 미만, 그리고 NEED_COLOR면 색 보정 실패(FOMO 칸만) 검출을 버린다."""
    return b"MIN_CONF = %r\nNEED_COLOR = %r\n" % (float(min_conf), bool(need_color)) + BOARD_PROGRAM


def start_board(port, program=None):
    port.write(b"\x03\x03")
    time.sleep(0.3)
    port.write(b"\x02")
    time.sleep(0.2)
    # 소프트 리셋: 지난 실행이 잡아 둔 모델·카메라 메모리를 비운다
    # (안 하면 두 번째 실행부터 "Failed to allocate tensors"로 FOMO가 못 뜬다)
    port.write(b"\x04")
    time.sleep(2.0)
    port.write(b"\x03\r\x01")            # raw REPL
    time.sleep(0.4)
    port.reset_input_buffer()
    # 한 번에 쏟으면 보드가 글자를 흘린다 → pyboard.py처럼 256바이트씩 나눠 보낸다
    program = program or board_program()
    for i in range(0, len(program), 256):
        port.write(program[i:i + 256])
        port.flush()
        time.sleep(0.01)
    port.write(b"\x04")


def stop_board(port):
    try:
        port.write(b"\x03\x03")
        time.sleep(0.2)
        port.write(b"\x02")
        port.flush()
    except Exception:
        pass


def next_message(port, timeout_s=15):
    win, text = bytearray(), bytearray()
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        b = port.read(1)
        if not b:
            continue
        win += b
        text += b
        if len(win) > 4:
            del win[0]
        if b"Traceback" in text or b"Error:" in text:
            time.sleep(0.5)
            text += port.read(4096)
            raise RuntimeError("보드 오류:\n" + text.decode(errors="replace").strip())
        if win == MAGIC:
            seq, hlen, jlen = struct.unpack("<III", read_exact(port, 12))
            if hlen > 16384 or jlen > 300000:     # 중간부터 읽었거나 잘린 패킷: 다음 NVD1을 찾는다
                text = bytearray()
                continue
            try:
                hdr = json.loads(read_exact(port, hlen))
            except ValueError:
                text = bytearray()
                continue
            img = None
            if jlen:
                img = cv2.imdecode(np.frombuffer(read_exact(port, jlen), np.uint8), cv2.IMREAD_COLOR)
            return hdr, img
    raise TimeoutError("보드에서 응답이 없습니다 (카메라 초기화·모델 로딩 실패일 수 있음).")


# ------------------------------------------------------------------ output
def describe(d, floor):
    """박스 하나를 좌표·거리로 정리한다.

    색 보정에 성공하면(refined) 그 색 영역 박스를, 실패하면 FOMO가 찍은 칸 박스를 쓴다.
    보드의 bbox는 보정 실패 시 112x112 탐색 창(ROI)이라 물체 크기가 아니다.
    """
    if d.get("refined") and d.get("bbox"):
        x, y, w, h = d["bbox"]
        cx, cy, src = x + w // 2, y + h // 2, "색영역"
    else:
        x, y, w, h = d.get("fomo_bbox") or d.get("bbox") or [0, 0, 0, 0]
        cx, cy, src = d.get("cx", x + w // 2), d.get("cy", y + h // 2), "FOMO"
    loc = floor.locate(cx, cy)
    near = floor.locate(cx, y + h)                      # 박스 아래 가장자리 = 가장 가까운 쪽
    return {"cls": d.get("cls"), "conf": d.get("conf"), "src": src,
            "x": x, "y": y, "w": w, "h": h, "cx": cx, "cy": cy,
            "fwd_mm": None if loc is None else loc[0],
            "side_mm": None if loc is None else loc[1],
            "dist_mm": None if loc is None else math.hypot(*loc),
            "near_mm": None if near is None else near[0]}


def fmt_mm(v, signed=False):
    if v is None:
        return "-"
    return ("%+.0f" if signed else "%.0f") % v


TOF_FOV_DEG = 27.0      # VL53L1X 전체 화각 (ST 사양)
STATE_NONE, STATE_OUT, STATE_IN = 0, 1, 2
STATE_TEXT = {STATE_IN: "target in ToF zone", STATE_OUT: "target outside ToF zone",
              STATE_NONE: "no target"}
STATE_COLOR = {STATE_IN: (80, 220, 80), STATE_OUT: (0, 165, 255), STATE_NONE: (140, 140, 140)}


def tof_zone(w, h, dfov_deg):
    """ToF가 재는 영역을 영상 위 원으로 근사한다.

    센서가 카메라 바로 옆에서 같은 방향을 본다고 보고, 27° 원뿔을 카메라 화각(대각 dfov)으로 옮긴다.
    """
    f = math.hypot(w, h) / 2.0 / math.tan(math.radians(dfov_deg) / 2.0)
    return (w // 2, h // 2), int(round(f * math.tan(math.radians(TOF_FOV_DEG) / 2.0)))


def pick_target(items, min_conf):
    """신뢰도가 가장 높은 박스 하나 (min_conf 미만은 버림)."""
    ok = [it for it in items if (it["conf"] or 0) >= min_conf]
    return max(ok, key=lambda it: it["conf"] or 0) if ok else None


def target_state(target, zone):
    if target is None:
        return STATE_NONE
    (zx, zy), r = zone
    inside = (target["cx"] - zx) ** 2 + (target["cy"] - zy) ** 2 <= r * r
    return STATE_IN if inside else STATE_OUT


class TiltFromToF:
    """ToF로 카메라 기울기를 역산한다: 각도 = asin(카메라 높이 / ToF).

    ToF는 화면 가운데 방향으로 바닥까지 비스듬한 거리를 잰다. 그 선이 바닥과 이루는 각이
    곧 카메라가 수평에서 아래로 숙인 각이다. ToF 원 안에 물체가 있으면(타겟이 원 안,
    또는 ToF < 높이) 바닥이 아니므로 버린다. 최근 값의 중앙값을 쓴다.
    """

    def __init__(self, height_mm, n=25):
        self.height = height_mm
        self.buf = collections.deque(maxlen=n)
        self.why = None              # 이번 프레임 값을 못 쓴 이유 (None = 새 값 반영)

    WHY_KO = {"object in ToF zone": "ToF 원 안에 물체", "ToF not on floor": "ToF가 바닥이 아님",
              "no ToF": "ToF 값 없음"}

    def add(self, tof_mm, state):
        if tof_mm is None:
            self.why = "no ToF"
        elif state == STATE_IN:
            self.why = "object in ToF zone"
        elif not (self.height * 1.02 < tof_mm < 4000):
            self.why = "ToF not on floor"
        else:
            self.why = None
            self.buf.append(math.degrees(math.asin(self.height / float(tof_mm))))

    def value(self):
        if len(self.buf) < 5:
            return None
        v = sorted(self.buf)
        return v[len(v) // 2]


class ToFGraph:
    """최근 span_s초 동안의 ToF(mm)를 그리는 스트립 차트 (OpenCV로 직접 그림)."""
    TOPS = (100, 200, 300, 500, 750, 1000, 1500, 2000, 3000, 4000, 5000)

    def __init__(self, width, height=220, span_s=15.0):
        self.w, self.h, self.span = int(width), int(height), float(span_s)
        self.buf = collections.deque()

    def add(self, t, mm, state):
        self.buf.append((t, mm, state))
        while self.buf and t - self.buf[0][0] > self.span:
            self.buf.popleft()

    def render(self):
        g = np.full((self.h, self.w, 3), 28, np.uint8)
        L, R, T, B = 56, 12, 32, 24
        pw, ph = self.w - L - R, self.h - T - B
        font = cv2.FONT_HERSHEY_SIMPLEX
        now = self.buf[-1][0] if self.buf else 0.0
        vals = [mm for _, mm, _ in self.buf if mm is not None]
        peak = max(vals) * 1.1 if vals else 400
        top = next((v for v in self.TOPS if v >= peak), self.TOPS[-1])
        for k in range(5):                                   # 가로 눈금 (mm)
            py = T + ph - ph * k // 4
            cv2.line(g, (L, py), (L + pw, py), (62, 62, 62), 1)
            cv2.putText(g, "%d" % (top * k // 4), (6, py + 4), font, 0.4, (190, 190, 190), 1)
        for s in range(0, int(self.span) + 1, 5):            # 세로 눈금 (초)
            px = L + pw - int(pw * s / self.span)
            cv2.line(g, (px, T), (px, T + ph), (62, 62, 62), 1)
            cv2.putText(g, "now" if s == 0 else "-%ds" % s, (px - 14, self.h - 7), font, 0.4,
                        (190, 190, 190), 1)
        cv2.putText(g, "mm", (6, T - 10), font, 0.4, (190, 190, 190), 1)

        def xy(t, mm):
            return (L + pw - int(pw * (now - t) / self.span), T + ph - int(ph * min(mm, top) / top))

        prev = None
        for t, mm, _ in self.buf:                            # 선
            if mm is None:
                prev = None
                continue
            p = xy(t, mm)
            if prev is not None:
                cv2.line(g, prev, p, (200, 200, 200), 1, cv2.LINE_AA)
            prev = p
        for t, mm, st in self.buf:                           # 점 (타겟 상태별 색)
            if mm is not None:
                cv2.circle(g, xy(t, mm), 3, STATE_COLOR[st], -1, cv2.LINE_AA)
        _, mm, st = self.buf[-1] if self.buf else (0, None, STATE_NONE)
        cv2.putText(g, "ToF  %s" % ("-" if mm is None else "%d mm" % mm), (L, 22), font, 0.65,
                    STATE_COLOR[st], 2)
        cv2.putText(g, STATE_TEXT[st], (L + 190, 22), font, 0.5, STATE_COLOR[st], 1)
        return g


def draw(img, hdr, target, state, zone, floor, others=0, tilt_line=None):
    dropped = hdr.get("drop_n", 0)
    view = img.copy()
    st = hdr.get("steer") or {}
    if st.get("target"):
        tx, ty = st["target"]
        cv2.drawMarker(view, (int(tx), int(ty)), (255, 255, 0), cv2.MARKER_CROSS, 14, 1)
    (zx, zy), r = zone
    cv2.circle(view, (zx, zy), r, STATE_COLOR[STATE_IN] if state == STATE_IN else (255, 0, 255),
               1, cv2.LINE_AA)                                # ToF가 재는 영역
    if target is not None:
        it = target
        color = (0, 255, 0) if it["src"] == "색영역" else (0, 200, 255)   # 초록=색 보정, 주황=FOMO 칸
        p1, p2 = (int(it["x"]), int(it["y"])), (int(it["x"] + it["w"]), int(it["y"] + it["h"]))
        cv2.rectangle(view, p1, p2, color, 2)
        cv2.circle(view, (int(it["cx"]), int(it["cy"])), 3, (0, 0, 255), -1)
        label = "%s %.2f" % (it["cls"], it["conf"] or 0)
        if state == STATE_IN and hdr.get("tof_mm") is not None:
            label += "  ToF %dmm" % hdr["tof_mm"]
        if it["dist_mm"] is not None:
            label += "  floor %smm" % fmt_mm(it["dist_mm"])
        cv2.putText(view, label, (p1[0], max(42, p1[1] - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.4,
                    color, 1)
    hud = "%s  %.1ffps  sig=%s  %s" % (
        hdr.get("pipe"), hdr.get("fps", 0), SIG_NAMES.get(hdr.get("sig"), "?"),
        "dist:" + floor.method if floor.ok else "dist:none")
    cv2.putText(view, hud, (4, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 255, 255), 1)
    lines = ["why: %s" % st["reason"]] if st.get("reason") else []
    if tilt_line:
        lines.append(tilt_line)
    for i, line in enumerate(lines):
        cv2.putText(view, line, (4, 28 + 14 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 255, 255), 1)
    notes = []
    if others:
        notes.append("other boxes ignored: %d" % others)
    if dropped:
        notes.append("rejected (low conf / no color): %d" % dropped)
    if notes:
        cv2.putText(view, "   ".join(notes), (4, 232), cv2.FONT_HERSHEY_SIMPLEX, 0.35,
                    (160, 160, 160), 1)
    return view


def main():
    ap = argparse.ArgumentParser(description="Nicla 실시간 배변 탐지 + ToF 그래프 (USB)")
    ap.add_argument("--port")
    ap.add_argument("--floor-calib", help="laptop/calibrate.py floor 결과 JSON (H_img_to_floor_mm)")
    ap.add_argument("--cam-height-mm", type=float, help="렌즈에서 바닥까지 높이")
    ap.add_argument("--cam-tilt-deg", type=float, help="수평에서 아래로 기운 각도 (수직 아래 = 90)")
    ap.add_argument("--dfov-deg", type=float, default=80.0, help="대각 화각 (Nicla 사양 80)")
    ap.add_argument("--min-conf", type=float, default=0.60,
                    help="이보다 낮은 신뢰도는 버림 (detection_config.FOMO_CONFIDENCE와 같게)")
    ap.add_argument("--allow-fomo-only", action="store_true",
                    help="색 보정에 실패한 FOMO 검출도 인정 (기본: FOMO+갈색 영역이 둘 다 맞아야 배변)")
    ap.add_argument("--graph-span", type=float, default=15.0, help="ToF 그래프 시간 폭(초)")
    ap.add_argument("--csv", help="프레임별 ToF·타겟을 CSV로 저장")
    ap.add_argument("--headless", action="store_true", help="창 없이 터미널 출력만")
    ap.add_argument("--frames", type=int, help="N프레임 후 종료")
    ap.add_argument("--scale", type=float, default=2.0)
    ap.add_argument("--out", default="nicla_captures")
    ap.add_argument("--attach", action="store_true",
                    help="보드의 main.py(주행 중)가 보내는 화면만 본다. 보드를 멈추거나 다시 실행하지 않는다")
    args = ap.parse_args()

    H = None
    if args.floor_calib:
        with open(args.floor_calib) as f:
            H = json.load(f)["H_img_to_floor_mm"]

    name = args.port or find_port()
    print("포트:", name)
    port = serial.Serial(name, 115200, timeout=1)
    if args.attach:
        print("보드 main.py 화면에 붙는 중 (로봇은 그대로 주행, 창을 닫아도 계속 돈다)")
    else:
        start_board(port, board_program(args.min_conf, not args.allow_fomo_only))
    floor = zone = graph = None
    writer = fcsv = None
    if args.csv:
        fcsv = open(args.csv, "w", newline="")
        writer = csv.writer(fcsv)
        writer.writerow(["time", "seq", "board_ms", "tof_mm", "target", "in_tof_zone", "cls", "conf",
                         "box_src", "x", "y", "w", "h", "cx", "cy",
                         "fwd_mm", "side_mm", "dist_mm", "near_mm", "sig", "tilt_tof_deg"])
    tilt_est = TiltFromToF(args.cam_height_mm) if args.cam_height_mm else None
    n, last_none_print = 0, 0.0
    try:
        while True:
            try:
                hdr, img = next_message(port)
            except TimeoutError:
                if not args.attach:
                    raise
                print("보드에서 화면이 안 옵니다. 파란 LED가 깜박이는지, 보드 main.py가 "
                      "모니터 출력 판(edge_main)인지 확인하세요. 계속 기다립니다...", flush=True)
                continue
            n += 1
            if floor is None:
                floor = FloorModel(hdr["w"], hdr["h"], H, args.cam_height_mm, args.cam_tilt_deg,
                                   args.dfov_deg)
                zone = tof_zone(hdr["w"], hdr["h"], args.dfov_deg)
                print("검출기: %s (%s)" % (hdr.get("detector"), hdr.get("pipe")))
                if hdr.get("info"):
                    print("보드 정보:", hdr["info"])
                if args.attach:
                    print("배변 인정 기준: 보드 detection_config (FOMO 신뢰도 + 갈색 영역 확인) "
                          "+ 5프레임 중 3번")
                else:
                    print("배변 인정 기준: 신뢰도 >= %.2f%s" % (
                        args.min_conf, "" if args.allow_fomo_only else " + 갈색 영역 확인(색 보정 성공)"))
                print("ToF 영역: 화면 중심 %s, 반지름 약 %dpx (VL53L1X %d° 화각 근사)" % (
                    zone[0], zone[1], TOF_FOV_DEG))
                print("바닥 거리:", {"calib": "캘리브레이션 파일", "approx": "높이·각도 근사"}.get(
                    getattr(floor, "method", None), "없음 (--cam-height-mm/--cam-tilt-deg 또는 --floor-calib)"))
            items = [describe(d, floor) for d in hdr.get("det", [])]
            target = pick_target(items, args.min_conf)
            state = target_state(target, zone)
            tilt = None
            if not args.cam_height_mm:
                tilt_line, tilt_txt = "cam tilt(ToF): need --cam-height-mm", ""
            else:
                tilt_est.add(hdr.get("tof_mm"), state)
                tilt, why = tilt_est.value(), tilt_est.why
                why_ko = TiltFromToF.WHY_KO.get(why, "")
                if tilt is None:
                    tilt_line = "cam tilt(ToF): " + ("waiting (%s)" % why if why else "measuring floor...")
                    tilt_txt = "  카메라각(ToF) " + ("대기: %s" % why_ko if why else "측정 중")
                else:
                    tilt_line = "cam tilt(ToF) %.1f deg" % tilt + (
                        "  (set %.0f)" % args.cam_tilt_deg if args.cam_tilt_deg is not None else "") + (
                        "  held: %s" % why if why else "")
                    tilt_txt = "  카메라각(ToF) %.1f°%s" % (tilt, " (유지: %s)" % why_ko if why else "")
            others = len(items) - (1 if target else 0)
            tof = hdr.get("tof_mm")
            sig = SIG_NAMES.get(hdr.get("sig"), "?")
            reason = (hdr.get("steer") or {}).get("reason")
            if reason:
                sig += " (%s)" % reason
            now = time.time()

            if target is not None:
                it = target
                tof_txt = "-" if tof is None else (
                    "%dmm (타겟 위)" % tof if state == STATE_IN else "%dmm (타겟 아님, ToF 영역 밖)" % tof)
                floor_txt = "" if it["dist_mm"] is None else "  바닥 앞 %smm 옆 %smm" % (
                    fmt_mm(it["fwd_mm"]), fmt_mm(it["side_mm"], True))
                print("[%5d] 타겟 conf=%.2f  bbox(%s) x=%d y=%d w=%d h=%d  중심=(%d,%d)px  "
                      "ToF=%s%s  신호=%s%s" % (
                          hdr["seq"], it["conf"] or 0, it["src"], it["x"], it["y"], it["w"], it["h"],
                          it["cx"], it["cy"], tof_txt, floor_txt, sig, tilt_txt), flush=True)
            elif now - last_none_print >= 1.0:                # 타겟 없을 땐 1초에 한 줄
                print("[%5d] 타겟 없음  ToF=%smm%s  신호=%s  (걸러낸 후보 %d개, %.1ffps)" % (
                    hdr["seq"], fmt_mm(tof), tilt_txt, sig, hdr.get("drop_n", 0), hdr.get("fps", 0)),
                    flush=True)
                last_none_print = now
            if writer:
                it = target or {}
                writer.writerow([now, hdr["seq"], hdr.get("ms"), tof, int(target is not None),
                                 int(state == STATE_IN), it.get("cls"), it.get("conf"), it.get("src"),
                                 it.get("x"), it.get("y"), it.get("w"), it.get("h"),
                                 it.get("cx"), it.get("cy"), it.get("fwd_mm"), it.get("side_mm"),
                                 it.get("dist_mm"), it.get("near_mm"), hdr.get("sig"),
                                 None if tilt is None else round(tilt, 2)])

            if not args.headless and img is not None:
                view = draw(img, hdr, target, state, zone, floor, others, tilt_line)
                view = cv2.resize(view, None, fx=args.scale, fy=args.scale,
                                  interpolation=cv2.INTER_NEAREST)
                if graph is None:
                    graph = ToFGraph(view.shape[1], 220, args.graph_span)
                graph.add(hdr.get("ms", 0) / 1000.0, tof, state)
                cv2.imshow("Nicla detect + ToF", np.vstack([view, graph.render()]))
                key = cv2.waitKey(1) & 0xFF
                if key in (ord("q"), 27):
                    break
                if key == ord("c"):
                    os.makedirs(args.out, exist_ok=True)
                    path = os.path.join(args.out, time.strftime("detect_%Y%m%d_%H%M%S.png"))
                    cv2.imwrite(path, img)
                    print("저장:", path)
            if args.frames and n >= args.frames:
                break
    except KeyboardInterrupt:
        pass
    finally:
        if not args.attach:
            stop_board(port)
        port.close()
        cv2.destroyAllWindows()
        if fcsv:
            fcsv.close()


if __name__ == "__main__":
    main()
