#!/usr/bin/env python3
"""Sangfor-OCR document parsing (inference only).

Runs the Sangfor-OCR pipeline on a directory of page images: MinerU native two-step parsing with the
Sangfor-OCR weights, followed by the post-processing rules. Writes one Markdown file per page image,
named after the image (for OmniDocBench: ready for the official end2end evaluation).

Requirements on the host: Python >= 3.8, Docker with GPU access, one GPU (80 GB class recommended),
the Sangfor-OCR weights, the vLLM image (vllm/vllm-openai:v0.8.5) and the processing image built from
docker/Dockerfile.engine. No privileged container and no Docker socket mount are needed.

Example:
  python3 infer.py --images /path/OmniDocBench/images --model /path/Sangfor-OCR --out ./predictions --gpu 0
"""
import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time

REPO = Path(__file__).resolve().parent
ENGINE = REPO / "engine"
PAGES = ENGINE / "code/runtime/runs/native_full1651_gpu5_v2/pages.json"
OMNIDOCBENCH_HASHES = REPO / "configs/omnidocbench_v1.6_images.sha256.json"
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}
ENGINE_IMAGE = "sangfor-ocr-engine:2.0"
VLLM_IMAGE = "vllm/vllm-openai:v0.8.5"


def run(cmd, **kw):
    print("+", " ".join(map(str, cmd)), flush=True)
    return subprocess.run(list(map(str, cmd)), check=True, **kw)


