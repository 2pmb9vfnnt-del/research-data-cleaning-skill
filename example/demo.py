"""Synthetic example ONLY; run from any cwd with one new output directory."""
from pathlib import Path
import json, sys, subprocess

here=Path(__file__).resolve().parent
root=Path(sys.argv[1]).resolve()
root.mkdir(parents=True)
case=here/'case.json'
case_id=json.loads(case.read_bytes())['case_id']

def call(script,*args):
    subprocess.run([sys.executable,here.parent/script,*args],check=True)

call('ledger.py',here/'source.csv',here/'plan.json',root/'batch')
call('ledger.py','check',root/'batch')
q=json.loads((root/'batch/quality.json').read_bytes())
draft=dict(case_id=case_id,cleaned='batch/clean.csv',audit='batch/audit.jsonl',quality='batch/quality.json',
           rows=q['overall']['output'],status=q['status'],uncertainty=q['overall']['review_ids'],
           sources=['batch/source.bin','batch/plan.json','order.md'],evidence='batch/run.json')
(root/'order.md').write_bytes((here/'order.md').read_bytes())
(root/'draft.json').write_text(json.dumps(draft),encoding='utf8')
call('result.py',case,root/'draft.json',root)
