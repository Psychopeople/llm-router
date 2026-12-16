// Offline probe. The build wrapper supplies the unmodified pinned sessionpolicy package.
// The additional scores at tool boundaries are diagnostics only and never actuate.
package main

import (
	"encoding/json"
	"os"
	"time"

	p "probe/sessionpolicy"
)

type Boundary struct {
	Results, Failed     int
	Prompt, Hit, Output int
	Retry               bool
}

func main() {
	var episodes [][]Boundary
	if err := json.NewDecoder(os.Stdin).Decode(&episodes); err != nil {
		panic(err)
	}
	low := p.Step{Model: "gpt-6-luna", Rung: 0, Effort: "low",
		Prices: p.Prices{Input: 0.1e-6, CacheRead: 0.01e-6, CacheWrite: 0.125e-6, Output: 0.5e-6}}
	medium := low
	medium.Effort, medium.Rung = "medium", 1
	var all [][]p.Trace
	for _, episode := range episodes {
		memory := &p.Memory{}
		var traces []p.Trace
		results, failures := 0, 0
		for j, t := range episode {
			at := time.Unix(1_000_000_000+int64(j), 0)
			s := p.Situation{At: at, Held: low, TopRung: 2, Complexity: "medium",
				Candidates: []p.Candidate{{Action: p.ActionKeep, Step: low}, {Action: p.ActionEffortUp, Step: medium}}}
			if j == 0 {
				// There is no held step at the opening.
				traces = append(traces, memory.Unscored(p.Situation{At: at}))
				memory.Begin(p.Instruction{At: at, Hash: "opener"})
			} else {
				results += t.Results
				failures += t.Failed
				memory.Observe(p.Turn{ToolResults: results, ToolFailures: failures})
				traces = append(traces, memory.Decide(s, p.DefaultParams(), p.DefaultPriors()))
			}
			// Receipt for this request enters memory only AFTER its prediction.
			memory.Served(p.Usage{At: at, Model: low.Model, Effort: low.Effort, PromptTokens: t.Prompt,
				CachedTokens: t.Hit, OutputTokens: t.Output})
		}
		all = append(all, traces)
	}
	if err := json.NewEncoder(os.Stdout).Encode(all); err != nil {
		panic(err)
	}
}
