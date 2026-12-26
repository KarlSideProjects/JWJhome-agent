import importlib
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _import_agent_sender_windows():
    class DummyInfo:
        rc = 0

    class DummyClient:
        def __init__(self, *args, **kwargs):
            pass

        def username_pw_set(self, *args, **kwargs):
            pass

        def loop_start(self, *args, **kwargs):
            pass

        def loop_stop(self, *args, **kwargs):
            pass

        def connect(self, *args, **kwargs):
            pass

        def reconnect(self, *args, **kwargs):
            pass

        def connect_async(self, *args, **kwargs):
            pass

        def disconnect(self, *args, **kwargs):
            pass

        def reconnect_delay_set(self, *args, **kwargs):
            pass

        def publish(self, *args, **kwargs):
            return DummyInfo()

        def is_connected(self, *args, **kwargs):
            return True

    class DummyCallbackAPIVersion:
        VERSION2 = object()

    client_module = types.ModuleType("paho.mqtt.client")
    client_module.Client = DummyClient
    client_module.CallbackAPIVersion = DummyCallbackAPIVersion
    client_module.MQTT_ERR_SUCCESS = 0

    mqtt_module = types.ModuleType("paho.mqtt")
    mqtt_module.client = client_module

    paho_module = types.ModuleType("paho")

    dotenv_module = types.ModuleType("dotenv")
    dotenv_module.load_dotenv = lambda *args, **kwargs: None

    class DummyWMIClient:
        def __init__(self, *args, **kwargs):
            pass

        def Sensor(self):
            return []

    wmi_module = types.ModuleType("wmi")
    wmi_module.WMI = DummyWMIClient
    wmi_module.x_wmi = Exception

    class DummyFreq:
        def _asdict(self):
            return {"current": 3500.0, "min": 800.0, "max": 4200.0}

    class DummyVMem:
        total = 16 * 1024**3
        used = 8 * 1024**3
        available = 8 * 1024**3
        percent = 50.0

    class DummySwap:
        total = 2 * 1024**3
        used = 1 * 1024**3
        free = 1 * 1024**3
        percent = 50.0

    class DummyDisk:
        read_bytes = 0
        write_bytes = 0
        read_count = 0
        write_count = 0

    class DummyNet:
        bytes_recv = 0
        bytes_sent = 0

    class DummyIfStat:
        isup = True
        speed = 1000
        mtu = 1500
        duplex = 2

    psutil_module = types.ModuleType("psutil")
    psutil_module.cpu_count = lambda logical=True: 8 if logical else 4
    psutil_module.cpu_freq = lambda: DummyFreq()
    psutil_module.cpu_percent = lambda interval=None, percpu=False: [0.0] * 8 if percpu else 0.0
    psutil_module.virtual_memory = lambda: DummyVMem()
    psutil_module.swap_memory = lambda: DummySwap()
    psutil_module.boot_time = lambda: 0.0
    psutil_module.disk_io_counters = lambda perdisk=True: {"PhysicalDrive0": DummyDisk()}
    psutil_module.net_io_counters = lambda pernic=True: {"Ethernet": DummyNet()}
    psutil_module.net_if_stats = lambda: {"Ethernet": DummyIfStat()}

    sys.modules["paho"] = paho_module
    sys.modules["paho.mqtt"] = mqtt_module
    sys.modules["paho.mqtt.client"] = client_module
    sys.modules["dotenv"] = dotenv_module
    sys.modules["wmi"] = wmi_module
    sys.modules["psutil"] = psutil_module

    import platform

    original_platform_system = platform.system
    platform.system = lambda: "Windows"
    try:
        module_name = "hwmonitor_mqtt.agents.agent_sender_windows"
        if module_name in sys.modules:
            del sys.modules[module_name]
        return importlib.import_module(module_name)
    finally:
        platform.system = original_platform_system


