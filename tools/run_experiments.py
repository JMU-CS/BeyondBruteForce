#!/usr/bin/env python3
"""Run course-provided Beyond Brute Force benchmark suites.

Students run this tool; they do not edit it. Results are written to experiments/results/.
"""
from __future__ import annotations
import argparse, csv, hashlib, json, math, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from collections import defaultdict
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from course.problems import canonical_problem_id
WORKER=ROOT/'tools/experiment_framework/worker.py'


def assigned_problem():
    p=ROOT/'project.json'
    if not p.exists(): return None
    try: return json.loads(p.read_text()).get('assigned_problem') or None
    except Exception: return None


def team_size():
    p = ROOT / 'project.json'
    if not p.exists():
        return None
    try:
        members = json.loads(p.read_text()).get('team_members')
    except Exception:
        return None
    return len(members) if isinstance(members, list) else None


def algorithms_for_item(suite, item):
    """Return algorithms for one benchmark item.

    Three-person teams are required to compare heuristic2 in the Final Project.
    The course manifests name heuristic1 as the baseline heuristic; the runner
    automatically adds heuristic2 to the three required heuristic-analysis suites
    for a three-person team.
    """
    algorithms = list(item.get('algorithms', ['heuristic1']))
    final_heuristic_suites = {'quality_known', 'heuristic_scale', 'structure', 'challenge_open'}
    if (
        team_size() == 3
        and suite in final_heuristic_suites
        and 'heuristic1' in algorithms
        and 'heuristic2' not in algorithms
    ):
        algorithms.append('heuristic2')
    return algorithms


def run_worker(problem,instance,mode,timeout,algorithm=None,seed=None,time_budget=None):
    cmd=[sys.executable,str(WORKER),'--repo-root',str(ROOT),'--problem',problem,'--instance',str(instance),'--mode',mode]
    if algorithm: cmd += ['--algorithm',algorithm]
    if seed is not None: cmd += ['--seed',str(seed)]
    if time_budget is not None: cmd += ['--time-budget',str(time_budget)]
    start=time.perf_counter()
    try:
        cp=subprocess.run(cmd,text=True,capture_output=True,timeout=timeout)
    except subprocess.TimeoutExpired:
        return {'status':'TIMEOUT','wall_time':time.perf_counter()-start}
    lines=[x for x in cp.stdout.splitlines() if x.strip()]
    if not lines: return {'status':'ERROR','error':cp.stderr.strip() or 'worker produced no JSON','wall_time':time.perf_counter()-start}
    try: data=json.loads(lines[-1])
    except Exception: return {'status':'ERROR','error':'worker output was not valid JSON','raw_stdout':cp.stdout[-1000:],'wall_time':time.perf_counter()-start}
    data['wall_time_parent']=time.perf_counter()-start
    return data


