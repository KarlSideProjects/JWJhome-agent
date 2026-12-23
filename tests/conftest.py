import sys

import pytest


@pytest.fixture(autouse=True)
def restore_mocked_modules():
    names = ("psutil", "dotenv", "wmi", "paho", "paho.mqtt", "paho.mqtt.client")
    missing = object()
    original = {name: sys.modules.get(name, missing) for name in names}
    yield
    for name, module in original.items():
        if module is missing:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module