def test_windows_build_esp_payload_schema_and_aggregation():
    module = _import_agent_sender_windows()

    module.metrics["cpu"] = {"percent_total": 37.4}
    module.metrics["memory"] = {
        "ram": {"percent": 66.6, "used": 8 * 1024**3, "total": 16 * 1024**3}
    }
    module.metrics["disk_io"] = {
        "PhysicalDrive0": {"rate": {"read_bytes_per_s": 100.0, "write_bytes_per_s": 10.0}},
        "PhysicalDrive1": {"rate": {"read_bytes_per_s": 50.0, "write_bytes_per_s": 5.0}},
    }
    module.metrics["network_io"] = {
        "total": {"rate": {"rx_bytes_per_s": 1234.0, "tx_bytes_per_s": 4321.0}}
    }
    module.metrics["temperatures"] = {
        "cpu": [{"current": 71.2}],
        "storage": {"nvme0": [{"current": 43.0}]},
    }
    module.metrics["gpu"] = [
        {
            "usage_percent": 57.0,
            "temperature_celsius": 68.0,
            "memory_percent": 33.3,
            "temperatures": [{"label": "GPU", "current": 68.0}],
        }
    ]

    payload = module.build_esp_payload(now_ts=1700000000)

    assert sorted(payload.keys()) == [
        "cpu",
        "disk_health",
        "disk_io",
        "gpu",
        "host",
        "memory",
        "network_io",
        "sender_version",
        "temperatures",
        "ts",
    ]
    assert payload["ts"] == 1700000000
    assert payload["disk_health"] == "unavailable"
    assert payload["cpu"]["percent_total"] == 37.4
    assert payload["memory"]["ram"]["percent"] == 66.6
    assert payload["disk_io"]["total"]["rate"]["read_bytes_per_s"] == 150.0
    assert payload["disk_io"]["total"]["rate"]["write_bytes_per_s"] == 15.0
    assert payload["temperatures"]["cpu"][0]["current"] == 71.2
    assert payload["network_io"]["total"]["rate"]["rx_bytes_per_s"] == 1234.0
    assert "mqtt_stats" not in payload
    assert "system" not in payload
    assert "gpus" not in payload


def test_windows_should_publish_esp_payload_by_change_or_heartbeat():
    module = _import_agent_sender_windows()
    module.reset_esp_publish_state()

    payload = {
        "cpu": {"percent_total": 20.0},
        "memory": {"ram": {"percent": 30.0}},
        "gpu": {"usage_percent": 10.0, "temperature_celsius": 40.0},
        "network_io": {"total": {"rate": {"rx_bytes_per_s": 1000.0, "tx_bytes_per_s": 1000.0}}},
        "disk_io": {"total": {"rate": {"read_bytes_per_s": 200.0, "write_bytes_per_s": 200.0}}},
        "temperatures": {"cpu": [{"current": 50.0}]},
    }

    assert module.should_publish_esp_payload(payload, now_monotonic=0.0) is True
    assert module.should_publish_esp_payload(payload, now_monotonic=1.0) is False
    assert module.should_publish_esp_payload(payload, now_monotonic=11.1) is True

    changed = {
        **payload,
        "cpu": {"percent_total": 28.5},
    }
    assert module.should_publish_esp_payload(changed, now_monotonic=12.0) is False
    assert module.should_publish_esp_payload(changed, now_monotonic=13.2) is True


def test_windows_esp_disk_health_transition_publishes_after_minimum_interval():
    module = _import_agent_sender_windows()
    module.reset_esp_publish_state()
    assert module.should_publish_esp_payload({"disk_health": "ok"}, now_monotonic=0.0)
    assert module.should_publish_esp_payload({"disk_health": "critical"}, now_monotonic=2.1)


def test_windows_full_payload_truncates_only_raw_attributes():
    module = _import_agent_sender_windows()
    attributes = [{"name": "x" * 300000}]
    module.metrics["disk_smart"] = {"status": "critical", "alerts": [{"severity": "critical"}], "devices": {
        "disk0": {"critical_metrics": {"wear_percent": 100}, "raw_attributes": attributes}}}
    disk = module.build_full_payload(now_ts=1)["disk_smart"]["devices"]["disk0"]
    assert disk["critical_metrics"]["wear_percent"] == 100
    assert "raw_attributes" not in disk and disk["raw_attributes_truncated"] is True
    assert module.metrics["disk_smart"]["devices"]["disk0"]["raw_attributes"] == attributes


