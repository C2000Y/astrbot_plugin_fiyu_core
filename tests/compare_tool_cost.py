"""Join paired offline captures. Only timing columns may vary across repetitions."""
import csv
import sys
from pathlib import Path
from statistics import median


def load(paths):
    runs = []
    times = ("first_ms", "turn_ms")
    for path in paths:
        with Path(path).open(encoding="utf-8-sig", newline="") as stream:
            runs.append(list(csv.DictReader(stream)))
    rows = runs[0]
    for run in runs:
        if len(run) != len(rows):
            raise ValueError("Request count changed")
    for i, row in enumerate(rows):
        for k, v in row.items():
            values = [run[i][k] for run in runs]
            if k in times and v:
                row[k] = median(float(x) for x in values)
            elif set(values) != {v}:
                raise ValueError((row["case"], k, values))
    return rows


def by_case(rows):
    result = {}
    for r in rows:
        stats = result.setdefault(r["case"], {})
        for field, value in r.items():
            if field in ("case", "request", "module", "question_text", "names", "calls"):
                continue
            if field in ("first_ms", "turn_ms"):
                if field not in stats:
                    stats[field] = value
            else:
                stats[field] = stats.get(field, 0) + int(value)
        if r["main"] == "1":
            stats.setdefault("first_tools", int(r["mounted"]))
        elif r["request"] == "0":
            stats["first_tools"] = 0
    return result


def write(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def compare(folder, before, after):
    folder.mkdir(parents=True, exist_ok=True)
    questions = {r["case"]: r["question_text"] for r in before}
    if questions != {r["case"]: r["question_text"] for r in after}:
        raise ValueError("Different cases")
    detail = [dict(version=tag, **row) for tag, rows in (("before", before), ("after", after))
              for row in rows]
    write(folder / "requests.csv", detail)
    left, right = by_case(before), by_case(after)
    output = []
    for case, question in questions.items():
        a, b = left[case], right[case]
        item = dict(case=case, question=question, input_saved=a["input_est"] - b["input_est"])
        for key in a:
            item[key + "_before"] = a[key]
            item[key + "_after"] = b[key]
        output.append(item)
    write(folder / "scenarios.csv", output)


if __name__ == "__main__":
    split = sys.argv.index("--after")
    compare(Path(sys.argv[1]), load(sys.argv[2:split]), load(sys.argv[split + 1:]))
