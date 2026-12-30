Implement branch {{BRANCH}}, step {{STEP}}, with {{CPUS}} CPUs.
Read METHOD.md, /shared/audit.md, .grove/SCORES.md, REVIEW.md and NOTES.md when present.
Stay faithful to the assigned mechanism. First obtain a complete runnable solution; subsequent steps address the selector's specific question or a concrete implementation failure.
Run locally, write complete outputs inside this workspace, and submit using grove-submit -m "change" --output-dir DIRECTORY. Screening waits for evaluation. Failed experiments have no new score; reusing an old result is not a new improvement.
Submit the first complete implementation of the assigned mechanism as soon as its required outputs exist, before optional tuning or trying more variants. Reserve time for writing outputs and the submission request; unsubmitted files do not establish a valid result. Check elapsed time before launching another long training command.
This screening step accepts at most {{MAX_SUCCESS}} successful official submission(s). Failed attempts may be fixed and resubmitted. Once successful, record observations in NOTES.md and end promptly. Leave further tuning to a later round or collaboration.
METHOD.md is read-only. Update NOTES.md with failed approaches and implementation limits. Keep all required code/configuration reproducible from public data; runtime weights are not transferred implicitly.
{{BENCHMARK_PROTOCOL}}
