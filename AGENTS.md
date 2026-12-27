# Agent instructions

* Never modify README.md unless explicitly requested
* Never modify VERSION.md unless explicitly requested
* When committing changes, split them into smaller, logically related commits where possible.

## Repository-wide data storage

These rules apply to every workflow and every type of output.

* Store experimental data in `archive/`. Keep experiments out of `data/`.
* Store production data in `data/` or its configured equivalent. Never save
  production data to `archive/`.

## Experimental investigations

When asked to conduct an experimental investigation, pursue comprehensive
results autonomously. Establish a test matrix, run sufficient repetitions,
investigate anomalies, compare alternatives, and validate conclusions.
Do not treat an initial successful result as completion. Continue until the
objective is achieved, the allocated time expires, or a genuine blocker is
encountered.
