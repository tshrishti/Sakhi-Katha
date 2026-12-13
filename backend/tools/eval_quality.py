"""Offline evaluation for labeled quality-agent predictions; no model/network calls."""
import argparse
import json
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from quality.learning import calibrate_confidence, fit_calibration


ITEMS = ("stitching", "size", "colour")
AGENTS = ("vision", "measure", "colour")


def make_synthetic_records():
    """Create a deterministic, deliberately imperfect 75-row starter fixture."""
    records = []
    for index in range(75):
        truths = {
            "stitching": "defect" if index % 4 in (0, 1) else "ok",
            "size": "defect" if index % 5 == 0 else "ok",
            "colour": "defect" if index % 3 == 0 else "ok",
        }
        predictions = {}
        for agent_index, agent in enumerate(AGENTS):
            agent_predictions = {}
            for item_index, item in enumerate(ITEMS):
                truth = truths[item]
                noise = (index + agent_index * 3 + item_index * 2) % (5 + agent_index)
                is_defect = truth == "defect"
                predicted_defect = (is_defect and noise != 0) or (not is_defect and noise == agent_index)
                confidence = (0.62 + 0.04 * ((index + agent_index) % 5)) if predicted_defect else (
                    0.64 + 0.03 * ((index + item_index) % 5)
                )
                agent_predictions[item] = {
                    "status": "attention" if predicted_defect else "ok",
                    "confidence": round(min(0.95, confidence), 3),
                    "latency_ms": round(70 + 11 * agent_index + (index % 7) * 3, 3),
                    "cost_usd": 0.0 if agent != "vision" else 0.0025,
                }
            predictions[agent] = agent_predictions
        records.append({
            "sample_id": f"synthetic-{index + 1:03d}",
            "truth": truths,
            "predictions": predictions,
            "latency_ms": round(180 + (index % 11) * 9.5, 3),
            "cost_usd": 0.0025,
        })
    return records


def _predicted_defect(row):
    status = row.get("status")
    if status == "attention":
        return True
    if status == "ok":
        return False
    return None


def _metrics(observations):
    scored = [(pred, truth) for pred, truth in observations if pred is not None and truth is not None]
    tp = sum(pred and truth for pred, truth in scored)
    fp = sum(pred and not truth for pred, truth in scored)
    tn = sum(not pred and not truth for pred, truth in scored)
    fn = sum(not pred and truth for pred, truth in scored)
    n = len(scored)
    return {
        "n": n,
        "coverage": n / len(observations) if observations else None,
        "agreement": (tp + tn) / n if n else None,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "false_alarm_rate": fp / (fp + tn) if fp + tn else None,
        "miss_rate": fn / (fn + tp) if fn + tp else None,
        "tp": tp, "fp": fp, "tn": tn, "fn": fn,
    }


def _positive_probability(row):
    prediction = _predicted_defect(row)
    confidence = float(row.get("confidence", 0.0))
    return confidence if prediction else 1.0 - confidence


def _brier(probabilities, outcomes):
    if not outcomes:
        return None
    return sum((probability - outcome) ** 2 for probability, outcome in zip(probabilities, outcomes)) / len(outcomes)


def _aggregate(values):
    values = [float(value) for value in values if value is not None and math.isfinite(float(value))]
    return {
        "n": len(values),
        "mean": statistics.mean(values) if values else None,
        "median": statistics.median(values) if values else None,
        "max": max(values) if values else None,
        "total": sum(values) if values else None,
    }


