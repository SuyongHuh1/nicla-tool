"""Configuration for the TinyML -> ROI detection pipeline.

Copy the trained FOMO model and labels.txt to the Nicla drive, then set
DETECTOR_MODE to "tinyml_roi".  "auto" keeps the phase-1 colour detector as a
fallback while the model is not installed.
"""

DETECTOR_MODE = "auto"  # "auto" | "tinyml_roi" | "color_demo"

# Edge Impulse/OpenMV FOMO model.  A filesystem model normally uses the first
# path.  A model baked into custom OpenMV firmware can use a /rom/... path.
FOMO_MODEL_PATH = "fomo_stool_v1.tflite"
FOMO_LABELS_PATH = "labels.txt"
FOMO_CONFIDENCE = 0.60  # Versioned v1 reference; retuned models need their own threshold.
FOMO_LOAD_TO_FB = True

# Runtime switches.  The laptop viewer can temporarily change these without
# rewriting this file or rebooting the board:
#   O = ROI refinement, T = temporal consensus, P = FOMO/colour comparison.
ROI_REFINEMENT_ENABLED = True
# Count a stool hit only when FOMO and the LAB colour region agree.  FOMO alone
# fires on dark shadows / skirting boards at conf ~0.9 and would make auto mode
# chase them.  Auto mode also refuses to drive with ROI refinement switched off.
REQUIRE_COLOR_CONFIRM = True
TEMPORAL_FILTER_ENABLED = True
TEMPORAL_WINDOW = 5
TEMPORAL_MIN_HITS = 3
TEMPORAL_MAX_DISTANCE_PX = 32

# Labels produced by the model are normalised before ROI refinement.
CLASS_ALIASES = {
    "poop": "stool",
    "feces": "stool",
    "faeces": "stool",
    "pee": "urine",
}

# The FOMO centroid is expanded to this class-specific ROI before estimating
# the clean-up area.  Tune these after camera height/angle calibration.
ROI_SIZES = {
    "stool": (112, 112),
    "urine": (144, 112),
}
DEFAULT_ROI_SIZE = (112, 112)

# Stool refinement reuses the phase-1 dark-brown LAB threshold.  OpenMV LAB
# ranges are L=0..100 and A/B=-128..127.
STOOL_LAB_THRESHOLDS = [(0, 45, 0, 35, 0, 45)]
STOOL_MIN_PIXELS = 120

# Transparent urine should not be trusted to a fixed colour threshold.  With
# None, the viewer shows the FOMO-centred ROI and marks it unrefined.  Enable a
# threshold only after the LED on/off experiment proves it generalises.
URINE_LAB_THRESHOLDS = None
URINE_MIN_PIXELS = 80

# Extra coverage for a roller path; a slightly oversized box is safer than a
# box that cuts off the object edge.
BBOX_PADDING_PX = 8

# Auto-approach controller (approach_control.py).  Empty = its DEFAULTS.
# Override only what you tune on the real vehicle; pixel values are for QVGA.
# Signals: 0 stop, 1 left, 2 right, 3 forward, 4 backward, 5 arrived.
APPROACH_CONTROL = {
    # "target_y_from_bottom": 40,   # target point = (w/2, h - this)
    # "acquire_frames": 3,          # frames before locking onto an object
    # "coast_ms": 300,              # keep last signal through short drop-outs
    # "lock_timeout_ms": 1500,      # then stop; release lock after this
    # "x_enter_near": 18, "x_enter_far": 40, "x_exit_ratio": 0.5,
    # "y_enter": 16, "y_exit": 8,
    # "confirm_frames": 2, "min_hold_ms": 200,
    # "arrive_frames": 3,           # frames inside tolerance before sending 5
}

# Phase-1 fallback detector, used only in auto/color_demo mode.
DEMO_LAB_THRESHOLDS = STOOL_LAB_THRESHOLDS
DEMO_MIN_PIXELS = STOOL_MIN_PIXELS

