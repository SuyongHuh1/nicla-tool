"""Start the offline Rollie Paw v4 preview with the system browser."""

from pathlib import Path
import sys


if __name__ == "__main__":
    tools = Path(__file__).resolve().parent / "tools" / "v3_stool_diagnostics"
    sys.path.insert(0, str(tools))
    from calibration_server import main

    main(open_browser=True, default_port=0)
