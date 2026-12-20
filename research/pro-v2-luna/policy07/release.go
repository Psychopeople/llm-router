// Coding-agent guard for the single-model ladder. The upstream evaluator and
// its decision trace stay intact. Only the "down_needs_a_reason" veto can open.
package main

import (
	"math"
	"time"

	c "pro/classification"
	p "pro/sessionpolicy"
)

type Activity struct {
	Kind    string `json:"activity"`
	Key     string `json:"release_key"`
	Result  string `json:"result_key"`
	Barrier string `json:"barrier"`
}

type Protection struct {
	Official    string `json:"official"`
	Applied     string `json:"applied"`
	Signal      string `json:"signal"`
	Reason      string `json:"reason"`
	ReadBatches int    `json:"read_batches"`
	Pending     int    `json:"pending_tests"`
	Gain        int64  `json:"down_gain_micro_usd"`
	Margin      int64  `json:"margin_micro_usd"`
}

type codingState struct {
	pending           map[string]bool
	verified          map[string]bool
	commands, results map[string]bool
	reads             int
}

func (g *codingState) resetReads() {
	g.reads = 0
	g.commands, g.results = nil, nil
}

// evidence consumes one whole batch. Retried and opening messages never call it.
// A pass is actionable only in its own clean batch. An open failure survives
// unrelated successes and edits until the same test command succeeds.
func (g *codingState) evidence(calls []Call, tests []string) (string, bool) {
	if g.pending == nil {
		g.pending = make(map[string]bool)
		g.verified = make(map[string]bool)
	}
	blocked := ""
	var passes []string
	for i, call := range calls {
		if call.Runner && call.Key != "" && call.Kind == "test" {
			if tests[i] == p.TestFail || (call.Code != nil && *call.Code != 0) || c.TestRunStatusOf(call.Output) == c.TestRunFailed {
				g.pending[call.Key] = true
				delete(g.verified, call.Key)
				blocked = "test_failed"
			} else if tests[i] == p.TestPass {
				passes = append(passes, call.Key)
			} else if blocked == "" {
				blocked = "unverified_test"
			}
		} else if call.Kind != "read" && call.Kind != "diff_check" &&
			call.Kind != "checked_patch" && call.Kind != "patch_read" && blocked == "" {
			blocked = "uncertain_command"
		}
		if blocked == "" && call.Barrier != "" {
			blocked = call.Barrier
		}
		if blocked == "" && (call.Issue != "normal" || call.Code == nil || *call.Code != 0 ||
			call.Key == "" || call.Result == "") {
			blocked = "not_clean"
		}
	}
	if blocked != "" {
		g.resetReads()
		return blocked, false
	}
	if len(passes) != 0 {
		g.resetReads()
		fresh := false
		for _, key := range passes {
			delete(g.pending, key)
			fresh = fresh || !g.verified[key]
			g.verified[key] = true
		}
		if len(g.pending) > 0 {
			return "unresolved_test", false
		}
		if !fresh {
			return "repeated_test", false
		}
		return "passed_test", true
	}
	if len(g.pending) > 0 {
		g.resetReads()
		return "unresolved_test", false
	}
	if g.commands == nil {
		g.commands, g.results = make(map[string]bool), make(map[string]bool)
	}
	fresh, reviewed := false, false
	for _, call := range calls {
		newRead := !g.commands[call.Key] && !g.results[call.Result]
		fresh = fresh || newRead
		reviewed = reviewed || (newRead && call.Kind == "checked_patch")
		g.commands[call.Key], g.results[call.Result] = true, true
	}
	if !fresh {
		g.reads = 0
		return "repeated_read", false
	}
	g.reads++
	if reviewed {
		return "checked_patch", true
	}
	if g.reads >= 2 {
		return "distinct_reads", true
	}
	return "first_read", false
}

func micro(usd float64) int64 { return int64(math.Round(usd * 1e6)) }

// The pinned policy rounds its Terms to microdollars. Compare the same units.
// No new task, speed request or edited probability is supplied to the policy.
func protect(trace p.Trace, signal string, ready bool, margin float64) Protection {
	out := Protection{Official: trace.Chosen, Applied: trace.Chosen, Signal: signal, Margin: micro(margin)}
	down, ok := trace.Actions[p.ActionDown]
	if ok {
		out.Gain = micro(down.U) - micro(trace.Actions[p.ActionKeep].U)
	}
	switch {
	case trace.Chosen == p.ActionEffortUp:
		out.Reason = "official_upgrade"
	case trace.Chosen != p.ActionKeep:
		panic("unexpected upstream choice in a continuing task")
	case !ok:
		out.Reason = "at_bottom"
	case !ready:
		out.Reason = signal
	case out.Gain < out.Margin:
		out.Reason = "insufficient_gain"
	case trace.Rule != "down_needs_a_reason":
		out.Reason = "upstream_guard"
	default:
		out.Reason = signal
		out.Applied = p.ActionDown
	}
	return out
}

func (e *Engine) coding(in Input, d *Decision, now time.Time, valid int) string {
	s := p.Situation{At: now, Held: e.step(*e.held), TopRung: len(refs) - 1, Complexity: "medium"}
	s.Candidates = []p.Candidate{{Action: p.ActionKeep, Step: s.Held}}
	if up := e.move("RetentionMoveUp"); up.direction > 0 {
		s.Candidates = append(s.Candidates, p.Candidate{Action: p.ActionEffortUp, Step: e.step(up.to)})
	}
	if down := e.move("RetentionMoveDown"); down.direction < 0 {
		s.Candidates = append(s.Candidates, p.Candidate{Action: p.ActionDown, Step: e.step(down.to)})
	}
	// Same valuation, margin, horizon, historical prices and priors as E.
	params := p.DefaultParams()
	params.ValueUSD, params.MarginUSD = .005, .0001
	params.NewTokensPerRequest, params.OutputPerRequest = 0, 1
	trace := e.memory.Decide(s, params, e.priors)
	signal, ready := e.guard.evidence(in.Calls, d.Tests)
	gate := protect(trace, signal, ready, params.MarginUSD)
	gate.Pending, gate.ReadBatches = len(e.guard.pending), e.guard.reads
	if valid == 0 {
		gate.Applied, gate.Reason = p.ActionKeep, "unattributed_or_environment"
	}
	d.Trace, d.Guard, d.Reason = &trace, &gate, gate.Reason
	if gate.Applied == p.ActionDown {
		// A repeated pair of inspections cannot spend the same evidence twice.
		e.guard.reads = 0
	} else if gate.Applied == p.ActionEffortUp || s.Held.Rung == 0 {
		e.guard.resetReads()
	}
	switch gate.Applied {
	case p.ActionEffortUp:
		return "RetentionMoveUp"
	case p.ActionDown:
		return "RetentionMoveDown"
	default:
		return "RetentionMoveKeep"
	}
}
