"""Step 03 contracts. No model, dataset or Docker."""
import pytest

from app.config import RouterConfig, load_config
from app.policy.engine import RoutingEngine
from app.progress import MAX_HEADER, ProgressDelta
from app.schemas import CanonicalRequest
from app.state import SessionState
from scripts.run_calibration import ROOT
from scripts.progress_tracker import ProgressTracker
from scripts.workspace_evidence import fingerprint
from test_progress_tracker import ENV, SESSION, TARGET, OTHER, tree, ref, update


def record(tracker, step, v, *, hit=TARGET, source="changed function", conflicts=(), **kwargs):
    # The probe links actual failed tests to changed implementation code.
    links = {hit: fingerprint(source)} if hit else {}
    return update(tracker, step, v, repair_links=links, assertion_conflicts=list(conflicts), **kwargs)


def delta(row):
    return ProgressDelta.for_request(row, ref(row["step"] + 1)["calibration_id"])


def test_only_a_repeated_public_target_exercising_changed_source_qualifies():
    work = ProgressTracker(SESSION, ENV, tree(0), targets=[TARGET])
    assert not delta(update(work)).model_dump().get("evidence")
    unrelated = record(work, 2, 1, hit=OTHER)
    assert unrelated["kind"] == "repeated_failure" and not delta(unrelated).model_dump().get("evidence")
    related = record(work, 3, 2)
    signal = delta(related)
    assert signal.model_dump().get("evidence"), "the verified failed target has no routing evidence"
    assert len(signal.evidence.repairs) == 1 and not signal.evidence.regressions
    raw = signal.model_dump_json()
    assert len(raw) < MAX_HEADER and "module.py" not in raw and "test_target" not in raw
    assert not delta(record(work, 4, 2)).evidence
    other_edit = record(work, 5, 3)
    assert other_edit["kind"] == "repeated_failure"
    assert not delta(other_edit).evidence
    revised = record(work, 6, 4, source="new attempt")
    assert delta(revised).evidence.repairs != signal.evidence.repairs


def test_first_failed_repair_followed_by_unrelated_edit_cannot_create_h1():
    work = ProgressTracker(SESSION, ENV, tree(0), targets=[TARGET])
    assert not delta(record(work, 1, 1)).evidence
    assert not delta(record(work, 2, 2)).evidence
    assert delta(record(work, 3, 3, source="changed again")).evidence.repairs


def test_new_regressions_need_a_baseline_and_rechecks_do_not_change_identity():
    work = ProgressTracker(SESSION, ENV, tree(0))
    update(work)
    kwargs = dict(results={TARGET: "passed", OTHER: "failed"}, failure_ids={OTHER: fingerprint("assert")})
    first = delta(update(work, 2, 1, **kwargs))
    assert first.model_dump().get("evidence"), "no identity for a confirmed regression"
    assert first.evidence.regressions == delta(update(work, 3, 1, **kwargs)).evidence.regressions
    assert not first.evidence.repairs
    other = ProgressTracker(SESSION, ENV, tree(0))
    assert not delta(update(other, 1, 1, **kwargs)).evidence


@pytest.mark.parametrize("broken", ["no_link", "unexecuted", "stale", "clean"])
def test_unverified_assertion_conflict_is_never_confirmed(broken):
    work = ProgressTracker(SESSION, ENV, tree(0))
    r = record(work, 1, int(broken != "clean"), hit=None if broken == "no_link" else TARGET,
               conflicts=[OTHER if broken == "unexecuted" else TARGET],
               **({"version_end": "x"} if broken == "stale" else {}))
    assert not delta(r).model_dump().get("evidence")


def test_compact_conflict_evidence_bound_to_a_verified_run_without_baseline():
    work = ProgressTracker(SESSION, ENV, tree(0))
    failed = record(work, 1, 1, conflicts=[TARGET])
    assert failed["kind"] == "test_failure"
    d = delta(failed)
    assert d.model_dump().get("evidence"), "not even a direct conflict is observable"
    assert d.evidence.conflicts and not d.evidence.regressions and d.new_failures is None
    assert len(d.model_dump_json()) < MAX_HEADER


def engine(**options):
    assert "progress_routing" in RouterConfig.model_fields, "the opt-in progress strategy is missing"
    data = load_config(ROOT / "config/profiles.yaml").model_dump()
    data.update(collect_progress=True, progress_routing=True)
    data.update(options)
    return RoutingEngine(RouterConfig.model_validate(data), None)


async def decide(row=None, *, previous=None, model="auto-progress", headers=None, text="ValueError: example",
                 **options):
    state = SessionState(progress=delta(row) if row else None, progress_memory=previous) if previous else (
        SessionState(progress=delta(row) if row else None))
    request = CanonicalRequest(model=model, messages=[{"role": "user", "content": text}])
    return await engine(**options).decide(request, state, headers or {})


async def test_explicit_force_and_legacy_are_unchanged_but_progress_ignores_prompt_errors():
    assert (await decide()).chosen_profile == "medium"
    assert (await decide(text="short")).chosen_profile == "medium"
    assert (await decide(model="auto-router")).chosen_profile == "high"
    assert (await decide(model="low")).decision_path == "explicit"
    assert (await decide(headers={"x-force-profile": "low"})).chosen_profile == "low"
    with pytest.raises(ValueError, match="Unknown model"):
        await decide(progress_routing=False)