def test_windows_storage_wmi_normalizes_reliability_metrics_and_alerts():
    module = _import_agent_sender_windows()
    class Disk:
        DeviceId = "7"
        FriendlyName = "SSD"
        SerialNumber = "serial"
        MediaType = "4"
        OperationalStatus = [2]
    class Counter:
        DeviceId = "7"
        ReadErrorsUncorrected = 1
        WriteErrorsUncorrected = 0
        Wear = 82
        Temperature = 67
        PowerOnHours = 9
        WriteBytes = 1000
    class Storage:
        def MSFT_PhysicalDisk(self): return [Disk()]
        def MSFT_StorageReliabilityCounter(self): return [Counter()]
    class WMI:
        def WMI(self, **kwargs): return Storage()
    module.wmi = WMI()
    module._lhm_lib_collector.get_sensors = lambda: []
    snapshot = module.smart_collector.poll_once(now=1)
    disk = snapshot["devices"]["7"]
    assert disk["critical_metrics"]["uncorrectable_errors"] == 1
    assert disk["critical_metrics"]["wear_percent"] == 82
    assert disk["status"] == "critical"
    assert {a["name"] for a in disk["raw_attributes"]} >= {"Wear", "Temperature", "PowerOnHours", "WriteBytes"}


def test_windows_lhm_storage_sensors_map_values_attributes_and_temperature_limits():
    from types import SimpleNamespace
    module = _import_agent_sender_windows()
    class Storage:
        def MSFT_PhysicalDisk(self): return []
        def MSFT_StorageReliabilityCounter(self): return []
    class WMI:
        def WMI(self, **kwargs): return Storage()
    module.wmi = WMI()
    module._lhm_lib_collector.get_sensors = lambda: [
        SimpleNamespace(SensorType="Temperature", Name="Composite", Parent="/nvme/0", Value=42),
        SimpleNamespace(SensorType="Temperature", Name="Warning Temperature", Parent="/nvme/0", Value=70),
        SimpleNamespace(SensorType="Temperature", Name="Critical Temperature", Parent="/nvme/0", Value=80),
        SimpleNamespace(SensorType="Level", Name="Available Spare", Parent="/nvme/0", Value=15),
        SimpleNamespace(SensorType="Level", Name="Available Spare Threshold", Parent="/nvme/0", Value=10),
        SimpleNamespace(SensorType="Level", Name="Percentage Used", Parent="/nvme/0", Value=85),
        SimpleNamespace(SensorType="Level", Name="Remaining Life", Parent="/ssd/1", Value=90),
        SimpleNamespace(SensorType="Data", Name="Data Units Written", Parent="/nvme/0", Value=123),
        SimpleNamespace(SensorType="Data", Name="Host Writes", Parent="/ssd/1", Value=456),
    ]
    snapshot = module.smart_collector.poll_once(now=1)
    nvme = snapshot["devices"]["/nvme/0"]
    assert nvme["critical_metrics"]["temperature_c"] == 42
    assert nvme["critical_metrics"]["warning_temp"] == 70
    assert nvme["critical_metrics"]["critical_temp"] == 80
    assert nvme["critical_metrics"]["spare_percent"] == 15
    assert nvme["critical_metrics"]["wear_percent"] == 85
    assert nvme["critical_metrics"]["total_bytes_written"] == 123 * 512000
    assert {a["name"] for a in nvme["raw_attributes"]} >= {
        "Composite", "Warning Temperature", "Critical Temperature", "Available Spare",
        "Available Spare Threshold", "Percentage Used", "Data Units Written",
    }
    assert snapshot["devices"]["/ssd/1"]["critical_metrics"]["wear_percent"] == 10
    assert snapshot["devices"]["/ssd/1"]["critical_metrics"]["total_bytes_written"] == 456


