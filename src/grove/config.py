"""Frozen configuration: numerical settings are profiles, not algorithm constants."""
import copy
import math
import os
import warnings
from pathlib import Path
import yaml

DEFAULTS = {
    'benchmark': 'naturebench', 'task': '',
    'env': {'apptainer': 'apptainer', 'image': '', 'node_root': '', 'pi_modules': '',
            'python': '/env/venv/bin/python', 'benchmark_opts': {}},
    'model': {'base_url': 'https://api.example.com/v1', 'api_key_env': 'LLM_API_KEY',
              'api_style': 'openai-responses', 'thinking_format': 'openai',
              'name': 'your-model-name', 'thinking': 'high',
              'context_window': 128000, 'max_tokens': 65536},
    'resources': {'enable_gpu': True, 'explore_workers': 6, 'screen_workers': 4,
                   'screen_cpus_per_worker': 12, 'collab_workers': 4,
                   'collab_cpus_per_worker': 12, 'eval_workers': 2},
    'budget': {'total_research_seconds': 14400, 'explore_seconds': 1800,
               'audit_timeout_seconds': 600, 'recombine_reserve_seconds': 480,
               'screen_max_seconds': 9000, 'collab_seconds': 3600,
               'step_timeout_seconds': 1800, 'min_effective_step_seconds': 600,
               'select_timeout_seconds': 300, 'eval_timeout_seconds': 2700,
               'judge_timeout_seconds': 600, 'proposal_timeout_seconds': 300,
               'pause_ack_timeout_seconds': 15, 'max_screen_success_per_step': 1},
    'strategy': {'dimensions': 'auto', 'min_dimensions': 2, 'max_dimensions': 3,
                 'rollout_mode': 'sequential', 'rollouts_per_dimension': 2,
                 'steps_per_rollout': 4, 'groups': 3, 'methods_per_group': 4,
                 'group_keep': 2, 'final_keep': 4, 'replenish_enabled': True,
                 'replenish_intra_max': 2, 'replenish_intra_keep': 1,
                 'replenish_inter_max': 2, 'lineage_mode': 'soft',
                 'verify_screening_best_at_collab_start': False},
}


def merge(base, updates):
    result = copy.deepcopy(base)
    for key, value in updates.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = merge(result[key], value)
        else: result[key] = value
    return result


def load(path):
    config = merge(DEFAULTS, yaml.safe_load(Path(path).read_text()) or {})
    validate(config)
    return config


def validate(c):
    r, b, s, m = c['resources'], c['budget'], c['strategy'], c['model']
    for key in ('base_url', 'api_key_env', 'api_style', 'name'):
        if not isinstance(m.get(key), str) or not m[key].strip():
            raise ValueError('Invalid model setting: '+key)
    if type(b['max_screen_success_per_step']) is not int or b['max_screen_success_per_step'] < 1:
        raise ValueError('max_screen_success_per_step must be a positive integer')
    for key, value in b.items():
        if not isinstance(value, (float, int)) or not math.isfinite(value) or value <= 0:
            raise ValueError('Invalid positive budget: '+key)
    for key in ('explore_workers', 'screen_workers', 'collab_workers', 'eval_workers',
                'screen_cpus_per_worker', 'collab_cpus_per_worker'):
        if type(r[key]) is not int or r[key] < 1: raise ValueError('Invalid resource: '+key)
    for key in ('groups', 'methods_per_group', 'group_keep', 'final_keep',
                'rollouts_per_dimension', 'steps_per_rollout', 'min_dimensions', 'max_dimensions'):
        if type(s[key]) is not int or s[key] < 1: raise ValueError('Invalid strategy: '+key)
    if not (s['group_keep'] < s['methods_per_group'] and
            s['groups']*s['group_keep'] > s['final_keep']):
        raise ValueError('Both screening stages need a meaningful selection quota')
    if s['final_keep'] != r['collab_workers']: raise ValueError('Finalists must match collaboration workers')
    if s['rollout_mode'] not in ('sequential', 'single_turn'): raise ValueError('Unknown rollout mode')
    if s['lineage_mode'] not in ('strict', 'soft'): raise ValueError('Unknown lineage mode')
    if not isinstance(s.get('verify_screening_best_at_collab_start', False), bool):
        raise ValueError('verify_screening_best_at_collab_start must be boolean')
    if s['min_dimensions'] > s['max_dimensions']: raise ValueError('Dimension bounds inverted')
    if b['audit_timeout_seconds']+b['recombine_reserve_seconds'] >= b['explore_seconds']:
        raise ValueError('Audit and recombination leave no rollout time')
    first = math.ceil(s['groups']*s['methods_per_group']/r['screen_workers'])*b['step_timeout_seconds']
    if first+2*b['select_timeout_seconds'] > b['screen_max_seconds']:
        raise ValueError('First round and two selection boundaries exceed screening budget')
    if first+2*b['select_timeout_seconds']+b['min_effective_step_seconds'] > b['screen_max_seconds']:
        warnings.warn('Profile leaves no guaranteed minimum repair window', stacklevel=2)
    if b['explore_seconds']+b['screen_max_seconds']+b['collab_seconds'] > b['total_research_seconds']:
        warnings.warn('Stage caps exceed total budget; actual deadlines will be clipped', stacklevel=2)


def cpu_slots(config, phase):
    available = sorted(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else list(range(os.cpu_count() or 1))
    r = config['resources']
    count, width = r[phase+'_workers'], r[phase+'_cpus_per_worker']
    if count*width > len(available): raise ValueError(f'{phase} requests {count*width} CPUs; only {len(available)} available')
    return [available[i*width:(i+1)*width] for i in range(count)]