async def test_h1_h2_h3_have_distinct_provenance_and_never_call_a_judge():
    tracker = ProgressTracker(SESSION, ENV, tree(0), targets=[TARGET])
    first = update(tracker)
    assert (await decide(first)).chosen_profile == "medium"
    h1 = await decide(record(tracker, 2, 1))
    assert (h1.decision_path, h1.chosen_profile, h1.reason) == ("progress_rule", "high", "H1_target_persists")
    h2 = await decide(update(tracker, 3, 2, results={TARGET: "passed", OTHER: "failed"}))
    assert (h2.chosen_profile, h2.reason) == ("high", "H2_regression")
    tracker = ProgressTracker(SESSION, ENV, tree(0))
    conflict = record(tracker, 1, 1, conflicts=[TARGET])
    assert (await decide(conflict)).chosen_profile == "medium"
    h3 = await decide(conflict, progress_conflicts=True)
    assert (h3.chosen_profile, h3.reason) == ("high", "H3_assertion_conflict")


async def test_one_high_per_cause_survives_format_retry_and_unrelated_changes():
    tracker = ProgressTracker(SESSION, ENV, tree(0), targets=[TARGET])
    update(tracker)
    high = await decide(record(tracker, 2, 1))
    assert not high.progress_memory.used and high.progress_memory.pending
    error = tracker.observe(ref(3, 1, "format_error"))
    retry = await decide(error, previous=high.progress_memory)
    assert retry.chosen_profile == "high" and retry.reason == "retry_same_effort"
    assert retry.progress_memory.pending == high.progress_memory.pending and not retry.progress_memory.used
    same = await decide(record(tracker, 3, 2, retry=2), previous=retry.progress_memory)
    assert same.chosen_profile == "medium" and not same.progress_memory.pending
    assert same.progress_memory.used == frozenset(high.progress_memory.pending)
    new = await decide(record(tracker, 4, 3, source="different fix"), previous=same.progress_memory)
    assert new.chosen_profile == "high"


async def test_low_requires_explicit_executor_contract_and_current_complete_checks():
    tracker = ProgressTracker(SESSION, ENV, tree(0), targets=[TARGET])
    row = update(tracker, 1, 1, results={TARGET: "passed"})
    for facts in ({}, {"mechanical_only": True}, {"requirements_verified": True}):
        assert (await decide(dict(row, evidence=facts))).chosen_profile == "medium"
    locked = dict(row, evidence={"mechanical_only": True, "requirements_verified": True})
    assert (await decide(locked)).chosen_profile == "low"
    assert (await decide(dict(locked, targets="partial"))).chosen_profile == "medium"
    assert (await decide(dict(locked, kind="environment_error"))).chosen_profile == "medium"


async def test_executor_can_bound_only_the_next_verified_action():
    work = ProgressTracker(SESSION, ENV, tree(0), targets=[TARGET])
    contract = dict(version=tree(1)["version"], requirements_verified=True, mechanical_only=True)
    def passed(n, v, **overrides):
        return update(work, n, v, results={TARGET: "passed"},
                      action={"completion_contract": dict(contract, **overrides)})
    assert not delta(passed(1, 0, version=tree(0)["version"])).evidence
    assert not delta(passed(2, 1, mechanical_only=1)).evidence
    assert not delta(passed(3, 1, requirements_verified=False)).evidence
    certified = passed(4, 1)
    assert (await decide(certified)).reason == "L_verified_mechanical"
    assert not delta(update(work, 5, 1, results={TARGET: "passed"})).evidence
    assert not delta(passed(6, 2)).evidence
    assert not delta(passed(7, 0, version=tree(0)["version"])).evidence


def test_maximum_evidence_fits_header_and_cannot_smuggle_text():
    work = ProgressTracker(SESSION, ENV, tree(0), targets=[TARGET])
    row = update(work)
    ids = [fingerprint(i)[:32] for i in range(6)]
    bound = delta(dict(row, evidence=dict(repairs=ids, conflicts=ids, regressions=ids)))
    assert len(bound.model_dump_json().encode()) <= MAX_HEADER
    assert ProgressDelta.model_validate_json(bound.model_dump_json()) == bound
    for evidence in ({"repairs": ids + [ids[0]]}, {"conflicts": ["raw text"]},
                     {"details": "sensitive"}, {"mechanical_only": "true"}):
        with pytest.raises(ValueError):
            delta(dict(row, evidence=evidence))


async def test_h4_is_only_a_stall_observation_and_incomplete_signals_cannot_upgrade():
    tracker = ProgressTracker(SESSION, ENV, tree(0), targets=[TARGET])
    update(tracker)
    for n in range(2, 5):
        row = update(tracker, n)
    result = await decide(row)
    assert result.chosen_profile == "medium" and result.signals["progress_policy"]["stall_observed"]
    unrelated = update(tracker, 5, 1)
    assert unrelated["kind"] == "repeated_failure" and (await decide(unrelated)).chosen_profile == "medium"
    for kind in ("environment_error", "first_reproduction", "unverified_tests", "command_error", "search_empty"):
        assert (await decide(dict(unrelated, kind=kind))).chosen_profile == "medium"


def test_progress_policy_is_optional_and_rejects_non_comparable_config():
    assert "progress_routing" in RouterConfig.model_fields
    data = load_config(ROOT / "config/profiles.yaml").model_dump()
    assert not data["progress_routing"] and not data["progress_shadow"]
    with pytest.raises(ValueError, match="collect_progress"):
        engine(collect_progress=False)
    data["profiles"][0]["upstream_model"] = "other"
    with pytest.raises(ValueError, match="one"):
        engine(profiles=data["profiles"])


@pytest.mark.parametrize("option", [{"reasoning": {"effort": "low"}}, {"temperature": 0.99}])
def test_direct_gateway_config_cannot_change_extra_options_per_effort(option):
    profiles = load_config(ROOT / "config/profiles.yaml").model_dump()["profiles"]
    profiles[1]["extra_body"].update(option)
    with pytest.raises(ValueError, match="effort"):
        engine(profiles=profiles)