def test_windows_wmi_missing_reliability_fields_remain_unknown():
    module = _import_agent_sender_windows()
    class Disk:
        DeviceId = "8"
        FriendlyName = "Disk"
        MediaType = "4"
        OperationalStatus = [2]
    class Counter:
        DeviceId = "8"
    class Storage:
        def MSFT_PhysicalDisk(self): return [Disk()]
        def MSFT_StorageReliabilityCounter(self): return [Counter()]
    class WMI:
        def WMI(self, **kwargs): return Storage()
    module.wmi = WMI()
    module._lhm_lib_collector.get_sensors = lambda: []
    metrics = module.smart_collector.poll_once(now=1)["devices"]["8"]["critical_metrics"]
    assert metrics["wear_percent"] is None
    assert metrics["temperature_c"] is None
    assert metrics["power_on_hours"] is None


def test_windows_wmi_initializes_com_around_disk_access_and_isolates_bad_disks():
    module = _import_agent_sender_windows()
    events = []
    class Com:
        def CoInitialize(self): events.append("init")
        def CoUninitialize(self): events.append("uninit")
    module.pythoncom = Com()
    class Disk:
        DeviceId = "good"
        FriendlyName = "Disk"
        MediaType = "4"
        HealthStatus = 0
        OperationalStatus = [2]
    class BadDisk:
        @property
        def DeviceId(self): raise ValueError("malformed disk")
    class Counter:
        DeviceId = "good"
        ReadErrorsUncorrected = 1
        WriteErrorsUncorrected = None
    class Storage:
        def MSFT_PhysicalDisk(self): return [BadDisk(), Disk()]
        def MSFT_StorageReliabilityCounter(self): return [Counter()]
    class WMI:
        def WMI(self, **kwargs):
            assert events == ["init"]
            return Storage()
    module.wmi = WMI()
    module._lhm_lib_collector.get_sensors = lambda: []
    disk = module.smart_collector.poll_once(now=1)["devices"]["good"]
    assert disk["critical_metrics"]["uncorrectable_errors"] == 1
    assert events == ["init", "uninit"]


def test_windows_wmi_health_status_and_unknown_health_are_respected():
    module = _import_agent_sender_windows()
    class Healthy:
        DeviceId = "healthy"
        FriendlyName = "Healthy"
        MediaType = "4"
        HealthStatus = "Healthy"
        OperationalStatus = [2]
    class Unhealthy:
        DeviceId = "unhealthy"
        FriendlyName = "Unhealthy"
        MediaType = "4"
        HealthStatus = 2
        OperationalStatus = [2]
    class Unknown:
        DeviceId = "unknown"
        FriendlyName = "Unknown"
        MediaType = "4"
        HealthStatus = None
        OperationalStatus = None
    class Storage:
        def MSFT_PhysicalDisk(self): return [Healthy(), Unhealthy(), Unknown()]
        def MSFT_StorageReliabilityCounter(self): return []
    class WMI:
        def WMI(self, **kwargs): return Storage()
    module.wmi = WMI()
    module.pythoncom = None
    module._lhm_lib_collector.get_sensors = lambda: []
    devices = module.smart_collector.poll_once(now=1)["devices"]
    assert devices["healthy"]["critical_metrics"]["overall_passed"] is True
    assert devices["unhealthy"]["critical_metrics"]["overall_passed"] is False
    assert devices["unknown"]["critical_metrics"]["overall_passed"] is None


def test_windows_explicit_unknown_health_stays_unknown_when_operational_status_is_ok():
    module = _import_agent_sender_windows()
    class Disk:
        DeviceId = "unknown"
        FriendlyName = "Unknown"
        MediaType = "4"
        HealthStatus = 5
        OperationalStatus = [2]
    class Storage:
        def MSFT_PhysicalDisk(self): return [Disk()]
        def MSFT_StorageReliabilityCounter(self): return []
    class WMI:
        def WMI(self, **kwargs): return Storage()
    module.wmi = WMI()
    module.pythoncom = None
    module._lhm_lib_collector.get_sensors = lambda: []
    metrics = module.smart_collector.poll_once(now=1)["devices"]["unknown"]["critical_metrics"]
    assert metrics["overall_passed"] is None


