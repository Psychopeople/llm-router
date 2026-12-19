// Link with the six pinned AWF router source files. All route ranking is upstream.
package main

import (
	"encoding/json"
	"fmt"
	"io"
	"math"
	"os"
	"strings"
)

// As declared by upstream main.go, which this direct adapter replaces.
const version = "0.6.1"

type inquiry struct {
	Text       string  `json:"text"`
	Difficulty float64 `json:"difficulty"`
}

func main() {
	if len(os.Args) != 2 {
		panic("need the official cost-balanced.json")
	}
	data, err := os.ReadFile(os.Args[1])
	if err != nil {
		panic(err)
	}
	t, err := ParseTable(data)
	if err != nil {
		panic(err)
	}
	if t.Profile != (Profile{GoalCost, ModeBalanced}) || t.LabelCells() != 240 {
		panic("unexpected routing table")
	}
	// These numbers are only for audit, never for choosing a target.
	var audit struct {
		Rankings []struct {
			AppliesTo []string `json:"applies_to"`
		} `json:"rankings"`
	}
	if err := json.Unmarshal(data, &audit); err != nil {
		panic(err)
	}
	ranking := make(map[string]int)
	for index, r := range audit.Rankings {
		for _, key := range r.AppliesTo {
			ranking[key] = index
		}
	}
	offers := make([]ModelCandidate, 0)
	for _, p := range t.Pairs {
		if !strings.HasPrefix(p.Model, "openai/") {
			continue
		}
		switch p.Effort {
		case EffortLow, EffortMedium, EffortHigh:
			offers = append(offers, ModelCandidate{Model: p.Model, Effort: p.Effort, ID: fmt.Sprint(len(offers))})
		}
	}
	decoder := json.NewDecoder(os.Stdin)
	encoder := json.NewEncoder(os.Stdout)
	for {
		var in inquiry
		if err := decoder.Decode(&in); err == io.EOF {
			return
		} else if err != nil {
			panic(err)
		}
		if in.Difficulty < 0 || in.Difficulty > 4 || strings.TrimSpace(in.Text) == "" {
			panic("invalid Vela score or issue")
		}
		labels := InferLabels(in.Text)
		labels.TaskComplexity = TaskComplexities[int(math.Round(in.Difficulty))]
		conversation := []Message{{Role: RoleUser, Parts: []Part{{Text: &in.Text}}}}
		route, err := t.Route(&RouteRequest{
			Classification: &ClassifierOutput{Labels: labels, Mode: RecommendBalanced},
			Conversation:   conversation,
			Models:         offers,
			Objective:      &t.Profile,
		})
		if err != nil {
			panic(err)
		}
		p := route.RankedChoices[0].Pair()
		if err := encoder.Encode(map[string]any{
			"effort": p.Effort, "reason": "cost_balanced", "label": labels.Key(),
			"source_pair": p.String(), "ranking": ranking[labels.Key()],
			"position": t.positions[labels.Key()][p], "difficulty": in.Difficulty,
		}); err != nil {
			panic(err)
		}
	}
}
