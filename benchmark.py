"""Reproducible scan vs. B+ tree lookup microbenchmark (temporary database)."""
import argparse
import json
import random
import statistics
import tempfile
import time
from pathlib import Path
from nanodb import Database


def run(n=20000,queries=100):
    rng=random.Random(42)
    keys=[rng.randrange(n) for _ in range(queries)]
    with tempfile.TemporaryDirectory() as tmp, Database(Path(tmp)/'bench') as db:
        db.execute('CREATE TABLE records (k INTEGER, payload TEXT)')
        start=time.perf_counter()
        db.execute('BEGIN')
        for i in range(0,n,2000):
            vals=','.join(f"({j},'row-{j}')" for j in range(i,min(n,i+2000)))
            db.execute('INSERT INTO records VALUES '+vals)
        db.execute('COMMIT'); insert_s=time.perf_counter()-start
        def measure():
            timings=[]
            for k in keys:
                start=time.perf_counter_ns(); result=db.execute(f'SELECT payload FROM records WHERE k={k}'); timings.append((time.perf_counter_ns()-start)/1e6)
                assert result.rows==[(f'row-{k}',)]
            return statistics.median(timings)
        scan=measure(); scan_plan=db.execute('EXPLAIN SELECT payload FROM records WHERE k=1').rows[0]
        start=time.perf_counter(); db.execute('CREATE INDEX ix_k ON records(k)'); index_s=time.perf_counter()-start
        indexed=measure(); index_plan=db.execute('EXPLAIN SELECT payload FROM records WHERE k=1').rows[0]
        return {'rows':n,'queries_per_mode':queries,'seed':42,'insert_and_commit_seconds':round(insert_s,4),'index_creation_seconds':round(index_s,4),'median_scan_ms':round(scan,5),'median_index_ms':round(indexed,5),'median_speedup':round(scan/indexed,2),'scan_candidate_rows':scan_plan[1],'indexed_candidate_rows':index_plan[1]}

if __name__=='__main__':
    p=argparse.ArgumentParser(); p.add_argument('--rows',type=int,default=20000); p.add_argument('--queries',type=int,default=100); a=p.parse_args()
    if a.rows<1 or a.queries<1: p.error('rows and queries must be positive')
    print(json.dumps(run(a.rows,a.queries),indent=2))
