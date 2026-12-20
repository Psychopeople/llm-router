// Compiled only in a disposable copy of the experiment 004 Go adapter.
// All choices, including alternative choices, come from Memory.Decide.
package main

import (
	c "pro/classification"
	p "pro/sessionpolicy"
	"reflect"
)

type Observation struct {
	Status    []string          `json:"parsed"`
	RawPassed int               `json:"parsed_pass"`
	RawFailed int               `json:"parsed_fail"`
	Accepted  int               `json:"valid_calls"`
	Proposals map[string]string `json:"proposals,omitempty"`
}

func observeTools(in Input) Observation {
	var v Observation
	for _, call := range in.Calls {
		if call.Issue == "normal" || call.Issue == "error" {
			v.Accepted++
		}
		status := ""
		switch c.TestRunStatusOf(call.Output) {
		case c.TestRunPassed:
			v.RawPassed++
			status = p.TestPass
		case c.TestRunFailed:
			v.RawFailed++
			status = p.TestFail
		}
		v.Status = append(v.Status, status)
	}
	return v
}

// These terms are checked on every candidate, even when the outer adapter
// holds the current effort because a tool was not attributable.
func target(t p.Trace) string {
	for k, a := range t.Actions {
		if t.Steps[k].Model != t.Held.Model || a.Cache != 0 || a.Friction != 0 || a.Hysteresis != 0 ||
			a.Latency != t.Actions[p.ActionKeep].Latency {
			panic("same-model terms changed")
		}
	}
	return t.Steps[t.Chosen].Effort
}

func probe(m *p.Memory, s p.Situation, calibrated p.Params, priors p.Priors, original p.Trace) map[string]string {
	defaults := p.DefaultParams()
	placeholder := p.DefaultPriors()
	valueMargin := calibrated
	valueMargin.ValueUSD, valueMargin.MarginUSD = defaults.ValueUSD, defaults.MarginUSD
	neutral := s
	neutral.Pace = ""
	// Change both token quantities and price units together. The historical
	// virtual output unit was a whole request, never one real output token.
	tariff := s
	tariff.Candidates = append([]p.Candidate(nil), s.Candidates...)
	tariff.Held.Prices = p.Prices{Input: .10 / 1e6, Output: .50 / 1e6, CacheRead: .01 / 1e6, CacheWrite: .125 / 1e6}
	for i := range tariff.Candidates {
		tariff.Candidates[i].Step.Prices = tariff.Held.Prices
	}
	unit := calibrated
	unit.NewTokensPerRequest, unit.OutputPerRequest = defaults.NewTokensPerRequest, defaults.OutputPerRequest
	out := map[string]string{
		"reference":    target(original),
		"value_margin": target(m.Decide(s, valueMargin, priors)),
		"prior":        target(m.Decide(s, calibrated, placeholder)),
		"no_pace":      target(m.Decide(neutral, calibrated, priors)),
		"tariff":       target(m.Decide(tariff, unit, priors)),
	}
	tariff.Pace = ""
	out["joint"] = target(m.Decide(tariff, defaults, placeholder))
	if !reflect.DeepEqual(original, m.Decide(s, calibrated, priors)) {
		panic("counterfactual modified the calibrated decision")
	}
	return out
}
