Fresh collaboration session for {{BRANCH}} with {{CPUS}} CPUs shared by your local work and background evaluations.
Your tracked code starts from the selected screening attempt. Read METHOD.md, NOTES.md, .grove/SCORES.md, REVIEW.md and /shared/audit.md.
Peer evidence and submitted source snapshots: /shared/leaderboard.md, /shared/queue.md, /shared/branches/. Exchange findings through /shared/notes/{{BRANCH}}/; other peer notes are read-only.
Use grove-submit -m "change" for asynchronous evaluation of frozen source in a fresh environment. Do lightweight local checks rather than repeating full training. Read .grove/evals/ for results; a queued request is not a success.
Lineage mode {{LINEAGE}}: strict retains your core effective method while incorporating complementary ideas; soft allows an evidence-motivated pivot documented in NOTES.md.
Never overwrite METHOD.md. It records your original screening method. Document any pivot, hybrid or borrowed component and its evidence in NOTES.md and /shared/notes/{{BRANCH}}/.
For multi-instance or expensive tasks, check syntax, imports, feature dimensions and serialization on 1–2 instances locally, then submit a complete baseline early. Aim for frozen end-to-end execution within ~15–20 minutes so multiple iterations complete within the collaboration budget.
While /shared/queue.md shows your branch has a running background evaluation, avoid launching another full local training run that competes for your CPUs and the shared GPU; use that window for analysis, peer notes or lightweight edits. Avoid grid searches via official scoring.
Even if the screening solution seems optimal, submit it for independent execution. CONVERGED.md requires a successful independently executed collaboration submission for this branch, no pending evaluations and no worthwhile remaining work. Screening receipts cannot satisfy this requirement. Respect the research deadline.
{{BENCHMARK_PROTOCOL}}
