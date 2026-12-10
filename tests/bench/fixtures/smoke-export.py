"""A deterministic CI control and a CPU regression with the same output."""
import os
from pathlib import Path
import shutil
import time


checkout = Path(os.environ["BENCH_CHECKOUT"])
load = 2.1 if (checkout / "seed-cpu-regression").is_file() else 2.0
reference = Path(os.environ["BENCH_SHARED"]) / "reference"
product = Path(os.environ["BENCH_OUTPUT_DIR"]) / "output.y4m"
if reference.exists():
    shutil.copyfile(reference, product)
else:
    product.write_text("synthetic export\n")

# Process CPU time keeps the seed independent of scheduling delays.
deadline = time.process_time() + load
while time.process_time() < deadline:
    pass