def test_windows_collector_merges_smartctl_and_lhm_storage_temperature(monkeypatch):
    from types import SimpleNamespace
    module = _import_agent_sender_windows()
    class Storage:
        def MSFT_PhysicalDisk(self): return []
        def MSFT_StorageReliabilityCounter(self): return []
    class WMI:
        def WMI(self, **kwargs): return Storage()
    module.wmi = WMI()
    module._lhm_lib_collector.get_sensors = lambda: [SimpleNamespace(
        SensorType="Temperature", Name="Temperature", Parent="/nvme/nvme0", Value=80)]
    class Smartctl:
        def __init__(self): pass
        def _smartctl_devices(self):
            return [(r"\\.\PhysicalDrive0", {"model_name": "Drive", "smart_status": {"passed": True},
                "ata_smart_attributes": {"table": [{"id": 197, "name": "Current_Pending_Sector", "raw": {"value": 1}}]}}, {})]
    monkeypatch.setattr(module, "SmartCollector", Smartctl)
    snapshot = module.smart_collector.poll_once(now=2)
    assert snapshot["devices"][r"\\.\PhysicalDrive0"]["critical_metrics"]["unstable_sectors"] == 1
    assert snapshot["devices"]["/nvme/nvme0"]["critical_metrics"]["temperature_c"] == 80


def test_process_lhm_sensors_maps_cpu_gpu_and_storage():
    module = _import_agent_sender_windows()

    class Sensor:
        def __init__(self, sensor_type, name, value, parent):
            self.SensorType = sensor_type
            self.Name = name
            self.Value = value
            self.Parent = parent

    sensors = [
        Sensor("Load", "CPU Total", 21.0, "/intelcpu/0"),
        Sensor("Load", "CPU Core #1", 20.0, "/intelcpu/0"),
        Sensor("Load", "CPU Core #2", 22.0, "/intelcpu/0"),
        Sensor("Clock", "CPU Core #1", 4200.0, "/intelcpu/0"),
        Sensor("Clock", "CPU Core #2", 4100.0, "/intelcpu/0"),
        Sensor("Temperature", "CPU Package", 68.0, "/intelcpu/0"),
        Sensor("Temperature", "Temperature", 41.0, "/nvme/0"),
        Sensor("Load", "GPU Core", 65.0, "/gpu-nvidia/0"),
        Sensor("Temperature", "GPU Core", 71.0, "/gpu-nvidia/0"),
        Sensor("SmallData", "GPU Memory Used", 2048.0, "/gpu-nvidia/0"),
        Sensor("SmallData", "GPU Memory Total", 8192.0, "/gpu-nvidia/0"),
    ]

    cpu_block = module.get_cpu_base_block()
    cpu_block["count_logical"] = 2
    out = module.process_lhm_sensors(sensors, cpu_block)

    assert out["cpu"]["percent_total"] == 21.0
    assert out["cpu"]["percent_per_core"] == [20.0, 22.0]
    assert out["cpu"]["freq_mhz_per_core"] == [4200.0, 4100.0]
    assert out["temperatures"]["cpu"][0]["current"] == 68.0
    assert "nvme0" in out["temperatures"]["storage"]
    assert len(out["gpus"]) == 1
    assert out["gpus"][0]["usage_percent"] == 65.0
    assert out["gpus"][0]["temperature_celsius"] == 71.0
    assert out["gpus"][0]["memory_percent"] == 25.0


