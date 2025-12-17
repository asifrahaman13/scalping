#!/usr/bin/env python3
"""
Wrapper script to run TP/SL Manager as a standalone service.
This makes it easier to run from the project root.
"""

import sys
from pathlib import Path

# Add src to path
project_root = Path(__file__).parent
sys.path.insert(0, str(project_root / "src"))

# Import and run
from bot.tp_sl.tp_sl_manager import main  # noqa: E402

if __name__ == "__main__":
    main()
