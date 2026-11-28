# Windows source MQTT settings contract

Windows source installation displays saved broker details and password presence, then preserves the settings unless the operator confirms an overwrite. If activation fails after replacement, recovery attempts to restore the original settings before restarting the prior task. See `bootstrap-source.ps1`, `scripts/windows/activate_source.ps1` and `tests/test_windows_source_bootstrap.py`.

When PowerShell changes how it rewrites `.env`, run `uv run --locked pytest -q tests/test_windows_source_bootstrap.py` before independent review. This exercises the serializer and reads the result with the locked `python-dotenv` runtime.
