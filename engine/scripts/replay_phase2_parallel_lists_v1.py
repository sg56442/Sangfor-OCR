"""Full-domain, GT-hidden replay of source-supported parallel list ownership."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
from replay_phase2_dot_leader_v2 import GT


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--source', required=True)
    ap.add_argument('--pages', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--hidden', action='store_true')
    a = ap.parse_args()
    if not a.hidden:
        hidden = [p for p in GT if Path(p).exists()]
        shell = 'set -euo pipefail\nn="$1"; shift\nfor ((i=0;i<n;i++)); do mount --bind /dev/null "$1"; test ! -s "$1"; shift; done\nexec "$@"'
        subprocess.run(['unshare', '--net', '--mount', '--propagation', 'private',
                        '/bin/bash', '-c', shell, 'parallel-lists', str(len(hidden)), *hidden,
                        sys.executable, '-B', str(Path(__file__).resolve()),
                        *sys.argv[1:], '--hidden'], check=True, cwd=ROOT,
                       env=dict(os.environ, CUDA_VISIBLE_DEVICES='', PYTHONDONTWRITEBYTECODE='1'))
        return
    assert all(not Path(p).exists() or Path(p).stat().st_size == 0 for p in GT)
    sys.path.insert(0, str(ROOT/'code/research'))
    from parallel_candidate_0032_v2 import process
    from PIL import Image
    source, pages, out = map(lambda p:Path(p).resolve(), [a.source, a.pages, a.out])
    assert source.is_relative_to(ROOT) and pages.is_relative_to(ROOT) and out.is_relative_to(ROOT)
    assert not out.exists()
    manifest = json.loads(pages.read_text())
    ids = {p['id'] for p in manifest}
    assert len(ids) == len(manifest) == len(__import__('json').load(open('/opt/p2t10/engine/code/runtime/runs/native_full1651_gpu5_v2/pages.json')))
    for sub, ext in [('raw','.json'), ('markdown','.md')]:
        assert {p.stem for p in (source/'predictions'/sub).glob('*'+ext)} == ids
        (out/'predictions'/sub).mkdir(parents=True)
    records, start = [], time.monotonic()
    for p in manifest:
        name = p['id']
        rp, mp = source/'predictions/raw'/(name+'.json'), source/'predictions/markdown'/(name+'.md')
        raw, markdown = json.loads(rp.read_text()), mp.read_text()
        with Image.open(p['image']) as image:
            expected, audit = process(image, raw)
        changed = [r for r in audit if r['accepted']]
        for row in changed:
            assert markdown.count(row['before']) == 1
            markdown = markdown.replace(row['before'], row['after'], 1)
        ro, mo = out/'predictions/raw'/rp.name, out/'predictions/markdown'/mp.name
        if changed:
            ro.write_text(json.dumps(expected, ensure_ascii=False, indent=2)+'\n')
            mo.write_text(markdown)
        else:
            assert expected == raw
            os.link(rp, ro)
            os.link(mp, mo)
        records.append(dict(page_evidence_only=name, image=p['image'], image_sha256=sha(p['image']),
                            changes=changed, rejected=[r for r in audit if not r['accepted']],
                            input_raw_sha256=sha(rp), input_markdown_sha256=sha(mp),
                            output_raw_sha256=sha(ro), output_markdown_sha256=sha(mo)))
    receipt = dict(status='COMPLETE_CANDIDATE_NOT_SCORED', source=str(source),
                   pages=len(__import__('json').load(open('/opt/p2t10/engine/code/runtime/runs/native_full1651_gpu5_v2/pages.json'))), changed_pages=sum(bool(r['changes']) for r in records),
                   changed_groups=sum(len(c['groups']) for r in records for c in r['changes']),
                   new_HTTP=0, runtime_GT=False, GT_hidden=True, network_isolated=True,
                   character_recovery=False, wall_seconds=time.monotonic()-start, records=records,
                   source_hashes={str(p):sha(p) for p in [Path(__file__).resolve(), pages,
                       ROOT/'code/research/parallel_candidate_0032_v2.py',
                       ROOT/'code/research/parallel_lists_0032_v3.py',
                       ROOT/'code/research/table_mechanisms.py']})
    (out/'receipt.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2)+'\n')
    print(json.dumps({k:v for k,v in receipt.items() if k not in ['records','source_hashes']}))


if __name__ == '__main__':
    main()