def test_process_lhm_sensors_skips_tjmax_distance_and_prefers_gpu_core():
    module = _import_agent_sender_windows()

    class Sensor:
        def __init__(self, sensor_type, name, value, parent):
            self.SensorType = sensor_type
            self.Name = name
            self.Value = value
            self.Parent = parent

    sensors = [
        Sensor("Temperature", "CPU Package", 45.0, "/intelcpu/0"),
        Sensor("Temperature", "Core #1 Distance to TjMax", 55.0, "/intelcpu/0"),
        Sensor("Temperature", "GPU Hot Spot", 80.0, "/gpu-nvidia/0"),
        Sensor("Temperature", "GPU Core", 66.0, "/gpu-nvidia/0"),
        Sensor("Temperature", "GPU Memory Junction", 84.0, "/gpu-nvidia/0"),
        Sensor("Temperature", "Composite Temperature", 49.0, "/nvme/1"),
        Sensor("Temperature", "Warning Temperature", 69.0, "/nvme/1"),
        Sensor("Temperature", "Critical Temperature", 74.0, "/nvme/1"),
    ]

    out = module.process_lhm_sensors(sensors, module.get_cpu_base_block())
    assert [t["label"] for t in out["temperatures"]["cpu"]] == ["CPU Package"]
    assert out["gpus"][0]["temperature_celsius"] == 66.0
    assert out["gpus"][0]["temperature_label"] == "GPU Core"
    assert len(out["gpus"][0]["temperatures"]) == 3
    assert [t["label"] for t in out["temperatures"]["storage"]["nvme1"]] == ["Composite Temperature"]


def test_windows_gpu_nvidia_fallback_parses_csv(monkeypatch):
    module = _import_agent_sender_windows()

    class DummyResult:
        def __init__(self):
            self.returncode = 0
            self.stdout = "57, 68, 2048, 8192, 70\n"

    monkeypatch.setattr(module.subprocess, "run", lambda *args, **kwargs: DummyResult())
    gpus = module.get_gpu_block_nvidia_fallback()

    assert len(gpus) == 1
    assert gpus[0]["usage_percent"] == 57.0
    assert gpus[0]["temperature_celsius"] == 68.0
    assert gpus[0]["memory_percent"] == 25.0
    assert gpus[0]["temperatures"][0]["label"] == "GPU"


def test_update_lhm_metrics_keeps_last_known_gpu_and_cpu_temp_on_partial_poll():
    module = _import_agent_sender_windows()
    module.metrics["cpu"] = module.get_cpu_base_block()
    module.metrics["temperatures"] = None
    module.metrics["gpu"] = []
    module.get_gpu_block_nvidia_fallback = lambda: []

    class Sensor:
        def __init__(self, sensor_type, name, value, parent):
            self.SensorType = sensor_type
            self.Name = name
            self.Value = value
            self.Parent = parent

    full = [
        Sensor("Temperature", "CPU Package", 67.0, "/intelcpu/0"),
        Sensor("Load", "GPU Core", 44.0, "/gpu-nvidia/0"),
        Sensor("Temperature", "GPU Core", 70.0, "/gpu-nvidia/0"),
    ]
    partial = [
        Sensor("Load", "CPU Total", 12.0, "/intelcpu/0"),
    ]

    module.update_lhm_metrics(full)
    assert module.metrics["temperatures"]["cpu"][0]["current"] == 67.0
    assert len(module.metrics["gpu"]) == 1
    assert module.metrics["gpu"][0]["temperature_celsius"] == 70.0

    module.update_lhm_metrics(partial)
    assert module.metrics["temperatures"]["cpu"][0]["current"] == 67.0
    assert len(module.metrics["gpu"]) == 1
    assert module.metrics["gpu"][0]["temperature_celsius"] == 70.0


def test_process_lhm_sensors_picks_cpu_temp_by_name_when_parent_is_generic():
    module = _import_agent_sender_windows()

    class Sensor:
        def __init__(self, sensor_type, name, value, parent):
            self.SensorType = sensor_type
            self.Name = name
            self.Value = value
            self.Parent = parent

    sensors = [
        Sensor("Temperature", "CPU Package", 63.5, "/lpc/nct6798d/0"),
        Sensor("Load", "GPU Core", 17.0, "/gpu-intel/0"),
    ]

    out = module.process_lhm_sensors(sensors, module.get_cpu_base_block())
    assert out["temperatures"]["cpu"][0]["current"] == 63.5