def evaluate(records, dataset_type="unspecified", min_calibration_labels=50):
    rows = list(records or [])
    groups = defaultdict(list)
    item_groups = defaultdict(list)
    latency_by_agent = defaultdict(list)
    cost_by_agent = defaultdict(list)
    brier_groups = defaultdict(list)

    for record in rows:
        truth_by_item = record.get("truth") or {}
        for agent, item_predictions in (record.get("predictions") or {}).items():
            if not isinstance(item_predictions, dict):
                continue
            for item, prediction in item_predictions.items():
                if not isinstance(prediction, dict) or item not in truth_by_item:
                    continue
                truth = truth_by_item[item]
                if truth not in ("ok", "defect") or prediction.get("status") not in ("ok", "attention", "unsure"):
                    continue
                key = (str(agent), str(item))
                groups[key].append((prediction, truth))
                item_groups[str(item)].append((prediction, truth))
                if prediction.get("latency_ms") is not None:
                    latency_by_agent[str(agent)].append(prediction["latency_ms"])
                if prediction.get("cost_usd") is not None:
                    cost_by_agent[str(agent)].append(prediction["cost_usd"])
                if prediction["status"] != "unsure":
                    brier_groups[key].append((_positive_probability(prediction), truth == "defect"))

    agent_metrics = {}
    for (agent, item), observations in sorted(groups.items()):
        agent_metrics.setdefault(agent, {})[item] = _metrics([
            (_predicted_defect(prediction), truth == "defect") for prediction, truth in observations
        ])

    calibration = {}
    for (agent, item), observations in sorted(brier_groups.items()):
        split = max(1, int(len(observations) * 2 / 3))
        train, test = observations[:split], observations[split:]
        labels = [{"item": item, "ai_confidence": probability,
                   "human_verdict": "defect" if truth else "ok"} for probability, truth in train]
        fitted = fit_calibration(labels, min_labels=min_calibration_labels).get(item)
        raw_probs = [probability for probability, _ in test]
        outcomes = [1.0 if truth else 0.0 for _, truth in test]
        calibrated_probs = raw_probs
        if fitted and fitted["calibrated"]:
            calibrated_probs = [calibrate_confidence(probability, fitted) for probability in raw_probs]
        calibration.setdefault(agent, {})[item] = {
            "fit_sample_size": len(train),
            "test_sample_size": len(test),
            "calibrated": bool(fitted and fitted["calibrated"]),
            "notice": fitted["notice"] if fitted else "not enough labeled predictions",
            "raw_brier": _brier(raw_probs, outcomes),
            "calibrated_brier": _brier(calibrated_probs, outcomes),
            "brier_change": (
                _brier(calibrated_probs, outcomes) - _brier(raw_probs, outcomes)
                if raw_probs else None
            ),
        }

    ablations = {}
    agent_names = sorted({agent for agent, _ in groups})
    for removed in [None] + agent_names:
        name = "all_agents" if removed is None else f"without_{removed}"
        observations = []
        for record in rows:
            for item, truth in (record.get("truth") or {}).items():
                if truth not in ("ok", "defect"):
                    continue
                votes = []
                for agent, item_predictions in (record.get("predictions") or {}).items():
                    if agent == removed:
                        continue
                    prediction = (item_predictions or {}).get(item, {})
                    vote = _predicted_defect(prediction) if isinstance(prediction, dict) else None
                    if vote is not None:
                        votes.append(vote)
                majority = sum(votes) * 2 >= len(votes) if votes else None
                observations.append((majority, truth == "defect"))
        ablations[name] = _metrics(observations)

    item_metrics = {item: _metrics([
        (_predicted_defect(prediction), truth == "defect") for prediction, truth in observations
    ]) for item, observations in sorted(item_groups.items())}
    agent_cost = {
        agent: {"latency_ms": _aggregate(latency_by_agent[agent]),
                "estimated_cost_usd": _aggregate(cost_by_agent[agent])}
        for agent in sorted(set(latency_by_agent) | set(cost_by_agent))
    }
    return {
        "schema_version": 1,
        "dataset_type": dataset_type,
        "dataset_size": len(rows),
        "judgment_count": sum(metric["n"] for metrics in agent_metrics.values() for metric in metrics.values()),
        "per_agent_item_metrics": agent_metrics,
        "per_item_metrics": item_metrics,
        "ablations": ablations,
        "calibration_effects": calibration,
        "latency_and_cost": {
            "end_to_end_latency_ms": _aggregate(record.get("latency_ms") for record in rows),
            "estimated_cost_usd": _aggregate(record.get("cost_usd") for record in rows),
            "per_agent": agent_cost,
        },
        "caveat": (
            "Synthetic starter data is generated, not measured evidence about real photos or people."
            if dataset_type == "synthetic" else
            "Metrics describe only the supplied labeled dataset; verify consent, representativeness and label quality before relying on them."
        ),
    }


def read_dataset(path):
    text = Path(path).read_text(encoding="utf-8")
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed.get("records", []), parsed.get("dataset_type", "unspecified")
        if isinstance(parsed, list):
            return parsed, "unspecified"
    except json.JSONDecodeError:
        pass
    records = [json.loads(line) for line in text.splitlines() if line.strip()]
    dataset_type = "unspecified"
    if records and records[0].get("_meta"):
        dataset_type = records.pop(0)["_meta"].get("dataset_type", dataset_type)
    return records, dataset_type


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", help="JSON or JSONL predictions with item-level human labels")
    parser.add_argument("--output", help="Write the JSON report here (default: stdout)")
    parser.add_argument("--write-starter", help="Write the generated synthetic 75-record JSONL starter and exit")
    parser.add_argument("--min-calibration-labels", type=int, default=50)
    args = parser.parse_args(argv)
    if args.write_starter:
        path = Path(args.write_starter)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="\n") as output:
            output.write(json.dumps({"_meta": {"dataset_type": "synthetic", "schema_version": 1}}) + "\n")
            for record in make_synthetic_records():
                output.write(json.dumps(record) + "\n")
        return
    if not args.input:
        parser.error("provide --input or --write-starter")
    records, dataset_type = read_dataset(args.input)
    report = evaluate(records, dataset_type, args.min_calibration_labels)
    rendered = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        Path(args.output).write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)


if __name__ == "__main__":
    main()
