"""One decision per repair workflow. Source versions and MIT license in gh_routes.md."""
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import re


AWF = "3381f70dbeb470e488e07b02e2672bafbbef0dd0"
TABLE_SHA = "5d2b26db43880988b3947b34fe8d299c5b1f4df9e148098e10bc833c4f9a8917"
HEURISTICS_SHA = "0046c0891b91668d6a30113ebedaa1c410d4ce38d64890edc774eac748804c47"
PROJECTION_SHA = "4fa8dc65f4498e380c1a261ef94825d460be372620f4f4827227b054d0c813eb"
ORDER = ("medium", "low", "high")  # incumbent first, then the cheaper tie-break
DIFFICULTY = ("trivial", "easy", "medium", "hard", "expert")
TEST_BUDGET = 20
FAILURE_USD = 0.005  # balanced=500 in units of USD 0.00001
# Prior 100 independent RouteFM problems, total nanodollars. Only ratios are used.
PRIOR = dict(low=214441810, medium=467278500, high=665986855)


def projection(raw_table: bytes, raw_cues: bytes) -> dict:
    """Offline reproducible reduction of AWF's table and keyword lists."""
    if (hashlib.sha256(raw_table).hexdigest(), hashlib.sha256(raw_cues).hexdigest()) != (TABLE_SHA, HEURISTICS_SHA):
        raise ValueError("unexpected AWF release")
    source = json.loads(raw_table)
    mapped = {}
    for rid, ranking in enumerate(source["rankings"]):
        pos, candidate = next(
            (i, c) for i, c in enumerate(ranking["choices"])
            if c.startswith("openai/") and c.rsplit(":", 1)[-1] in ORDER
        )
        for label in ranking["applies_to"]:
            if label in mapped:
                raise ValueError("duplicate AWF label")
            mapped[label] = [candidate, rid, pos]
    cues = {}
    for key, items in re.findall(r"(\w+)\s+=\s+(?:cues|\[\]string)\{([^}]+)\}", raw_cues.decode()):
        cues[key] = json.loads("[" + items.strip().rstrip(",") + "]")
    if (len(mapped), len(source["rankings"]), len(source["classification_choices"])) != (240, 160, 169):
        raise ValueError("bad AWF table")
    return {"awf": AWF, "choices": mapped, "cues": cues}


@lru_cache(maxsize=1)
def _lookup():
    data = json.loads(Path(__file__).with_name("gh_table.json").read_bytes())
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    if hashlib.sha256(canonical).hexdigest() != PROJECTION_SHA:
        raise ValueError("incompatible routing table")
    cues = data["cues"]
    patterns = {k: re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, values)) + r")(?!\w)")
                for k, values in cues.items() if k != "politePrefixes"}
    return data["choices"], patterns, tuple(cues["politePrefixes"])


def _classify(text, patterns, polite):
    """AWF heuristic fallback, two of three labels. No answer or repository metadata."""
    action = text
    while action.startswith(polite):
        for phrase in polite:
            action = action.removeprefix(phrase)

    def has(group):
        return bool(patterns[group].search(text))

    def leads(group):
        return bool(patterns[group].match(action))

    if leads("explainLeads"):
        task = "analyze"
    elif leads("fixLeads"):
        task = "fix"
    elif leads("planLeads"):
        task = "plan"
    elif leads("choreLeads"):
        task = "chore"
    elif leads("refactorCues"):
        task = "refactor"
    elif re.match(r"update(?!\w)", action) and has("choreCues"):
        task = "chore"
    elif (" " in action and leads("imperativeVerbs")) or has("followUpCues"):
        task = "implement"
    elif has("planCues"):
        task = "plan"
    elif has("fixSymptoms"):
        task = "fix"
    elif has("explainCues") or leads("questionLeads") or has("questionCues"):
        task = "analyze"
    elif has("choreCues"):
        task = "chore"
    elif has("refactorCues"):
        task = "refactor"
    else:
        task = "unknown"
    scope = next((label for group, label in (
        ("crossSystemCues", "cross_system"), ("subsystemCues", "subsystem"),
        ("multiFileCues", "multi_file"), ("localCues", "local"),
    ) if has(group)), "unknown")
    return task, scope


