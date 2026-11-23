"""Split a page-image directory into N parts in file-name order (hard links when possible, else copies).

usage: python3 tools/split_images.py SRC_DIR DST_PREFIX N   ->  DST_PREFIX_1 ... DST_PREFIX_N
Used for the Real5 runs in results/real5/ (3 parts of about 450 pages per scenario).
"""
import os
import shutil
import sys
from pathlib import Path

src, prefix, n = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
files = sorted(p for p in src.iterdir() if p.suffix.lower() in {".png", ".jpg", ".jpeg"})
size = -(-len(files) // n)
for i in range(n):
    dst = Path(f"{prefix}_{i + 1}")
    dst.mkdir(parents=True, exist_ok=False)
    for f in files[i * size:(i + 1) * size]:
        try:
            os.link(f, dst / f.name)
        except OSError:
            shutil.copy2(f, dst / f.name)
    print(dst, len(list(dst.iterdir())))
