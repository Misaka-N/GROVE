"""Run with the benchmark's host Python; never mounted into research containers."""
import json
import sys
from pathlib import Path


def score(p):
    import numpy as np
    import pandas as pd
    from scipy.stats import spearmanr
    from sklearn.metrics import mean_absolute_error,roc_auc_score,average_precision_score,mean_squared_error
    public=Path(p['public'])
    task=p['task']; metric=task['metric']['name']; values=[]; predictions=[]; copies=0
    mode=p['mode']
    if 'Y' in pd.read_parquet(public/'test.parquet').columns: raise ValueError('Public test contains labels')
    if mode=='inspect':
        for seed in range(1,6):
            for part in ('train','valid'):
                data=pd.read_parquet(public/'splits'/f'seed_{seed}'/f'{part}.parquet')
                if not {'Sample_ID','Y'}<=set(data.columns) or data.Sample_ID.isna().any() or data.Sample_ID.duplicated().any():
                    raise ValueError('Invalid public split schema')
        return {'public_data_verified':True}
    output=Path(p['output'])
    for seed in range(1,6):
        reference=pd.read_parquet(public/'splits'/f'seed_{seed}'/'valid.parquet' if mode=='validation' else public/'test.parquet')
        prediction=pd.read_parquet(output/('validation_predictions' if mode=='validation' else 'predictions')/f'seed_{seed}.parquet')
        if set(prediction.columns)!={'Sample_ID','Y'} or prediction.Sample_ID.isna().any() or prediction.Sample_ID.duplicated().any(): raise ValueError('Invalid prediction columns/IDs')
        if len(prediction)!=len(reference) or set(prediction.Sample_ID)!=set(reference.Sample_ID): raise ValueError('Prediction ID mismatch')
        pred=prediction.set_index('Sample_ID').loc[reference.Sample_ID,'Y'].to_numpy(dtype=float)
        if not np.isfinite(pred).all(): raise ValueError('Nonfinite predictions')
        if (task.get('task_type')=='classification' or metric in ('roc-auc','pr-auc')) and ((pred<0)|(pred>1)).any(): raise ValueError('Invalid probabilities')
        predictions.append(pred)
        if mode=='validation':
            y=reference.Y.to_numpy(dtype=float); copies+=int(np.array_equal(y,pred))
            functions={'mae':mean_absolute_error,'roc-auc':roc_auc_score,'roc_auc':roc_auc_score,
                       'pr-auc':average_precision_score,'pr_auc':average_precision_score,
                       'spearman':lambda a,b:spearmanr(a,b).statistic,
                       'rmse':lambda a,b:mean_squared_error(a,b)**.5}
            values.append(float(functions[metric.lower()](y,pred)))
    if mode=='test':
        from tdc.benchmark_group import admet_group
        group=admet_group(path=p['benchmark_data_root'])
        official=group.evaluate_many([{task['source']['benchmark']:x} for x in predictions])
        return {'official':official}
    if copies==5: raise ValueError('All five predictions equal labels exactly; inspect implementation')
    if not np.isfinite(values).all(): raise ValueError('Nonfinite metric')
    return {'score':float(np.mean(values)),'std':float(np.std(values)),'per_seed':values,'metric':metric,'direction':task['metric']['direction']}


if __name__=='__main__':
    # Direct script execution must not resolve our sibling tdc.py as the PyTDC package.
    sys.path=[p for p in sys.path if Path(p).resolve()!=Path(__file__).resolve().parent]
    Path(sys.argv[2]).write_text(json.dumps(score(json.loads(Path(sys.argv[1]).read_text())),allow_nan=False))
