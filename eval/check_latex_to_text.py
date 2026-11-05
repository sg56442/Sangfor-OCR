"""Check whether OmniDocBench's LaTeX-to-text conversion works in this evaluation environment.

Run from the OmniDocBench repository root, in the same environment (and with the same environment
variables) as the evaluation, e.g.:

    python check_latex_to_text.py

The text metric converts inline LaTeX in text blocks to plain text before computing edit distance
(src/core/preprocess/text_postprocess.py: safe_latex_to_text). Each conversion runs in a
multiprocessing child process started from the page-matching thread pool. If the conversion is
disabled or every child process fails, inline formulas are compared as raw LaTeX and
text_block_Edit_dist rises on pages with inline math.
"""
import concurrent.futures
import multiprocessing
import os
import sys
import time

sys.path.insert(0, os.getcwd())
SAMPLE = r"\( v(0) = C \)"
EXPECTED = "v(0) = C"


def report(name, ok, detail=""):
    print(f"[{'OK' if ok else 'PROBLEM'}] {name}" + (f": {detail}" if detail else ""))
    return ok


def main():
    from src.core.preprocess.text_postprocess import safe_latex_to_text, _latex_to_text_worker

    print("python", sys.version.split()[0], "| start method", multiprocessing.get_start_method(),
          "| cpu_count", os.cpu_count())
    disabled = os.getenv("OMNIDOCBENCH_DISABLE_LATEX_TO_TEXT", "")
    timeout = os.getenv("OMNIDOCBENCH_LATEX_TO_TEXT_TIMEOUT_SEC", "(default 30)")
    results = [
        report("OMNIDOCBENCH_DISABLE_LATEX_TO_TEXT not set",
               disabled.strip().lower() not in {"1", "true", "yes", "on"}, f"value={disabled!r}"),
    ]
    print("OMNIDOCBENCH_LATEX_TO_TEXT_TIMEOUT_SEC =", timeout)

    # Child process + queue, the mechanism used for every conversion.
    try:
        q = multiprocessing.Queue()
        p = multiprocessing.Process(target=_latex_to_text_worker, args=(SAMPLE, q))
        t0 = time.time()
        p.start()
        status, value = q.get(timeout=30)
        p.join(5)
        results.append(report("conversion in a child process", status == "success" and value.strip() == EXPECTED,
                              f"{status} {value!r} in {time.time() - t0:.2f}s"))
    except Exception as exc:  # noqa: BLE001
        results.append(report("conversion in a child process", False, f"{type(exc).__name__}: {exc}"))

    # The evaluation calls it from page-matching threads.
    def in_thread():
        t0 = time.time()
        try:
            return str(safe_latex_to_text(SAMPLE)), time.time() - t0
        except Exception as exc:  # noqa: BLE001
            return f"{type(exc).__name__}: {exc}", time.time() - t0
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        outs = list(pool.map(lambda _: in_thread(), range(8)))
    good = sum(o.strip() == EXPECTED for o, _ in outs)
    evaluation_path_ok = report("safe_latex_to_text, as called by the evaluation (8 calls from worker threads)",
                                good == len(outs), f"{good}/{len(outs)} converted, slowest "
                                f"{max(t for _, t in outs):.2f}s, sample output {outs[0][0]!r}")

    print()
    if evaluation_path_ok:
        print("RESULT: LaTeX-to-text conversion works in this environment.")
    elif not results[0]:
        print("RESULT: conversion is disabled. Unset OMNIDOCBENCH_DISABLE_LATEX_TO_TEXT and re-run the evaluation.")
    else:
        print("RESULT: conversion fails in child processes. Either fix process creation in this environment, "
              "or run the evaluation with OMNIDOCBENCH_LATEX_TO_TEXT_TIMEOUT_SEC=0, which performs the same "
              "conversion in-process (no child process, no timeout).")


if __name__ == "__main__":
    main()
