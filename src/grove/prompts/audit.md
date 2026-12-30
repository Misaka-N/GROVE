Perform a read-only scientific and engineering audit using /data and the actual CPU/GPU environment.
Deliver a usable audit.md and dimensions.json within the first five minutes or sooner if the call deadline is shorter. Finish as soon as both are valid.
Inspect headers and small samples of large files only. Limit each shell command to 30 seconds. Avoid full scans and long downloads.
Later proposal agents cannot inspect raw data. Include essential schemas, sizes, constraints, feasible resources and known uncertainties.
Write audit.md: objective, metric, instances/splits, data properties, leakage risks, useful scientific observations, environment and feasible runtime.
Write dimensions.json as a list of {{MIN_D}} to {{MAX_D}} task-native dimensions, each with id, name, scope, exclude.
All four fields are strings. id uses letters, digits or underscores; id, name and scope are nonempty. exclude may be empty if there is no separate exclusion.
Dimensions are modeling decisions, not output obligations or small hyperparameters. Couple representation/model decisions when they cannot meaningfully be separated. Do not impose feature × backbone on every task.
Do not train a model or modify data. Prefer direct inspection to speculation.
Previous artifact feedback: {{FEEDBACK}}
{{BENCHMARK_PROTOCOL}}

If an available file or join can directly recover target answers, document it as a PROHIBITED leakage path. Never turn that path into an exploration dimension, option or recommendation. Legitimate auxiliary inputs must respect the task and benchmark validity rules.
