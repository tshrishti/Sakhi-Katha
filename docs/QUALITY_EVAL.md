# Quality evaluation

## Run the offline harness

From `backend\`:

```powershell
python tools\eval_quality.py --write-starter quality_eval_synthetic.jsonl
python tools\eval_quality.py --input quality_eval_synthetic.jsonl --output quality_eval_report.json
```

The starter contains 75 deterministic, generated records with three checklist items and three deliberately imperfect simulated agents. It has no photos and makes no claim about model accuracy, real products, or members. It exists to check report structure and demonstrate the calculations. Do not present its numbers as measured performance.

The harness is offline: it never calls a model or accesses the database. Input may be a JSON array, a JSON object with `dataset_type` and `records`, or JSONL. A JSONL starter begins with a `_meta` row. Each record has this shape:

```json
{
  "sample_id": "opaque-local-id",
  "truth": {"stitching": "defect", "size": "ok"},
  "predictions": {
    "vision": {
      "stitching": {"status": "attention", "confidence": 0.82, "latency_ms": 240, "cost_usd": 0.003}
    }
  },
  "latency_ms": 400,
  "cost_usd": 0.003
}
```

Allowed labels are `ok` and `defect`; agent statuses are `ok`, `attention`, and `unsure`. Confidence describes confidence in the predicted status; the evaluator converts it to a defect probability before calculating Brier scores. Per-prediction latency/cost and end-to-end record latency/cost are optional. `cost_usd` is an estimate supplied by the data producer, not a provider invoice. Keep names, phone numbers, order IDs, notes, image bytes, and other direct identifiers out of evaluation files. Use `dataset_type: "real"` only for consented, human-labeled real examples and record how the set was sampled and labeled alongside the report.

## Report fields

- `per_agent_item_metrics` and `per_item_metrics`: coverage, agreement, precision, recall, false-alarm rate, miss rate and confusion counts, with sample sizes.
- `ablations`: majority-vote result with all available agents and with each agent removed in turn. This is diagnostic, not proof of causal contribution.
- `calibration_effects`: deterministic first-two-thirds fit / final-third test split per agent and item; raw and calibrated Brier scores, label counts, and calibration availability. The default minimum is 50 fit labels. For small sets, calibration is explicitly marked unavailable rather than fitted.
- `latency_and_cost`: mean, median, max, total and counts for end-to-end latency and estimated cost, plus per-agent aggregates where supplied.

The split is ordered and reproducible, not randomized. For a meaningful real evaluation, shuffle/group by independent order or production batch before preparing a frozen held-out set; do not tune prompts, thresholds, or calibration using that held-out set. Report the exact dataset version, label protocol, counts, exclusions, and uncertainty. Repeated samples from the same item/order are not independent.

Metrics in the report are measurements of the supplied labels only. Synthetic data is a software fixture, not evidence. Real metrics can still be biased by small or nonrepresentative samples, reviewer disagreement, consent selection, changed cameras/lighting/products, and label leakage. No accuracy or certification claim is implied.

## Optional zoom-loop budgets

`screening.screen(..., zoom_enabled=True)` enables crop review explicitly. Production callers may instead set `QUALITY_AGENTIC_ZOOM=1`; it is off by default. The initial vision invocation plus optional crops are capped at three invocations total (or the lower configured `QUALITY_VLM_CALLS_MAX`), with at most two crops. Operators may reduce the limits using `QUALITY_ZOOM_MAX_CALLS`, `QUALITY_ZOOM_MAX_CROPS`, `QUALITY_ZOOM_MAX_SECONDS`, and `QUALITY_ZOOM_COST_BUDGET_USD`; hard ceilings are 3 calls, 2 crops, 20 seconds, and USD 0.03 estimated per sample. The call timeout is also limited by `QUALITY_VLM_TIMEOUT_S`. `QUALITY_VLM_ESTIMATED_COST_PER_CALL_USD` (default USD 0.01) supplies the cost estimate used to reserve budget. This is a fixed estimate, not actual token billing. When a budget is exhausted, no further crop is sent and the initial validated answer is retained; a disagreement between the initial result and close-up is downgraded to `cannot_tell`.

The `zoom` result metadata records status, invocation/crop counts, elapsed milliseconds, estimated cost, and that cost is an estimate. Provider/network failures in a crop leave the initial answer intact. The optional loop uses the existing image intake and never decides Pass/Rework.
