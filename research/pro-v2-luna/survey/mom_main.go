// Adapter for the pinned vLLM Semantic Router Balance recipe. No hand-coded score or bands.
package main

import (
	_ "embed"
	"encoding/json"
	"fmt"
	"github.com/vllm-project/semantic-router/src/semantic-router/pkg/config"
	"github.com/vllm-project/semantic-router/src/semantic-router/pkg/decision"
	"github.com/vllm-project/semantic-router/src/semantic-router/pkg/dsl"
	"os"
	"strings"
)

//go:embed recipe.dsl
var recipe string

type SignalResults struct {
	MatchedKeywordRules, MatchedDomainRules, MatchedFactCheckRules, MatchedUserFeedbackRules []string
	MatchedLanguageRules, MatchedContextRules, MatchedComplexityRules, MatchedModalityRules  []string
	MatchedAuthzRules, MatchedJailbreakRules, MatchedSafetyRules, MatchedPIIRules            []string
	MatchedTurnRelationRules, MatchedConversationRules, MatchedInputModalityRules            []string
	MatchedSystemOneRules, MatchedProjectionRules                                            []string
	SignalValues, SignalConfidences, ProjectionScores                                        map[string]float64
	SignalErrors                                                                             map[string]string
}

type Query struct {
	Values        map[string]float64
	Task          string
	Brief, Active bool
	Tokens        int
}

func route(q Query, profile config.RoutingProfile, engine *decision.DecisionEngine) map[string]any {
	sig := &SignalResults{SignalValues: q.Values, SignalConfidences: make(map[string]float64)}
	if q.Brief {
		sig.MatchedKeywordRules = []string{"brief_request"}
	}
	p := profile.Projections
	if len(p.Scores) != 1 || len(p.Mappings) != 1 {
		panic("wrong projections")
	}
	score := projectionScoreValue(p.Scores[0], sig)
	applyProjectionMapping(p.Mappings[0], score, sig)
	if len(sig.MatchedProjectionRules) != 1 {
		panic("invalid band")
	}
	band := strings.TrimPrefix(sig.MatchedProjectionRules[0], "effort_")
	// Translate the actual six scalar/choice outputs into rule references.
	system := []string{"task", "task:" + q.Task}
	for name, limit := range map[string]float64{"precise_facts": 0.8, "tool_use": 0.4, "correction": 0.6, "difficulty": 2, "needs:tools": 0.5} {
		if v, ok := q.Values["systemone:"+name]; !ok {
			panic(name)
		} else if v >= limit {
			system = append(system, name)
		}
	}
	signals := &decision.SignalMatches{SystemOneRules: system, ProjectionRules: sig.MatchedProjectionRules,
		KeywordRules: sig.MatchedKeywordRules, SignalValues: q.Values, SignalConfidences: sig.SignalConfidences,
		ConversationRules: []string{"has_tools"}}
	if q.Active {
		signals.ConversationRules = append(signals.ConversationRules, "tool_loop", "has_prior_answer")
	}
	if q.Tokens >= 200000 {
		signals.ContextRules = append(signals.ContextRules, "long_input")
	}
	result, err := engine.EvaluateDecisionsWithSignals(signals)
	if err != nil || result == nil || result.Decision == nil {
		panic(fmt.Sprint("unresolved recipe: ", err))
	}
	return map[string]any{"score": score, "band": band, "lane": result.Decision.Name}
}

func main() {
	cfg, errs := dsl.Compile(recipe)
	if len(errs) > 0 {
		panic(fmt.Sprint(errs))
	}
	for _, rec := range cfg.Recipes {
		if string(rec.Name) != "balance" {
			continue
		}
		profile := rec.Profile
		eng := decision.NewDecisionEngine(profile.Decisions, config.RoutingStrategyPriority)
		in, out := json.NewDecoder(os.Stdin), json.NewEncoder(os.Stdout)
		for {
			var query Query
			if err := in.Decode(&query); err != nil {
				return
			}
			if err := out.Encode(route(query, profile, eng)); err != nil {
				panic(err)
			}
		}
	}
	panic("missing balance recipe")
}
