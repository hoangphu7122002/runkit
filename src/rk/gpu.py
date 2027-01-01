"""Sample GPU memory/utilisation with nvidia-smi (no-op if it is missing)."""
import shutil
import subprocess
import threading
import time
from pathlib import Path

QUERY = "index,memory.used,utilization.gpu"


class GpuSampler:
    def __init__(self, out_csv: Path, interval: float = 10.0):
        self.out_csv, self.interval = Path(out_csv), interval
        self.peak_mem_mb: dict[int, int] = {}
        self._stop = threading.Event()
        self._t: threading.Thread | None = None

    def _sample(self, f) -> None:
        try:
            out = subprocess.run(["nvidia-smi", f"--query-gpu={QUERY}", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=10).stdout
        except Exception:
            return
        ts = time.strftime("%H:%M:%S")
        for line in out.strip().splitlines():
            try:
                idx, mem, util = [int(x) for x in line.split(",")]
            except ValueError:
                continue
            f.write(f"{ts},{idx},{mem},{util}\n"); f.flush()
            self.peak_mem_mb[idx] = max(self.peak_mem_mb.get(idx, 0), mem)

    def _loop(self) -> None:
        with open(self.out_csv, "w") as f:
            f.write("time,gpu,mem_mb,util_pct\n")
            while not self._stop.is_set():
                self._sample(f)
                self._stop.wait(self.interval)
            self._sample(f)

    def start(self) -> None:
        if self.interval > 0 and shutil.which("nvidia-smi"):
            self._t = threading.Thread(target=self._loop, daemon=True); self._t.start()

    def stop(self) -> None:
        self._stop.set()
        if self._t:
            self._t.join(timeout=15)
