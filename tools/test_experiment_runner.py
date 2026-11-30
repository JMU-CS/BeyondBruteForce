#!/usr/bin/env python3
"""v18 runner regression tests; no student implementation required."""
import argparse
import unittest
from unittest.mock import patch
import run_experiments as runner


def args(**kw):
    return argparse.Namespace(**dict(dict(repeats=None,seed=None,repeat_exact=False,time_budget=None,jobs=1),**kw))


class RunnerTests(unittest.TestCase):
    def test_manifest_defaults(self):
        item={'seeds':[11,29,47],'repeats':2}
        self.assertEqual(runner.trials_for(item,'heuristic1',args()),[(11,1),(11,2),(29,1),(29,2),(47,1),(47,2)])
        self.assertEqual(runner.trials_for(item,'improved',args()),[(None,1),(None,2)])

    def test_repeats(self):
        item={'seeds':[11,29,47]}
        actual=runner.trials_for(item,'heuristic1',args(repeats=5))
        self.assertEqual(actual,[(11,1),(29,2),(47,3),(48,4),(49,5)])
        self.assertEqual(actual,runner.trials_for(item,'heuristic2',args(repeats=5)))
        self.assertEqual(runner.trials_for(item,'heuristic1',args(repeats=2,seed=100)),[(100,1),(101,2)])
        self.assertEqual(runner.trials_for(item,'exhaustive',args(repeats=5)),[(None,1)])
        self.assertEqual(len(runner.trials_for(item,'exhaustive',args(repeats=5,repeat_exact=True))),5)

    def test_frontier_retirement(self):
        item={'frontier_group':'f','stop_after_timeout':True}
        chain=[(i,item,{},None,'improved',None,1,1) for i in range(3)]
        with patch.object(runner,'solve_trial',side_effect=[{'status':'OK'},{'status':'TIMEOUT'}]) as solve:
            rows=runner.execute_chain('minimum_vertex_cover',chain,args(),'minimize')
            self.assertEqual(len(rows),2); self.assertEqual(solve.call_count,2)

    def test_heuristic_timeout_does_not_retire(self):
        item={'frontier_group':'f','stop_after_timeout':True}
        chain=[(0,item,{},None,'heuristic1',i,i+1,1) for i in range(3)]
        with patch.object(runner,'solve_trial',side_effect=[{'status':'TIMEOUT'},{'status':'OK'},{'status':'OK'}]) as solve:
            rows=runner.execute_chain('minimum_vertex_cover',chain,args(),'minimize')
            self.assertEqual(len(rows),3); self.assertEqual(solve.call_count,3)

    def test_worker_timeout(self):
        import subprocess
        with patch.object(runner.subprocess,'run',side_effect=subprocess.TimeoutExpired('worker',1)) as run:
            self.assertEqual(runner.run_worker('mvc','input','solver',1,'heuristic1',11,.5)['status'],'TIMEOUT')
            self.assertIn('--time-budget',run.call_args.args[0])


if __name__=='__main__': unittest.main()