def test_update_lhm_metrics_keeps_missing_secondary_gpu_from_previous_cycle():
    module = _import_agent_sender_windows()
    module.metrics["cpu"] = module.get_cpu_base_block()
    module.metrics["temperatures"] = None
    module.metrics["gpu"] = []
    module.get_gpu_block_nvidia_fallback = lambda: []

    class Sensor:
        def __init__(self, sensor_type, name, value, parent):
            self.SensorType = sensor_type
            self.Name = name
            self.Value = value
            self.Parent = parent

    full = [
        Sensor("Load", "GPU Core", 44.0, "/gpu-nvidia/0"),
        Sensor("Temperature", "GPU Core", 70.0, "/gpu-nvidia/0"),
        Sensor("Load", "GPU Core", 55.0, "/gpu-nvidia/1"),
        Sensor("Temperature", "GPU Core", 75.0, "/gpu-nvidia/1"),
    ]
    partial = [
        Sensor("Load", "GPU Core", 22.0, "/gpu-nvidia/0"),
        Sensor("Temperature", "GPU Core", 66.0, "/gpu-nvidia/0"),
    ]

    module.update_lhm_metrics(full)
    assert len(module.metrics["gpu"]) == 2
    assert module.metrics["gpu"][1]["id"] == "nvidia-1"
    assert module.metrics["gpu"][1]["temperature_celsius"] == 75.0

    module.update_lhm_metrics(partial)
    assert len(module.metrics["gpu"]) == 2
    gpu_by_id = {gpu["id"]: gpu for gpu in module.metrics["gpu"]}
    assert gpu_by_id["nvidia-0"]["temperature_celsius"] == 66.0
    assert gpu_by_id["nvidia-1"]["temperature_celsius"] == 75.0


def test_process_lhm_sensors_real_intel_n100_dump():
    import json
    from types import SimpleNamespace

    module = _import_agent_sender_windows()
    fixture = Path(__file__).parent / "fixtures" / "lhm-intel-n100.json"
    sensors = [SimpleNamespace(**s) for s in json.loads(fixture.read_text())["sensors"]]

    out = module.process_lhm_sensors(sensors, module.get_cpu_base_block())

    cpu_labels = {t["label"] for t in out["temperatures"]["cpu"]}
    assert "CPU Package" in cpu_labels and not any("TjMax" in label for label in cpu_labels)
    assert max(t["current"] for t in out["temperatures"]["cpu"]) == 68.0
    assert [t["label"] for t in out["temperatures"]["storage"]["nvme1"]] == ["Composite Temperature"]
    (gpu,) = out["gpus"]
    assert gpu["usage_percent"] == 11.7
    assert gpu["memory_percent"] == 8.4
    # Intel integrated GPUs expose no temperature sensor in LHM.
    assert gpu["temperature_celsius"] is None


def test_dump_sensors_keeps_stdout_pure_json(monkeypatch, capsys):
    import json

    module = _import_agent_sender_windows()

    class Collector:
        _error = None

        @property
        def available(self):
            print("Loaded LibreHardwareMonitorLib: fake.dll")
            return True

        def get_sensors(self):
            return [module.LHMSensorSnapshot("Temperature", "CPU Package", 68.0, "/intelcpu/0")]

    monkeypatch.setattr(module, "_lhm_lib_collector", Collector())
    monkeypatch.setattr(module, "pawnio_version", lambda: "2.2.0.0")
    module.dump_sensors()

    out = capsys.readouterr()
    assert json.loads(out.out)["sensors"] == [{"SensorType": "Temperature", "Name": "CPU Package", "Value": 68.0, "Parent": "/intelcpu/0"}]
    assert "Loaded LibreHardwareMonitorLib" in out.err


