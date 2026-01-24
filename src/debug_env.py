#!/usr/bin/env python3
from pathlib import Path
import os

# Simulate what happens in the service (from src/ directory)
script_file = "bot/services/smart_money/service_a_direction.py"  # Relative to src/
script_path = Path(script_file)
project_root = (
    script_path.parent.parent.parent.parent.parent
)  # Go up 5 levels from script
env_path = project_root / ".env"

print(f"Script file: {script_file}")
print(f"Script path: {script_path}")
print(f"Project root: {project_root}")
print(f".env path: {env_path}")
print(f"Exists: {env_path.exists()}")
print(f"Absolute path: {env_path.absolute()}")

# Test loading
from dotenv import load_dotenv  # noqa: E402

loaded = load_dotenv(dotenv_path=env_path)
print(f"load_dotenv result: {loaded}")

api_key = os.getenv("COINDCX_API_KEY")
api_secret = os.getenv("COINDCX_API_SECRET")
print(f"API Key found: {api_key is not None}")
print(f"API Secret found: {api_secret is not None}")
