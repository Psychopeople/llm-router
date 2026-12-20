"""Score the three cost estimates on the same billed windows. No counterfactual labels."""
from statistics import mean

from dynamic.build import calibration
from .decision import LEVELS, select
from .plan import ARMS


def errors(rows, prior):
    for pos, r in enumerate(rows):
        if int(r["step"]) < 2 or int(r["attempt"]) > 1:
            continue
        if not pos:
            raise ValueError("A forecast needs the preceding receipt")
        last = rows[pos-1]
        length = int(last["prompt"]) + int(last["output"])
        level = r["effort"]
        p = prior[level]
        # 3x historical cost is fixed from the separate 100-task profile.
        predictions = [3*p["nano"]/p["requests"]/1000]
        for key in ("argmin", "sample"):
            trace = select(key, "cost-only", int(r["step"]), length)[1]
            predictions.append(trace["cost_micro"][LEVELS.index(level)])
        # Use only the realized path, truncated at its end. Include retries as expenses.
        actual = sum(int(x["nano"]) for x in rows[pos:pos+3])/1000
        yield [abs(value-actual) for value in predictions]


def summarize(requests):
    prior = calibration()
    values = {a:[] for a in ARMS}
    for (a,_), rows in requests.items():
        values[a].extend(errors(rows, prior))
    values["all"] = [row for arm in ARMS for row in values[arm]]
    return {arm:(len(err), *[mean(col) for col in zip(*err)]) for arm,err in values.items()}


if __name__ == "__main__":
    from .metrics import load
    for arm, summary in summarize(load()[1]).items():
        print(arm, summary)
