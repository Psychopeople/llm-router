// The unit of decision here is one completed tool batch, within a single Luna episode.
package main

import (
	"encoding/json"
	"os"
	c "pro/classification"
	p "pro/sessionpolicy"
	"time"
)

type ModelRef struct {
	Model, LoRAName, ReasoningEffort string
	Rung                             int
}
type OpenAIRouter struct{}

func identity(a ModelRef) string { return a.ReasoningEffort }
func (*OpenAIRouter) adjacentEffort(a ModelRef, direction int) (ModelRef, bool) {
	return ModelRef{}, false // explicit complete ladder
}

type Call struct {
	Issue, Output string
	Code          *int `json:"returncode"`
	Runner        bool `json:"test_runner"`
}
type Input struct {
	Kind                   string
	Calls                  []Call
	Prompt, Cached, Output int
	Micro                  int64
}
type Prior struct {
	Solved         int
	Nano, Requests float64
}
type Decision struct {
	Effort   string   `json:"effort"`
	Reason   string   `json:"reason"`
	Move     string   `json:"move"`
	Failures int      `json:"failures"`
	Streak   int      `json:"streak"`
	Tests    []string `json:"tests"`
	Trace    *p.Trace `json:"utility,omitempty"`
}

var refs = []ModelRef{{"gpt-6-luna", "", "low", 0}, {"gpt-6-luna", "", "medium", 1}, {"gpt-6-luna", "", "high", 2}}

type Engine struct {
	memory p.Memory
	held   *ModelRef
	streak int
	policy string
	costs  map[string]Prior
	priors p.Priors
}

func (e *Engine) step(ref ModelRef) p.Step {
	a := e.costs[ref.ReasoningEffort]
	// A virtual output unit is one whole expected request including its input/cache cost.
	return p.Step{Model: ref.Model, Effort: ref.ReasoningEffort, Rung: ref.Rung,
		Prices: p.Prices{Output: a.Nano / a.Requests / 1e9}}
}
func (e *Engine) move(op string) retentionMove {
	return new(OpenAIRouter).ladderMove(refs, *e.held, placeAt(e.held), op, true)
}
func (e *Engine) next(in Input) Decision {
	now := time.Now()
	d := Decision{Effort: "low", Reason: "opening", Move: "LadderMoveKeep", Tests: []string{}}
	if e.held == nil {
		if in.Kind != "opening" {
			panic("expected initial request")
		}
		e.held = &refs[0]
		e.memory.Begin(p.Instruction{At: now, Hash: "task"})
		return d
	}
	e.memory.Served(p.Usage{At: now, Model: e.held.Model, Effort: e.held.ReasoningEffort, PromptTokens: in.Prompt,
		CachedTokens: in.Cached, OutputTokens: in.Output, CostMicroUSD: in.Micro})
	d.Effort, d.Streak = e.held.ReasoningEffort, e.streak
	if in.Kind == "retry" {
		d.Reason = "format_retry"
		return d
	}
	if in.Kind != "tools" || len(in.Calls) == 0 {
		panic("missing tool batch")
	}
	passed, failed, valid := false, false, 0
	for _, call := range in.Calls {
		status := ""
		if call.Issue == "normal" || call.Issue == "error" {
			valid++
			if call.Issue == "error" {
				d.Failures++
			}
			if call.Runner && call.Code != nil {
				switch c.TestRunStatusOf(call.Output) {
				case c.TestRunFailed:
					if *call.Code != 0 {
						status = p.TestFail
						failed = true
					}
				case c.TestRunPassed:
					if *call.Code == 0 {
						status = p.TestPass
						passed = true
					}
				}
			}
		}
		d.Tests = append(d.Tests, status)
	}
	turn := p.Turn{ToolResults: len(in.Calls), ToolFailures: d.Failures}
	if failed {
		turn.Test = p.TestFail
	} else if passed && d.Failures == 0 {
		turn.Test = p.TestPass
	}
	e.memory.Observe(turn)
	if d.Failures > 0 {
		e.streak++
	} else {
		e.streak = 0
	}
	d.Streak = e.streak
	op := "RetentionMoveKeep"
	d.Reason = "hold"
	switch {
	case e.policy == "ladder":
		if failed || e.streak >= 2 || d.Failures >= 2 {
			op, d.Reason = "RetentionMoveUp", "repeated_errors"
			if failed {
				d.Reason = "failed_test"
			}
		} else if turn.Test == p.TestPass {
			op, d.Reason = "RetentionMoveDown", "passed_test"
		}
	case e.policy == "session":
		s := p.Situation{At: now, Held: e.step(*e.held), TopRung: 2, Complexity: "medium"}
		s.Candidates = []p.Candidate{{Action: p.ActionKeep, Step: s.Held}}
		if up := e.move("RetentionMoveUp"); up.direction > 0 {
			s.Candidates = append(s.Candidates, p.Candidate{Action: p.ActionEffortUp, Step: e.step(up.to)})
		}
		if down := e.move("RetentionMoveDown"); down.direction < 0 && turn.Test == p.TestPass {
			// A passed test permits a one-rung release to cheaper verification.
			s.Candidates = append(s.Candidates, p.Candidate{Action: p.ActionDown, Step: e.step(down.to)})
			s.Pace = p.PaceFaster
		}
		params := p.DefaultParams()
		params.ValueUSD, params.MarginUSD = .005, .0001
		params.NewTokensPerRequest, params.OutputPerRequest = 0, 1
		trace := e.memory.Decide(s, params, e.priors)
		d.Trace = &trace
		d.Reason = "utility_" + trace.Chosen
		switch trace.Chosen {
		case p.ActionEffortUp:
			op = "RetentionMoveUp"
		case p.ActionDown:
			op, d.Reason = "RetentionMoveDown", "passed_test"
		case p.ActionKeep:
		default:
			panic("unexpected action")
		}
	default:
		panic("unknown policy")
	}
	if valid == 0 {
		op, d.Reason = "RetentionMoveKeep", "unattributed_or_environment"
	}
	m := e.move(op)
	if m.direction != 0 {
		e.streak = 0
	}
	e.held = &refs[m.to.Rung]
	d.Move, d.Effort = m.ladder, e.held.ReasoningEffort
	e.memory.Begin(p.Instruction{At: now, Hash: "task", Continuity: p.Answer{Label: p.ContinuityContinues, Probability: 1}})
	return d
}

func main() {
	var e Engine
	e.policy = os.Args[1]
	b, err := os.ReadFile(os.Args[2])
	if err != nil {
		panic(err)
	}
	if err = json.Unmarshal(b, &e.costs); err != nil {
		panic(err)
	}
	e.priors = p.DefaultPriors()
	e.priors.CalibrationID = "routefm-100-profile-v1"
	for i, place := range []string{p.PlaceBottom, p.PlaceMiddle, p.PlaceTop} {
		a := e.costs[refs[i].ReasoningEffort]
		if a.Requests <= 0 || a.Solved <= 0 || a.Solved >= 100 {
			panic("bad prior")
		}
		e.priors.Success[place]["medium"] = float64(a.Solved) / 100
	}
	dec, enc := json.NewDecoder(os.Stdin), json.NewEncoder(os.Stdout)
	for {
		var in Input
		if dec.Decode(&in) != nil {
			return
		}
		if err := enc.Encode(e.next(in)); err != nil {
			panic(err)
		}
	}
}