def test_sender_version_uses_installed_manifest_or_unknown(tmp_path, monkeypatch):
    import json
    module = _import_agent_sender_windows()
    monkeypatch.setattr(sys, 'argv', [str(tmp_path / 'sender.exe')])
    assert module.installed_identity() == (None, None)
    assert module.build_full_payload(now_ts=1)['sender_version'] is None
    assert module.build_esp_payload(now_ts=1)['sender_version'] is None
    for invalid in ({}, {'version': 'latest', 'source': 'a' * 40}, {'version': '1.2.3', 'source': None}):
        (tmp_path / 'manifest.json').write_text(json.dumps(invalid))
        assert module.installed_identity() == (None, None)
    (tmp_path / 'manifest.json').write_text(json.dumps({'version': '4.5.6', 'source': 'a' * 40}))
    assert module.installed_identity() == ('4.5.6', 'a' * 40)
    monkeypatch.setattr(module, 'SENDER_VERSION', module.installed_identity()[0])
    assert module.build_full_payload(now_ts=1)['sender_version'] == '4.5.6'
    assert module.build_esp_payload(now_ts=1)['sender_version'] == '4.5.6'


def test_windows_docker_only_in_full_payload():
    module = _import_agent_sender_windows()
    assert "docker" not in module.build_full_payload(now_ts=1)
    snapshot = {"status": "ok", "observed_at": 42, "containers": [{"id": "abc"}], "truncated": False}
    module.metrics["docker"] = snapshot
    assert module.build_full_payload(now_ts=1)["docker"] == snapshot
    assert "docker" not in module.build_esp_payload(now_ts=1)


def test_gpu_load_selection_synthetic():
    from types import SimpleNamespace

    module = _import_agent_sender_windows()
    # Synthetic sensor readings; not a hardware dump.
    def sensor(name, value, parent='/gpu-amd/0'):
        return SimpleNamespace(SensorType='Load', Name=name, Value=value, Parent=parent)

    def usages(sensors):
        return [gpu['usage_percent'] for gpu in module.process_lhm_sensors(sensors, {})['gpus']]

    for readings, expected in [
        ([sensor('GPU Core', 30), sensor('D3D Compute', 238)], 30),
        ([sensor('GPU Core', 0), sensor('D3D Compute', 50)], 0),
        ([sensor('D3D Compute', 238)], 100),
        ([sensor('D3D Compute', 40), sensor('GPU Memory', 90)], 40),
        ([sensor('GPU Core', float('nan')), sensor('D3D Compute', 40)], 40),
        ([sensor('GPU Core', 'bad'), sensor('D3D Compute', 40)], 40),
    ]:
        assert usages(readings) == [expected]
        assert usages(list(reversed(readings))) == [expected]
    assert usages([sensor('GPU Core', 30), sensor('D3D Compute', 238, '/gpu-amd/1')]) == [30, 100]


def test_gpu_load_selection_real_amd_b660m_dump():
    import json
    from types import SimpleNamespace

    module = _import_agent_sender_windows()
    fixture = Path(__file__).parent / "fixtures" / "lhm-amd-b660m.json"
    sensors = [SimpleNamespace(**s) for s in json.loads(fixture.read_text())["sensors"]]

    def amd_usage():
        return next(gpu["usage_percent"] for gpu in module.process_lhm_sensors(sensors, {})["gpus"] if gpu["id"] == "amd-0")

    assert amd_usage() == 100.0
    next(sensor for sensor in sensors if sensor.Name == "GPU Core").Value = 80.0
    assert amd_usage() == 80.0


def test_windows_full_filesystems_snapshot_is_not_in_esp():
    module = _import_agent_sender_windows()
    sample = [{"mount": "C:\\", "total_bytes": 100, "free_bytes": 25}]
    module.metrics["filesystems"] = sample
    assert module.build_full_payload(now_ts=1)["filesystems"] == sample
    assert "filesystems" not in module.build_esp_payload(now_ts=1)