def table(opening: str, signal: dict) -> dict:
    """Map Vela's 0..4 expected difficulty to the nearest discrete label."""
    if not isinstance(opening, str) or not opening.strip():
        raise ValueError("expected a prompt")
    choices, patterns, polite = _lookup()
    # Ignore the fixed template's repository, workflow and sample command text.
    _, tag, issue = opening.partition("<pr_description>")
    text = issue.partition("</pr_description>")[0] if tag else opening
    if not text.strip():
        raise ValueError("empty PR description")
    task, scope = _classify(" ".join(text.lower().split()), patterns, polite)
    difficulty = float(signal["difficulty"])
    if not 0 <= difficulty <= 4:
        raise ValueError("bad Vela score")
    label = "/".join((task, scope, DIFFICULTY[math.floor(difficulty + 0.5)]))
    pair, ranking, position = choices[label]
    return dict(effort=pair.rsplit(":", 1)[1], reason="cost_balanced", label=label,
                source_pair=pair, ranking=ranking, position=position, difficulty=difficulty)


def _summary(outcomes: list, seq: int) -> dict:
    wins, losses = 0.0, 0.0
    cost = None
    for i, solved, usd in outcomes[-50:]:
        weight = 0.98 ** (seq - i)
        if solved:
            wins += weight
        else:
            losses += weight
        cost = usd if cost is None else 0.9 * cost + 0.1 * usd
    a, b = wins + 4.5, losses + 0.5
    p = a / (a + b)
    optimistic = min(0.999, p + math.sqrt(p * (1 - p) / (a + b + 1)))
    return dict(wins=wins, losses=losses, last_ok=bool(outcomes[-1][1]) if outcomes else None,
                measured=cost, p=p, hopeful=optimistic)


def _price(evidence, baseline):
    base_cost = evidence[baseline]["measured"]
    for tier, e in evidence.items():
        e["usd"] = e["measured"]
        if e["usd"] is None:
            # AWF's costWith, with all cost attributable to the one selected model.
            e["usd"] = base_cost + base_cost * (PRIOR[tier] / PRIOR[baseline] - 1)
        for key in ("p", "hopeful"):
            p = e[key]
            e[key + "_score"] = (e["usd"] + FAILURE_USD * (1 - p)) / p


def _select(incumbent, evidence, tests):
    """AWF's deterministic live selector for three distinct aliases and a serial turn."""
    selected = baseline = incumbent
    reason, role = "no_challenger", "serve"
    if evidence[incumbent]["measured"] is not None:
        _price(evidence, incumbent)

        # A rival can take over only after a win on its latest counted trial.
        tried = [t for t in ORDER if t != baseline and evidence[t]["last_ok"]]
        if tried:
            best = min(tried, key=lambda t: evidence[t]["p_score"])
            if evidence[best]["p_score"] < evidence[baseline]["hopeful_score"]:
                selected = baseline = best
                reason = "incumbent_switched"
                # Reprice unobserved alternatives against the new baseline.
                _price(evidence, best)
        best = min((t for t in ORDER if t != baseline), key=lambda t: evidence[t]["hopeful_score"])
        if evidence[best]["hopeful_score"] < evidence[baseline]["hopeful_score"]:
            if tests < TEST_BUDGET:
                selected = best
                reason, role = "challenger_hopeful_clears_need", "test"
            else:
                reason = "explore_denied"
    return dict(effort=selected, reason=reason, role=role, incumbent=baseline,
                incumbent_before=incumbent, tests_used=tests, evidence=evidence)


def adaptive(history) -> dict:
    """Replay *only* this arm's completed, ordered feedback, then choose the next run.

    Every row must reflect a prior selection on the same prefix. No shared state,
    post-hoc counterfactual feedback, ungraded runs, or cross-policy observations.
    """
    incumbent, tests = "medium", 0
    observed = {tier: [] for tier in ORDER}

    def decide(seq):
        summary = {t: _summary(observed[t], seq) for t in ORDER}
        return _select(incumbent, summary, tests)

    for i, item in enumerate(history):
        chosen = decide(i)
        effort, solved, usd = item["effort"], item["solved"], item["usd"]
        if effort != chosen["effort"]:
            raise ValueError(f"action conflicts with adaptive history at {i}")
        if not isinstance(solved, int) or solved not in (0, 1):
            raise ValueError(f"missing official result at {i}")
        if isinstance(usd, bool) or not isinstance(usd, (int, float)) or not math.isfinite(usd) or usd < 0:
            raise ValueError(f"bad cost at {i}")
        tests += int(chosen["role"] == "test")
        observed[effort].append((i + 1, solved, float(usd)))
        # Mirror gh-aw's writer: a failed served takeover may not install itself.
        candidate = chosen["incumbent"]
        if candidate != incumbent and observed[candidate][-1][1]:
            incumbent = candidate
    return decide(len(history))
