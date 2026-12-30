Select within {{SCOPE}}. Target quota: {{QUOTA}}. Auxiliary shortfall allowed: {{SHORTFALL}}.
All candidates eligible for keep/run while comparison continues: {{CANDIDATES}}.
Unscored / failed candidates (ALLOWED in BOTH keep and run for a feasible repair): {{UNSCORED_CANDIDATES}}.
Host-scored candidates (the ONLY IDs allowed in keep when finalizing immediately with run=[]): {{VALID_CANDIDATES}}.
Only when closing now, keep exactly {{FINAL_COUNT}} host-scored IDs. For zero accepted auxiliary candidates and no more runs, write {"keep":[],"run":[]}.
STAGE_REMAINING = {{STAGE_REMAINING}} research seconds for this decision, execution and later selection. MAX_RUNS = {{MAX_RUNS}}. Use only these two values to assess rerun budget. The call deadline is only for writing this decision.
Read candidates/<id>/METHOD.md, .grove/SCORES.md and NOTES.md; inspect specific code/logs if it could change the decision. Read previous_selection.md, including previously requested and deferred work.
Compare valid historical bests, progress and method diversity. An early failed/unfinished implementation is not evidence of an intrinsically poor method. Request an affordable concrete repair when it could change advancement; avoid repeated uninformative recovery.
First count retained branches with accepted results. If a required group's valid count is below its quota and reruns are possible, include an unscored retained branch with a feasible repair; optimizing only already-scored branches cannot fill the missing slots. Do not treat local predictions or agent-reported metrics as accepted results.
Before dropping any unscored candidate, inspect its .grove/SCORES.md and available NOTES.md, then code or logs if needed. Assess the specific failure, cost of repair and whether it could change advancement, even if scored candidates already fill the quota.
While comparing, keep enough contenders to fill the quota and request runs only for retained branches that need new evidence. Retained but not rerun still participates next time.
Once decided, keep exactly the valid target number and run nobody. If maximum reruns is zero, finish immediately from valid evidence. Only auxiliary groups may keep fewer when valid results are insufficient. Never invent scores or silently revive eliminated branches.
Write decision.json with ONLY keep and run lists. Example with target 2 while still comparing: {"keep":["b001","b002","b003"],"run":["b003"]}.
For each requested run, write reviews/<id>.md: concrete question, required repair and evidence that would change advancement. If no valid decision is possible, explain the shortfall in a note; do not fake a valid list.
Previous structural feedback: {{FEEDBACK}}
{{BENCHMARK_PROTOCOL}}

Accepted scoring is not scientific approval. Inspect suspicious perfect scores and reported leakage paths. Do not advance an implementation whose score depends on answer lookup, target extraction or prohibited data. If affordable, request a compliant replacement implementation and new evaluation; otherwise report that valid evidence is insufficient.
