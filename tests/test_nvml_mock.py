"""Mocked NVML: energy counter, fallbacks, failures (PLAN 14)."""

from wattop.sources.nvml import NvmlSource


class FakePci:
    busId = "0000:65:00.0"


class FakeUtil:
    gpu = 42
    memory = 17


class FakeMem:
    used = 1234567890


class FakeNvml:
    """Configurable pynvml stand-in."""

    def __init__(
        self,
        *,
        count=1,
        energy=None,          # None -> counter unsupported (raise)
        power_mw=14000,
        limit_mw=175000,
        temp=41,
        hang=False,
        device_vanishes=False,
    ):
        self.count = count
        self.energy = energy
        self.power_mw = power_mw
        self.limit_mw = limit_mw
        self.temp = temp
        self.hang = hang
        self.vanished = device_vanishes
        self.calls = []

    def nvmlInit(self):
        pass

    def nvmlDeviceGetCount(self):
        return self.count

    def nvmlDeviceGetHandleByIndex(self, i):
        if self.vanished:
            raise RuntimeError("CUDA_ERROR_UNKNOWN")
        return f"handle{i}"

    def nvmlDeviceGetUUID(self, h):
        return "GPU-abcdef01-2345-6789-abcd-ef0123456789"

    def nvmlDeviceGetName(self, h):
        return "NVIDIA GeForce RTX 2070"

    def nvmlDeviceGetPciInfo(self, h):
        return FakePci()

    def nvmlDeviceGetTotalEnergyConsumption(self, h):
        self.calls.append("energy")
        if self.energy is None:
            raise NotImplementedError("not supported")
        return self.energy

    def nvmlDeviceGetPowerUsage(self, h):
        if self.hang:
            raise TimeoutError("nvml hung")
        return self.power_mw

    def nvmlDeviceGetPowerManagementLimit(self, h):
        return self.limit_mw

    def nvmlDeviceGetTemperature(self, h, where):
        return self.temp

    def nvmlDeviceGetFanSpeed(self, h):
        return 30

    def nvmlDeviceGetUtilizationRates(self, h):
        return FakeUtil()

    def nvmlDeviceGetMemoryInfo(self, h):
        return FakeMem()

    def nvmlDeviceGetClockInfo(self, h, clk):
        return 1500

    def nvmlDeviceGetCurrentClocksThrottleReasons(self, h):
        return 0


def _src(**kw):
    return NvmlSource(nvm=FakeNvml(**kw))


def test_energy_counter_preferred():
    s = _src(energy=9_000_000)   # mJ
    assert s.available()
    rs = s.sample()
    e = [r for r in rs if r.sensor_id == "energy.nvml.gpu0"]
    assert len(e) == 1 and e[0].unit == "mJ" and e[0].value == 9_000_000
    assert not any(r.sensor_id == "power.nvml.gpu0" for r in rs)


def test_fallback_instant_power_when_counter_unsupported():
    s = _src(energy=None, power_mw=14000)
    rs = s.sample()
    assert s._devices[0].uses_energy_counter is False
    p = [r for r in rs if r.sensor_id == "power.nvml.gpu0"]
    assert p and abs(p[0].value - 14.0) < 1e-9


def test_aux_readings_present():
    s = _src(energy=1)
    rs = {(r.sensor_id, r.kind): r for r in s.sample()}
    assert ("temp.nvml.gpu0", "temp") in rs
    assert ("util.nvml.gpu0.gpu", "util") in rs
    assert ("limit.nvml.gpu0", "power") in rs
    assert ("freq.nvml.gpu0.gpu", "freq") in rs
    assert ("flag.nvml.gpu0.throttle", "flag") in rs


def test_device_disappears_is_unavailable():
    s = NvmlSource(nvm=FakeNvml(device_vanishes=True))
    assert not s.available()
    assert "error" in s.meta()


def test_init_failure_is_unavailable():
    class Broken(FakeNvml):
        def nvmlInit(self):
            raise RuntimeError("NVML init failed")

    s = NvmlSource(nvm=Broken())
    assert not s.available()
    assert s.sample() == []


def test_include_by_uuid():
    s = NvmlSource(include=["GPU-abcdef01-2345-6789-abcd-ef0123456789"],
                   nvm=FakeNvml())
    assert s.available()
    s2 = NvmlSource(include=["GPU-00000000-0000-0000-0000-000000000000"],
                    nvm=FakeNvml())
    assert not s2.available()


def test_exclude_by_pci():
    s = NvmlSource(exclude=["0000:65:00.0"], nvm=FakeNvml())
    assert not s.available()


def test_no_gpu_is_unavailable():
    assert not NvmlSource().available()   # real pynvml absent/fails here


def test_meta_includes_device_index():
    """build_group reads dev['index'] to wire per-GPU pipelines; a missing
    key crashes the CLI on any NVIDIA host."""
    s = _src(energy=1)
    devs = s.meta()["devices"]
    assert devs[0]["index"] == 0


def test_sample_cached_within_burst():
    """N per-device views share one source; a burst of sample() calls (one
    tick) must hit NVML once, not N times."""
    nvm = FakeNvml(count=1, energy=1)
    s = NvmlSource(nvm=nvm)
    s.sample()
    first = len(nvm.calls)
    s.sample()
    s.sample()
    assert len(nvm.calls) == first        # cached, no extra round-trip


def test_sample_not_cached_across_ticks():
    nvm = FakeNvml(count=1, energy=1)
    s = NvmlSource(nvm=nvm)
    s._CACHE_BURST_S = 0.0
    s.sample()
    first = len(nvm.calls)
    s.sample()
    assert len(nvm.calls) > first         # stale burst -> re-sample
