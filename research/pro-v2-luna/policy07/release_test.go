package main

import (
	p "pro/sessionpolicy"
	"testing"
)

func TestVetoOnly(t *testing.T) {
	trace := p.Trace{Chosen: p.ActionKeep, Rule: "down_needs_a_reason", Actions: map[string]p.Terms{
		p.ActionKeep: {U: .00292}, p.ActionDown: {U: .00302},
	}}
	check := func(ready bool, want string) {
		t.Helper()
		old := trace.Chosen
		got := protect(trace, "passed_test", ready, .0001)
		if got.Applied != want || trace.Chosen != old || got.Official != old {
			t.Fatalf("%+v, wanted %s", got, want)
		}
	}
	check(true, p.ActionDown)
	check(false, p.ActionKeep)
	trace.Rule = "another_guard"
	check(true, p.ActionKeep)
	trace.Rule = "down_needs_a_reason"
	trace.Actions[p.ActionDown] = p.Terms{U: .003019}
	check(true, p.ActionKeep)
	trace.Actions[p.ActionDown] = p.Terms{U: .004}
	trace.Chosen = p.ActionEffortUp
	check(true, p.ActionEffortUp)
	trace.Chosen = p.ActionKeep
	delete(trace.Actions, p.ActionDown)
	check(true, p.ActionKeep)
}

func TestFreshBatches(t *testing.T) {
	g := codingState{}
	zero := 0
	read := func(k, v string) Call {
		return Call{Activity: Activity{Key: k, Kind: "read", Result: v}, Code: &zero, Issue: "normal"}
	}
	first, second := read("a", "1"), read("b", "2")
	if _, ok := g.evidence([]Call{first, second}, nil); ok || g.reads != 1 {
		t.Fatal("one batch counted twice")
	}
	if _, ok := g.evidence([]Call{read("a", "2")}, nil); ok || g.reads != 0 {
		t.Fatal("repeated probe counted")
	}
	if _, ok := g.evidence([]Call{read("c", "3")}, nil); ok {
		t.Fatal("one fresh read")
	}
	if _, ok := g.evidence([]Call{read("d", "4")}, nil); !ok {
		t.Fatal("two fresh reads")
	}
	first.Barrier = "truncated"
	if _, ok := g.evidence([]Call{first}, nil); ok || g.reads != 0 {
		t.Fatal("barrier")
	}
}

func TestFailedScopes(t *testing.T) {
	var g codingState
	zero, one := 0, 1
	check := func(keys []string, success, want bool) {
		t.Helper()
		var calls []Call
		var tests []string
		for _, key := range keys {
			call := Call{Activity: Activity{Key: key, Kind: "test", Result: "out"}, Runner: true, Code: &zero, Issue: "normal"}
			test := p.TestPass
			if !success {
				call.Code = &one
				call.Issue = "error"
				test = p.TestFail
			}
			calls = append(calls, call)
			tests = append(tests, test)
		}
		if why, got := g.evidence(calls, tests); got != want {
			t.Fatalf("%v => %s", keys, why)
		}
	}
	check([]string{"a", "b"}, false, false)
	check([]string{"c"}, true, false)
	check([]string{"a"}, true, false)
	check([]string{"b"}, true, true)
	check([]string{"b"}, true, false)
}
