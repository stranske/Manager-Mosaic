# Boolean rejection evidence: numeric fact and thesis thresholds (#189)

Commands run with `PYTHONPATH=src` from the repository root.

## RED (pre-fix reproduction)

Before the guards, `math.isfinite(True)` is `True`, so booleans reached
`evaluate_claim` comparisons in `src/manager_mosaic/thesis.py`:

```
fact value: True type: bool
verdict True vs min 1.0: supported
verdict False vs min 1.0: contradicted
threshold True (==1) vs fact 0.5 verdict: contradicted
threshold 0.0 vs fact 0.5 verdict (control): supported
math.isfinite(True): True
```

A mistyped JSON `true` therefore produced an authoritative `supported`
verdict for a `min=1.0` claim instead of an error, and a boolean
`threshold` flipped the verdict for a `0.5` fact.

## GREEN (post-fix)

`FactRecord.__post_init__` (`src/manager_mosaic/model.py`) and
`ThesisClaim.__post_init__` (`src/manager_mosaic/thesis.py`) now reject
`bool` before the finiteness check. No `ThesisCheck` or `Discrepancy`
is produced because construction raises first:

```
FactRecord True -> fact value must be a finite number, got True
FactRecord False -> fact value must be a finite number, got False
ThesisClaim True -> threshold must be a finite number, got True
ThesisClaim False -> threshold must be a finite number, got False
control 0 -> 0
control 1 -> 1
control 0.5 -> 0.5
control -2.5 -> -2.5
threshold control 0 -> 0
```

Integer and float controls (0, 1, 0.5, negative values) still construct;
existing non-finite messages are unchanged.

## Test run

```
python3 -m pytest -q --no-cov -p no:rerunfailures tests/test_model_validation.py tests/test_thesis_monitoring.py tests/test_discrepancy_detection.py
141 passed
```

(`-p no:rerunfailures` only works around the sandbox blocking that
plugin's localhost socket; the issue's canonical command is the same
three files with `-q --no-cov`.)

## Deliberate break

Reverting the two `isinstance(..., bool)` guards (in
`FactRecord.__post_init__` and `ThesisClaim.__post_init__`) restores the
RED behaviour above: boolean facts and thresholds construct, so
`test_fact_record_rejects_boolean_value`,
`test_thesis_claim_rejects_boolean_threshold` and
`test_boolean_fact_value_rejected` fail because no `ValueError` is
raised. The boolean tests assert the exact messages
(`fact value must be a finite number, got True/False` and
`threshold must be a finite number, got True/False`), so they also fail
if a guard raises with a message that does not name its field. Restoring
the guards returns the suite to GREEN; integer and float controls
(`0`, `1`, `0.5`, negatives, with their original types preserved) still
construct.
