"""
Objective evaluation: standardized captures of a stage micrometer slide
through one objective, and their analysis (docs/objective_eval.md)

Qt free. The Argus tab is uscope/gui_plugins/objective_eval/, the N run
comparison script utils/objective_eval_compare.py
    sequence.py     capture plan from a config
    analysis.py     image metrics (focus, MTF, color, vignetting, distortion)
    run.py          run directory and manifest
    job.py          the ScriptJob doing the captures
    compare.py      per run analysis and run to run comparison
"""
