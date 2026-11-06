#!/usr/bin/env python3
"""Sangfor-OCR document parsing (inference only).

Runs the Sangfor-OCR pipeline on a directory of page images: MinerU native two-step parsing with the
Sangfor-OCR weights, followed by the post-processing rules. Writes one Markdown file per page image,
named after the image (for OmniDocBench: ready for the official end2end evaluation).

Requirements on the host: Python >= 3.8, Docker, GPU access for the model service, the Sangfor-OCR
weights, the vLLM image (vllm/vllm-openai:v0.8.5) and the processing image (ghcr.io/sg56442/sangfor-ocr-engine:2.0, or built from
docker/Dockerfile.engine).
No privileged container and no Docker socket mount are needed.

Model service, one of:
  --gpu 0          start the vLLM service on GPU 0 (default)
  --gpu 0,1,2,3    start one service per GPU; native parsing is split into page shards across them,
                   the shards are merged and the remaining pipeline runs on the first GPU
  --server-url URL[,URL...]
                   use running services started with scripts/serve_vllm.sh (or the same settings,
                   see docs/SERVING.md); several URLs split native parsing the same way

Examples:
  python3 infer.py --images /path/OmniDocBench/images --model /path/Sangfor-OCR --out ./predictions --gpu 0
  python3 infer.py --images /path/pages --model /path/Sangfor-OCR --out ./predictions --gpu 0,1,2,3
  python3 infer.py --images /path/pages --model /path/Sangfor-OCR --out ./predictions \\
      --server-url http://host.docker.internal:8000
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
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parent
ENGINE = REPO / "engine"
PAGES = ENGINE / "code/runtime/runs/native_full1651_gpu5_v2/pages.json"
OMNIDOCBENCH_HASHES = REPO / "configs/omnidocbench_v1.6_images.sha256.json"
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}
ENGINE_IMAGE = "ghcr.io/sg56442/sangfor-ocr-engine:2.0"
VLLM_IMAGE = "vllm/vllm-openai:v0.8.5"
SERVICE_PORT = 28021  # the pipeline addresses its model service at 127.0.0.1:28021


def run(cmd, **kw):
    print("+", " ".join(map(str, cmd)), flush=True)
    return subprocess.run(list(map(str, cmd)), check=True, **kw)


def docker_rm(name):
    subprocess.run(["docker", "rm", "-f", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def service_running(name):
    r = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", name],
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True)
    return r.stdout.strip() == "true"


def run_watched(jobs):
    """Wait for processing containers, given as (cmd, container name, service, log file or None).

    The model services are checked every 10 s: if one exits (e.g. vLLM cannot start), its processing
    containers are stopped and the run fails with the end of the service log instead of waiting forever."""
    procs = []
    for cmd, name, service, log in jobs:
        print("+", " ".join(map(str, cmd)), flush=True)
        procs.append((subprocess.Popen(list(map(str, cmd)), stdout=log,
                                       stderr=subprocess.STDOUT if log else None), name, service))
    try:
        while any(p.poll() is None for p, _, _ in procs):
            time.sleep(10)
            dead = {s.name for _, _, s in procs if s.started and not service_running(s.name)}
            if dead:
                for p, name, s in procs:
                    if s.name in dead and p.poll() is None:
                        docker_rm(name)
                for name in sorted(dead):
                    print(f"model service {name} exited; last lines of its log:", file=sys.stderr, flush=True)
                    subprocess.run(["docker", "logs", "--tail", "30", name])
                raise SystemExit(f"model service {', '.join(sorted(dead))} exited during the run")
    finally:
        for p, name, _ in procs:
            if p.poll() is None:
                docker_rm(name)
                p.kill()
            p.wait()
    return [p.returncode for p, _, _ in procs]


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
    return [dict(id=p.stem, image=f"/opt/p2t10/images/{p.name}") for p in files]


def manifest_bytes(pages):
    return json.dumps(pages, indent=2).encode()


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


class Service:
    """A model service the processing container talks to: started here on a GPU, or given by URL."""

    def __init__(self, args, name, gpu=None, url=None):
        self.args, self.name, self.gpu, self.url, self.started = args, name, gpu, url, False

    def start(self, engine, model):
        if self.url:
            return
        args = self.args
        docker_rm(self.name)
        if args.gpu_access == "toolkit":
            gpu_args = ["--gpus", f"device={self.gpu}"]
        else:
            gpu_args = ["--runtime=runc", "-e", "NVIDIA_VISIBLE_DEVICES=void"]
            for dev in [f"/dev/nvidia{self.gpu}", "/dev/nvidiactl", "/dev/nvidia-uvm", "/dev/nvidia-uvm-tools"]:
                gpu_args += ["--device", dev]
        run(["docker", "run", "-d", "--name", self.name, *gpu_args, "--shm-size", "16g",
             "-v", f"{engine}:/opt/p2t10/engine", "-v", f"{model}:/opt/p2t10/model:ro",
             "-v", f"{engine}/code/runtime/mineru_server.sh:/mineru_server.sh:ro", *args.docker_arg,
             "-e", "MODEL=/opt/p2t10/model", "-e", f"PORT={SERVICE_PORT}", "-e", f"FT1021_VIEW_ID={self.name}",
             "-e", f"GPU_MEMORY_UTIL={memory_utilization(args.gpu_memory_utilization, self.gpu)}",
             "-e", "OMP_NUM_THREADS=4", "-e", "MKL_NUM_THREADS=4", "-e", "OPENBLAS_NUM_THREADS=1",
             "--entrypoint", "/bin/bash", args.vllm_image, "/mineru_server.sh"])
        self.started = True

    def stop(self):
        if self.started and not self.args.keep_service:
            docker_rm(self.name)
            self.started = False

    def container_args(self, command):
        """docker run arguments and command for a processing container that uses this service."""
        if not self.url:
            return ["--network", f"container:{self.name}"], command
        u = urlparse(self.url)
        host, port = u.hostname, u.port or 80
        wrapped = ["bash", "-c", f"python /opt/p2t10/tools/forward.py {SERVICE_PORT} {host} {port} & exec \"$@\"",
                   "forward", *command]
        return ["--add-host", "host.docker.internal:host-gateway"], wrapped


def processing(args, service, name, engine, model, images, extra_mounts, command):
    network, command = service.container_args(command)
    return ["docker", "run", "--rm", "--name", name, *network, "-v", f"{engine}:/opt/p2t10/engine",
            "-v", f"{model}:/opt/p2t10/model:ro", "-v", f"{images}:/opt/p2t10/images:ro",
            "-v", f"{REPO / 'tools'}:/opt/p2t10/tools:ro", *extra_mounts, args.engine_image, *command]


def sharded_native(args, services, pages, engine, model, images, workroot):
    """Native parsing split into contiguous page shards, one per service; returns the merged output."""
    k = len(services)
    size = -(-len(pages) // k)
    shards = [pages[i * size:(i + 1) * size] for i in range(k)]
    shards = [s for s in shards if s]
    jobs = []
    try:
        for i, (service, shard) in enumerate(zip(services, shards)):
            shard_engine = workroot / f"shard{i}" / "engine"
            shutil.copytree(engine, shard_engine, symlinks=True)
            (shard_engine / "shard_pages.json").write_bytes(manifest_bytes(shard))
            service.start(shard_engine, model)
            name = f"{workroot.name}-shard{i}"
            cmd = processing(args, service, name, shard_engine, model, images, [], [
                "python", "-B", "/opt/p2t10/engine/code/runtime/run_native.py",
                "--pages", "/opt/p2t10/engine/shard_pages.json",
                "--out", "/opt/p2t10/engine/runs/native_shard", "--port", str(SERVICE_PORT), "--audit"])
            jobs.append((cmd, name, service, (workroot / f"shard{i}.log").open("w")))
        failed = [i for i, rc in enumerate(run_watched(jobs)) if rc != 0]
        if failed:
            raise SystemExit(f"native shards {failed} failed, see {workroot}/shard<i>.log")
    finally:
        for service in services:
            service.stop()
    merged = workroot / "native_merged"
    run([sys.executable, REPO / "tools/merge_native.py", merged,
         *[workroot / f"shard{i}/engine/runs/native_shard" for i in range(len(shards))]])
    return merged


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--images", required=True, type=Path, help="directory of page images (.png/.jpg/.jpeg)")
    parser.add_argument("--model", required=True, type=Path, help="Sangfor-OCR checkpoint directory")
    parser.add_argument("--out", required=True, type=Path, help="output directory (Markdown per page)")
    parser.add_argument("--gpu", default="0",
                        help="GPU index for the model service, or a comma-separated list to split native parsing")
    parser.add_argument("--server-url", default=None,
                        help="use running model services instead of starting one (comma-separated URLs)")
    parser.add_argument("--gpu-memory-utilization", default="0.7",
                        help='fraction of GPU memory for the model service, or "auto:<MiB>" on a GPU shared with '
                             'other processes (e.g. auto:30000)')
    parser.add_argument("--gpu-access", choices=["toolkit", "device"], default="toolkit",
                        help="toolkit: docker --gpus (NVIDIA Container Toolkit); device: pass /dev/nvidia* "
                             "through directly, for hosts where the toolkit cannot be used (also mount the "
                             "host driver libraries with --docker-arg, see README)")
    parser.add_argument("--engine-image", default=ENGINE_IMAGE)
    parser.add_argument("--vllm-image", default=VLLM_IMAGE)
    parser.add_argument("--verify-omnidocbench", action="store_true",
                        help="check that --images is exactly the OmniDocBench v1.6 release image set")
    parser.add_argument("--keep-service", action="store_true", help="leave started model services running")
    parser.add_argument("--workdir", type=Path, default=REPO / "work",
                        help="per-run working copies of the engine and intermediate outputs")
    parser.add_argument("--resume-native", type=Path,
                        help="native output directory of an earlier run on the same images to resume from")
    parser.add_argument("--docker-arg", action="append", default=[],
                        help="extra argument for the model service containers (repeatable), "
                             "e.g. a host-specific driver library mount")
    args = parser.parse_args()

    images, model, out = args.images.resolve(), args.model.resolve(), args.out.resolve()
    assert (model / "model.safetensors").is_file(), "model directory must contain model.safetensors"
    if args.verify_omnidocbench:
        verify_omnidocbench(images)
    pages = build_manifest(images)
    out.mkdir(parents=True, exist_ok=True)

    run_id = "p2t10_" + dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d_%H%M%S")
    workroot = (args.workdir / run_id).resolve()
    if args.server_url:
        services = [Service(args, f"external-{i}", url=u.strip()) for i, u in enumerate(args.server_url.split(","))]
    else:
        services = [Service(args, f"p2t10-vllm-{run_id.replace('_', '-')}-{i}", gpu=g.strip())
                    for i, g in enumerate(args.gpu.split(","))]

    # Every run starts from a pristine copy of the engine: no outputs of other runs exist in it.
    engine = workroot / "engine"
    shutil.copytree(ENGINE, engine, symlinks=True)
    # Install this input's page list, then bring every recorded hash up to date for this input and this
    # processing image (library files of a locally rebuilt image may differ in patch releases).
    (engine / PAGES.relative_to(ENGINE)).write_bytes(manifest_bytes(pages))
    run(["docker", "run", "--rm", "--network", "none", "-v", f"{engine}:/opt/p2t10/engine",
         "-v", f"{model}:/opt/p2t10/model:ro", "-v", f"{ENGINE}:/opt/p2t10/stage:ro",
         "-v", f"{REPO / 'tools'}:/opt/p2t10/tools:ro", args.engine_image,
         "python", "/opt/p2t10/tools/refreeze.py", "/opt/p2t10/engine", "/opt/p2t10/stage"])

    started = time.time()
    native = args.resume_native.resolve() if args.resume_native else None
    if native is None and len(services) > 1:
        native = sharded_native(args, services, pages, engine, model, images, workroot)
    main_service = services[0]
    try:
        main_service.start(engine, model)
        mounts = ["-v", f"{out}:/opt/p2t10/output"]
        command = ["python", "-B", "/opt/p2t10/engine/p2t10_run.py", "--run-id", run_id,
                   "--container", main_service.name]
        if native is not None:
            mounts += ["-v", f"{native}:/opt/p2t10/resume_native:ro"]
            command += ["--native-input", "/opt/p2t10/resume_native"]
        name = f"{run_id}-proc"
        cmd = processing(args, main_service, name, engine, model, images, mounts, command)
        if run_watched([(cmd, name, main_service, None)])[0] != 0:
            raise SystemExit("processing failed, see the output above")
        summary = json.loads((out / "run_summary.json").read_text())
        print(json.dumps(dict(pages=len(pages), predictions=str(out / "markdown"), run_id=run_id,
                              workdir=str(workroot), native_shards=len(services) if not args.resume_native else 0,
                              extra_requests=summary.get("extra_requests"),
                              wall_minutes=round((time.time() - started) / 60, 1)), indent=2))
    finally:
        main_service.stop()


if __name__ == "__main__":
    sys.exit(main())
