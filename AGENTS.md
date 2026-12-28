# Agent instructions

* Never modify README.md unless explicitly requested
* Never modify VERSION.md unless explicitly requested
* When committing changes, split them into smaller, logically related commits where possible.
* Use only pyuscope's approved GRBL driver (`uscope.motion.grbl`) for all
  GRBL access, including read-only probes and one-off scripts. Opening the
  port outside the driver can reset the controller and lose home.

## Repository-wide data storage

These rules apply to every workflow and every type of output.

* Store experimental data in `archive/`. Keep experiments out of `data/`.
* Store production data in `data/` or its configured equivalent. Never save
  production data to `archive/`.

## Panorama stitching

Use xystitch whenever possible for panorama stitching intended for production.
If it doesn't meet the requirements as-is, improve xystitch or its pyuscope
integration where practical. Explain any remaining limitations to the user
before choosing another stitcher.

## Experimental investigations

When asked to conduct an experimental investigation, pursue comprehensive
results autonomously. Establish a test matrix, run sufficient repetitions,
investigate anomalies, compare alternatives, and validate conclusions.
Do not treat an initial successful result as completion. Continue until the
objective is achieved, the allocated time expires, or a genuine blocker is
encountered.
