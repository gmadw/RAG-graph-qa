# ⚡ backend: 1.4× faster

`D:\miniconda3\python.exe perf_workload.py` went from **21.29s** to **14.87s** (median of 5 runs each, original and Rust interleaved).

![fast-anything report](report.svg)

| function | per call | checked against |
|---|---|---|
| `app.providers.clean_ocr_text` | **5.3×** (19.2ms → 3.6ms) | 684/684 recorded real calls |

The original code stays in place: set `FAST_ANYTHING_DISABLE=1` to run it, or `fast-anything disable <id>` to remove the switch.

<sub>Made with [fast-anything](https://github.com/EL4CTEO/fast-anything)</sub>
