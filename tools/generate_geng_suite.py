#!/usr/bin/env python3
"""Materialize an optional non-isomorphic graph suite using nauty/geng."""
from __future__ import annotations
import argparse, json, re, shutil, subprocess, sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from course.problems import canonical_problem_id
from course.common.graph6 import decode_graph6


def find_geng():
    for name in ('geng','nauty-geng'):
        p=shutil.which(name)
        if p: return p
    return None


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--n',type=int,required=True); ap.add_argument('--edges',help='geng edge range, e.g. 10:18')
    ap.add_argument('--connected',action='store_true')
    group=ap.add_mutually_exclusive_group()
    group.add_argument('--limit',type=int,default=250,help='maximum graphs (default 250)')
    group.add_argument('--all',action='store_true',help='generate every graph in the selected class (can be very large)')
    ap.add_argument('--problem',default='minimum_vertex_cover'); ap.add_argument('--name',default=None)
    ap.add_argument('--algorithm',action='append',choices=['exhaustive','improved','heuristic1','heuristic2'],help='repeat to select multiple; default heuristic1')
    ap.add_argument('--no-bound',action='store_true',help='skip bound evaluation')
    a=ap.parse_args()
    if a.n<1 or a.limit<1: ap.error('--n and --limit must be positive')
    if a.edges and not re.fullmatch(r'\d+(?::\d+)?',a.edges): ap.error('invalid edge range')
    try: problem=canonical_problem_id(a.problem)
    except ValueError as exc: ap.error(str(exc))
    if problem=='traveling_salesperson': ap.error('geng does not generate weighted TSP instances')
    suite=a.name or f'geng_n{a.n}'
    if not re.fullmatch(r'[A-Za-z0-9_-]+',suite): ap.error('--name must contain only letters, digits, hyphens, underscores')
    exe=find_geng()
    if not exe:
        raise SystemExit('geng not found. Ubuntu: sudo apt install nauty; macOS: build nauty from https://pallini.di.uniroma1.it/ or use brew install nauty.')
    cmd=[exe,'-q'] + (['-c'] if a.connected else []) + [str(a.n)] + ([a.edges] if a.edges else [])
    out=ROOT/'benchmarks'/problem/'external/geng'/suite; inst=out/'instances'
    if out.exists(): ap.error(f'{out} already exists; choose a new --name or remove the old generated suite')
    inst.mkdir(parents=True)
    rows=[]; truncated=False
    try:
        with subprocess.Popen(cmd,stdout=subprocess.PIPE,text=True) as cp:
            try:
                for line in cp.stdout:
                    line=line.strip()
                    if not line: continue
                    if not a.all and len(rows)>=a.limit:
                        truncated=True; cp.terminate(); break
                    graph=decode_graph6(line)
                    if graph.num_vertices!=a.n: raise ValueError('unexpected graph order from geng')
                    i=len(rows); f=inst/f'g{i:06d}.g6'; f.write_text(line+'\n')
                    rows.append({'id':f'{suite}_g{i:06d}','file':f'instances/{f.name}','n':a.n,'m':len(graph.edges),'known_optimum':None,'algorithms':list(dict.fromkeys(a.algorithm or ['heuristic1'])),'timeout':5,'seeds':[11,29,47],'evaluate_bound':not a.no_bound,'structure_name':'nonisomorphic_graph','structure_value':suite})
            finally:
                if cp.poll() is None and sys.exc_info()[0] is not None: cp.terminate()
            if cp.wait()!=0 and not truncated: raise RuntimeError('geng failed')
        if not rows: raise RuntimeError('geng produced no graphs')
        minimize=problem in ('minimum_vertex_cover','minimum_graph_coloring')
        manifest={'schema_version':1,'problem':problem,'objective':'minimize' if minimize else 'maximize','bound_kind':'lower' if minimize else 'upper','suites':{suite:rows},'generated_by':'geng','geng_command':cmd,'exhaustive_generation':not truncated}
        (out/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    except BaseException:
        shutil.rmtree(out); raise
    print(f'Generated {len(rows)} non-isomorphic graphs ({"limited prefix" if truncated else "complete selected class"}).')
    print(f'Run: python tools/run_experiments.py --problem {problem} --manifest {out.relative_to(ROOT)}/manifest.json --suite {suite}')
if __name__=='__main__': main()