def sha256(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        for chunk in iter(lambda:f.read(1<<20),b''): h.update(chunk)
    return h.hexdigest()


def instance_edge_count(item, instance: Path):
    """Use the installed graph header when normalization changes SNAP m."""
    if item.get('m') is not None:
        return item['m']
    if item.get('source_m') is None or not instance.is_file():
        return None
    with instance.open('r', encoding='utf-8') as handle:
        fields = handle.readline().split()
    if len(fields) != 2 or int(fields[0]) != int(item['n']):
        raise ValueError(f'invalid normalized graph header: {instance}')
    return int(fields[1])


def reference_for(item):
    if item.get('known_optimum') is not None:
        return 'optimal', item['known_optimum']
    if item.get('best_known') is not None:
        return 'best_known', item['best_known']
    return 'unknown', None


def gap_percent(objective, reference, objective_kind):
    if objective is None or reference in (None,0): return None
    if objective_kind == 'minimize':
        return 100.0*(objective-reference)/reference
    return 100.0*(reference-objective)/reference


def provenance_fields(item):
    """Flatten manifest provenance for CSV/JSON experiment output."""
    source=item.get('source')
    if isinstance(source,dict):
        collection=source.get('collection')
        instance=source.get('instance')
        url=source.get('url')
        citation=source.get('citation')
    else:
        collection=source
        instance=item.get('source_instance')
        url=item.get('source_url')
        citation=item.get('source_citation')
    return {
        'origin':item.get('origin'),
        'source':collection,
        'source_instance':instance,
        'source_url':url,
        'source_citation':citation,
        'reference_json':json.dumps(item.get('reference') or {},sort_keys=True),
    }


def positive_int(value):
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError('must be a positive integer')
    return n


def positive_float(value):
    n = float(value)
    if not math.isfinite(n) or n <= 0:
        raise argparse.ArgumentTypeError('must be a finite positive number')
    return n


def display_path(path):
    try: return str(path.relative_to(ROOT))
    except ValueError: return str(path)


def trials_for(item, alg, args):
    """Preserve v17 manifest schedules unless explicitly overridden."""
    heuristic = alg.startswith('heuristic')
    if heuristic and (args.repeats is not None or args.seed is not None):
        seeds = list(item.get('seeds') or [None])
        count = args.repeats or len(seeds)*max(1,int(item.get('repeats',1)))
        if args.seed is not None:
            chosen=list(range(args.seed,args.seed+count))
        else:
            chosen=list(dict.fromkeys(s for s in seeds if s is not None))[:count]
            next_seed=max(chosen,default=-1)+1
            while len(chosen)<count:
                chosen.append(next_seed); next_seed+=1
        return [(seed,i+1) for i,seed in enumerate(chosen)]
    seeds = item.get('seeds',[None]) if heuristic else [None]
    repeats = max(1,int(item.get('repeats',1)))
    if not heuristic and args.repeat_exact and args.repeats is not None:
        repeats = args.repeats
    return [(seed, repeat) for seed in seeds for repeat in range(1,repeats+1)]


def make_row(problem, suite, item, instance, measured_m, digest, manifest):
    ref_kind, ref_value = reference_for(item)
    return {
        'problem':problem,'suite':suite,'instance_id':item['id'],
        'instance_file':display_path(instance),'instance_sha256':digest,
        'n':item.get('n'),'m':measured_m,'structure_name':item.get('structure_name'),
        'structure_value':item.get('structure_value'),'algorithm':None,'seed':None,
        'repeat':None,'status':None,'valid':None,'objective':None,
        'known_optimum':item.get('known_optimum'),'best_known':item.get('best_known'),
        'published_lower_bound':item.get('published_lower_bound'),
        'reference_kind':ref_kind,'reference_value':ref_value,'gap_percent_to_reference':None,
        'bound_kind':manifest.get('bound_kind'),'bound_value':None,
        'bound_valid_when_opt_known':None,'wall_time':None,'student_time':None,
        'statistics_json':'{}','message':'',**provenance_fields(item),
        'time_budget':None,'timeout':None,'jobs':None,
    }


def prepare_item(problem, suite, item, manifest_path, manifest, args):
    instance=(manifest_path.parent/item['file']).resolve()
    if not instance.exists():
        if not item.get('optional_external'):
            raise FileNotFoundError(f'required benchmark instance is missing: {instance}')
        row=make_row(problem,suite,item,instance,item.get('m'),None,manifest)
        row.update(status='MISSING',message='optional external benchmark is not installed',jobs=args.jobs)
        return row, instance, None
    row=make_row(problem,suite,item,instance,instance_edge_count(item,instance),sha256(instance),manifest)
    timeout = args.timeout if args.timeout is not None else float(item.get('timeout',10))*(args.timeout_scale or 1)
    # Without an explicit hard timeout, reserve time for reading/validation.
    heuristic_timeout = timeout
    if args.time_budget is not None and args.timeout is None and args.timeout_scale is None:
        heuristic_timeout = max(timeout, args.time_budget + max(2, 0.1*args.time_budget))
    algorithms = algorithms_for_item(suite,item)
    if args.algorithm:
        algorithms=[alg for alg in algorithms if alg in args.algorithm]
    if args.time_budget is not None and any(alg.startswith('heuristic') for alg in algorithms) and heuristic_timeout <= args.time_budget:
        raise ValueError(f"{item['id']}: hard timeout must exceed --time-budget")
    if bool(item.get('evaluate_bound',suite!='readiness')) and row['bound_kind']:
        b=run_worker(problem,instance,'bound',timeout=max(2,timeout))
        bound=b.get('bound_value') if b.get('status')=='OK' else None
        row['bound_value']=bound
        if row['known_optimum'] is not None and bound is not None:
            row['bound_valid_when_opt_known']=(bound<=row['known_optimum']) if row['bound_kind']=='lower' else (bound>=row['known_optimum'])
    return row,instance,(timeout,heuristic_timeout,algorithms)


def solve_trial(problem, base, instance, alg, seed, repeat, timeout, args, objective_kind):
    budget=args.time_budget if alg.startswith('heuristic') else None
    r=run_worker(problem,instance,'solver',timeout,algorithm=alg,seed=seed,time_budget=budget)
    stats=r.get('statistics') or {}
    row=dict(base,algorithm=alg,seed=seed,repeat=repeat,status=r.get('status'),valid=r.get('valid'),
             objective=r.get('objective'),gap_percent_to_reference=gap_percent(r.get('objective'),base['reference_value'],objective_kind),
             wall_time=r.get('wall_time_parent',r.get('wall_time')),
             student_time=stats.get('time') if isinstance(stats,dict) else None,
             statistics_json=json.dumps(stats,sort_keys=True),message=r.get('validation_message') or r.get('error') or '',
             time_budget=budget,timeout=timeout,jobs=args.jobs)
    return row


def execute_chain(problem, chain, args, objective_kind):
    """Exact frontier chains retain manifest ordering and timeout retirement."""
    rows=[]; retired=False; last_item=None; timed_out=False
    for index,item,base,instance,alg,seed,repeat,timeout in chain:
        if index != last_item:
            timed_out=False; last_item=index
        if retired or timed_out:
            continue
        row=solve_trial(problem,base,instance,alg,seed,repeat,timeout,args,objective_kind)
        rows.append(((index,alg,seed,repeat),row))
        if row['status']=='TIMEOUT' and not alg.startswith('heuristic'):
            timed_out=True
            if item.get('frontier_group') and item.get('stop_after_timeout',False):
                retired=True
    return rows


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--suite',help='benchmark suite name')
    ap.add_argument('--all',action='store_true')
    ap.add_argument('--problem',help='override project.json assigned_problem')
    ap.add_argument('--list-suites',action='store_true')
    ap.add_argument('--output-dir',help='default: experiments/results; filtered/custom runs use experiments/exploratory')
    ap.add_argument('--manifest',help='use an alternate benchmark manifest')
    timeout_group=ap.add_mutually_exclusive_group()
    timeout_group.add_argument('--timeout',type=positive_float,help='override every manifest hard timeout')
    timeout_group.add_argument('--timeout-scale',type=positive_float,help='multiply each manifest hard timeout')
    ap.add_argument('--repeats',type=positive_int,help='total trials per heuristic per instance (distinct seeds)')
    ap.add_argument('--repeat-exact',action='store_true',help='also apply --repeats to exact solvers')
    ap.add_argument('--seed',type=int,help='base seed for the reproducible trial schedule')
    ap.add_argument('--time-budget',type=positive_float,help='soft heuristic budget in seconds, passed as args.time_budget')
    ap.add_argument('--jobs',type=positive_int,default=1,help='maximum simultaneous worker processes')
    ap.add_argument('--algorithm',action='append',choices=['exhaustive','improved','heuristic1','heuristic2'],help='filter to a manifest algorithm; repeat to select multiple')
    ap.add_argument('--instance',action='append',help='filter by exact instance ID; repeat to select multiple')
    a=ap.parse_args(); problem=a.problem or assigned_problem()
    if problem: problem=canonical_problem_id(problem)
    if not problem: ap.error('no problem selected; set assigned_problem in project.json or pass --problem')
    manifest_path=(ROOT/a.manifest).resolve() if a.manifest else ROOT/'benchmarks'/problem/'manifest.json'
    if not manifest_path.exists(): ap.error(f'no benchmark manifest for {problem}: {manifest_path}')
    manifest=json.loads(manifest_path.read_text()); suites=manifest['suites']
    if manifest.get('problem') and canonical_problem_id(manifest['problem'])!=problem:
        ap.error('manifest problem does not match selected problem')
    if a.list_suites:
        print('\n'.join(suites)); return 0
    selected=list(suites) if a.all else [a.suite or 'readiness']
    bad=[s for s in selected if s not in suites]
    if bad: ap.error(f'unknown suite(s): {bad}; available: {list(suites)}')
    if a.repeat_exact and a.repeats is None: ap.error('--repeat-exact requires --repeats')
    if a.instance:
        missing=set(a.instance)-{item['id'] for suite in selected for item in suites[suite]}
        if missing: ap.error(f'unknown instance(s): {sorted(missing)}')
    exploratory=bool(a.algorithm or a.instance or a.manifest)
    outdir=(ROOT/(a.output_dir or ('experiments/exploratory' if exploratory else 'experiments/results'))).resolve()
    if exploratory and outdir == (ROOT/'experiments/results').resolve():
        ap.error('filtered/custom runs may not overwrite official experiments/results')
    outdir.mkdir(parents=True,exist_ok=True)
    objective_kind=manifest.get('objective','minimize')
    print(f'Problem: {problem}; workers: {a.jobs}',flush=True)
    stamp=datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    with ThreadPoolExecutor(max_workers=a.jobs) as pool:
        for suite in selected:
            print(f'\n== {suite} ==',flush=True)
            items=[item for item in suites[suite] if not a.instance or item['id'] in a.instance]
            if a.algorithm:
                items=[item for item in items if set(a.algorithm).intersection(algorithms_for_item(suite,item))]
            if not items:
                print('No matching items; no result files written.',flush=True); continue
            # Validate explicit budgets before starting subprocesses.
            if a.time_budget is not None and (a.timeout is not None or a.timeout_scale is not None):
                for item in items:
                    hard=a.timeout if a.timeout is not None else float(item.get('timeout',10))*a.timeout_scale
                    algs=algorithms_for_item(suite,item)
                    if a.algorithm: algs=[x for x in algs if x in a.algorithm]
                    if any(x.startswith('heuristic') for x in algs) and hard <= a.time_budget:
                        ap.error(f"{item['id']}: hard timeout must exceed --time-budget")
            journal=outdir/f'{suite}-{stamp}.partial.jsonl'
            results=[]; chains=defaultdict(list)
            # Bounds are computed once per instance, before independent solver trials.
            prepared=pool.map(lambda item: prepare_item(problem,suite,item,manifest_path,manifest,a),items)
            with journal.open('x',encoding='utf-8') as log:
                def record(key,row):
                    results.append((key,row)); log.write(json.dumps(row)+'\n'); log.flush()
                    status='INVALID' if row['status']=='OK' and row['valid'] is False else row['status']
                    print(f"{len(results):5} {row['instance_id']:28} {str(row['algorithm']):10} seed={str(row['seed']):>4} rep={str(row['repeat']):>3} {status:7} obj={str(row['objective']):>10}",flush=True)
                for index,(item,(base,instance,config)) in enumerate(zip(items,prepared)):
                    if config is None:
                        record((index,'',None,0),base); continue
                    timeout,h_timeout,algorithms=config
                    for alg in algorithms:
                        heuristic=alg.startswith('heuristic')
                        for seed,repeat in trials_for(item,alg,a):
                            # One job per heuristic trial; exact repeats and ordered
                            # frontier families share a chain, independent chains overlap.
                            group=item.get('frontier_group')
                            key=('trial',index,alg,seed,repeat) if heuristic else ('exact',group or ('item',index),alg)
                            chains[key].append((index,item,base,instance,alg,seed,repeat,h_timeout if heuristic else timeout))
                futures=[pool.submit(execute_chain,problem,chain,a,objective_kind) for chain in chains.values()]
                for future in as_completed(futures):
                    for key,row in future.result(): record(key,row)
            # Consistent manifest order independent of worker completion order.
            results.sort(key=lambda pair:(pair[0][0],pair[0][1],pair[0][2] is not None,pair[0][2] or 0,pair[0][3]))
            rows=[row for _,row in results]
            payload={'manifest':display_path(manifest_path),'suite':suite,'rows':rows,
                     'run_config':{'jobs':a.jobs,'repeats':a.repeats,'repeat_exact':a.repeat_exact,'seed':a.seed,'time_budget':a.time_budget,'timeout':a.timeout,'timeout_scale':a.timeout_scale,'algorithm':a.algorithm,'instance':a.instance}}
            json_text=json.dumps(payload,indent=2)+'\n'
            for path in (outdir/f'{suite}-{stamp}.json',outdir/f'{suite}.json'):
                tmp=path.with_suffix('.json.tmp'); tmp.write_text(json_text,encoding='utf-8'); tmp.replace(path)
            fields=list(rows[0]) if rows else []
            for path in (outdir/f'{suite}-{stamp}.csv',outdir/f'{suite}.csv'):
                tmp=path.with_suffix('.csv.tmp')
                with tmp.open('w',newline='',encoding='utf-8') as f:
                    w=csv.DictWriter(f,fieldnames=fields)
                    if fields: w.writeheader(); w.writerows(rows)
                tmp.replace(path)
            journal.unlink()
            print(f'Wrote {display_path(outdir/f"{suite}.json")} and CSV (timestamped copies retained).',flush=True)
    return 0
if __name__=='__main__': raise SystemExit(main())
