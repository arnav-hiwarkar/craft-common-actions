"""A deterministic CI control and a CPU regression with the same output."""
import os
from pathlib import Path
import shutil
import time


checkout = Path(os.environ["BENCH_CHECKOUT"])
load = 2.1 if (checkout / "seed-cpu-regression").is_file() else 2.0
control = Path(os.environ["BENCH_SHARED"]) / "smoke.mp4"
product = Path(os.environ["BENCH_OUTPUT_DIR"]) / "output.mp4"
if control.exists():
    shutil.copyfile(control, product)
else:
    product.write_text("synthetic export\n")

# Process CPU time keeps the seed independent of scheduling delays.
deadline = time.process_time() + load
while time.process_time() < deadline:
    pass