def docker_rm(name):
    subprocess.run(["docker", "rm", "-f", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def memory_utilization(value, gpu):
    """vLLM 0.8.5 counts memory already used on the GPU by other processes against
    --gpu-memory-utilization. "auto:<MiB>" converts a target for this service into a fraction,
    measured on the host when the service starts."""
    if not value.startswith("auto:"):
        return value
    used, total = map(float, subprocess.check_output(
        ["nvidia-smi", "-i", str(gpu), "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
        text=True).split(","))
    fraction = min(0.95, (used + float(value[5:])) / total)
    print(f"gpu {gpu}: {used:.0f} of {total:.0f} MiB in use, gpu_memory_utilization {fraction:.3f}", flush=True)
    return f"{fraction:.3f}"


def build_manifest(images):
    """Page list of an image directory, in the engine's manifest format (id = file name stem)."""
    files = sorted((p for p in images.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES),
                   key=lambda p: p.stem)
    if not files:
        raise SystemExit(f"no {'/'.join(sorted(IMAGE_SUFFIXES))} images in {images}")
    stems = [p.stem for p in files]
    if len(set(stems)) != len(stems):
        raise SystemExit("image file names must be unique without their extension")
    pages = [dict(id=p.stem, image=f"/opt/p2t10/images/{p.name}") for p in files]
    return json.dumps(pages, indent=2).encode(), len(pages)


def verify_omnidocbench(images):
    """Optional check that the directory holds exactly the OmniDocBench v1.6 release images."""
    hashes = json.loads(OMNIDOCBENCH_HASHES.read_text())
    present = {p.name for p in images.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES}
    if present != set(hashes):
        raise SystemExit(f"not the OmniDocBench v1.6 image set: {len(set(hashes) - present)} missing, "
                         f"{len(present - set(hashes))} additional")
    bad = [name for name, digest in sorted(hashes.items())
           if hashlib.sha256((images / name).read_bytes()).hexdigest() != digest]
    if bad:
        raise SystemExit(f"{len(bad)} images differ from the OmniDocBench v1.6 release, e.g. {bad[:3]}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--images", required=True, type=Path, help="directory of page images (.png/.jpg/.jpeg)")
    parser.add_argument("--model", required=True, type=Path, help="Sangfor-OCR checkpoint directory")
    parser.add_argument("--out", required=True, type=Path, help="output directory (Markdown per page)")
    parser.add_argument("--gpu", default="0", help="physical GPU index for the model service")
    parser.add_argument("--gpu-memory-utilization", default="0.7",
                        help='fraction of GPU memory for the model service, or "auto:<MiB>" on a GPU shared with '
                             'other processes (e.g. auto:30000)')
    parser.add_argument("--gpu-access", choices=["toolkit", "device"], default="toolkit",
                        help="toolkit: docker --gpus (NVIDIA Container Toolkit); device: pass /dev/nvidia* "
                             "through directly, for hosts where the toolkit cannot be used")
    parser.add_argument("--engine-image", default=ENGINE_IMAGE)
    parser.add_argument("--vllm-image", default=VLLM_IMAGE)
    parser.add_argument("--verify-omnidocbench", action="store_true",
                        help="check that --images is exactly the OmniDocBench v1.6 release image set")
    parser.add_argument("--keep-service", action="store_true", help="leave the model service running")
    parser.add_argument("--workdir", type=Path, default=REPO / "work",
                        help="per-run working copies of the engine and intermediate outputs")
    parser.add_argument("--resume-native", type=Path,
                        help="native output directory of an earlier run on the same images to resume from")
    parser.add_argument("--docker-arg", action="append", default=[],
                        help="extra argument for the model service container (repeatable), "
                             "e.g. a host-specific driver library mount")
    args = parser.parse_args()

    images, model, out = args.images.resolve(), args.model.resolve(), args.out.resolve()
    assert (model / "model.safetensors").is_file(), "model directory must contain model.safetensors"
    if args.verify_omnidocbench:
        verify_omnidocbench(images)
    manifest, n = build_manifest(images)
    out.mkdir(parents=True, exist_ok=True)

    # Every run starts from a pristine copy of the engine: no outputs of other runs exist in it.
    run_id = "p2t10_" + dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d_%H%M%S")
    engine = (args.workdir / run_id / "engine").resolve()
    shutil.copytree(ENGINE, engine, symlinks=True)
    # Install this input's page list, then bring every recorded hash up to date for this input and this
    # processing image (library files of a locally rebuilt image may differ in patch releases).
    (engine / PAGES.relative_to(ENGINE)).write_bytes(manifest)
    run(["docker", "run", "--rm", "--network", "none", "-v", f"{engine}:/opt/p2t10/engine",
         "-v", f"{model}:/opt/p2t10/model:ro", "-v", f"{ENGINE}:/opt/p2t10/stage:ro",
         "-v", f"{REPO / 'tools'}:/opt/p2t10/tools:ro", args.engine_image,
         "python", "/opt/p2t10/tools/refreeze.py", "/opt/p2t10/engine", "/opt/p2t10/stage"])
    service = f"p2t10-vllm-{run_id.replace('_', '-')}"
    docker_rm(service)
    mounts = ["-v", f"{engine}:/opt/p2t10/engine", "-v", f"{model}:/opt/p2t10/model:ro"]
    try:
        if args.gpu_access == "toolkit":
            gpu_args = ["--gpus", f"device={args.gpu}"]
        else:
            gpu_args = ["--runtime=runc", "-e", "NVIDIA_VISIBLE_DEVICES=void"]
            for dev in [f"/dev/nvidia{args.gpu}", "/dev/nvidiactl", "/dev/nvidia-uvm", "/dev/nvidia-uvm-tools"]:
                gpu_args += ["--device", dev]
        run(["docker", "run", "-d", "--name", service, *gpu_args, "--shm-size", "16g",
             *mounts, "-v", f"{engine}/code/runtime/mineru_server.sh:/mineru_server.sh:ro", *args.docker_arg,
             "-e", "MODEL=/opt/p2t10/model", "-e", "PORT=28021", "-e", f"FT1021_VIEW_ID={service}",
             "-e", f"GPU_MEMORY_UTIL={memory_utilization(args.gpu_memory_utilization, args.gpu)}",
             "-e", "OMP_NUM_THREADS=4", "-e", "MKL_NUM_THREADS=4", "-e", "OPENBLAS_NUM_THREADS=1",
             "--entrypoint", "/bin/bash", args.vllm_image, "/mineru_server.sh"])
        started = time.time()
        # The processing container shares the service's network namespace and reaches it over HTTP.
        run(["docker", "run", "--rm", "--network", f"container:{service}", *mounts,
             "-v", f"{images}:/opt/p2t10/images:ro", "-v", f"{out}:/opt/p2t10/output",
             *(["-v", f"{args.resume_native.resolve()}:/opt/p2t10/resume_native:ro"] if args.resume_native else []),
             args.engine_image, "python", "-B", "/opt/p2t10/engine/p2t10_run.py",
             "--run-id", run_id, "--container", service,
             *(["--native-input", "/opt/p2t10/resume_native"] if args.resume_native else [])])
        summary = json.loads((out / "run_summary.json").read_text())
        print(json.dumps(dict(pages=n, predictions=str(out / "markdown"), run_id=run_id, workdir=str(engine.parent),
                              extra_requests=summary.get("extra_requests"),
                              wall_minutes=round((time.time() - started) / 60, 1)), indent=2))
    finally:
        if not args.keep_service:
            docker_rm(service)


if __name__ == "__main__":
    sys.exit(main())
