// Copyright 2026 The OpenChoreo Authors
// SPDX-License-Identifier: Apache-2.0

package helm

import (
	"bytes"
	"os/exec"
	"strings"
	"testing"

	"github.com/google/go-cmp/cmp"
	"gopkg.in/yaml.v3"
)

// renderRCAMemoryEnv renders the RCA agent's ConfigMap and returns its incident
// memory settings, the MEMORY_* environment variables the agent reads. The test
// is skipped when helm is not installed.
func renderRCAMemoryEnv(t *testing.T, extraArgs ...string) map[string]string {
	t.Helper()

	helm, err := exec.LookPath("helm")
	if err != nil {
		t.Skip("helm is not installed; skipping the rendered RCA agent ConfigMap check")
	}

	args := append([]string{
		"template", "openchoreo", observabilityPlaneChart,
		"--namespace", "openchoreo-observability-plane",
		"--show-only", "templates/sre-agent/rca-agent-config.yaml",
		"--set", "observer.secretName=observer-secret",
		"--set", "observer.controlPlaneApiUrl=http://api.example.com",
		"--set", "observer.extraEnvs=null",
		"--set", "rca.openchoreoApiUrl=http://api.example.com",
		"--set", "rca.enabled=true",
	}, extraArgs...)

	var stderr bytes.Buffer
	cmd := exec.CommandContext(t.Context(), helm, args...)
	cmd.Stderr = &stderr
	rendered, err := cmd.Output()
	if err != nil {
		t.Fatalf("failed to render %s: %v\n%s", observabilityPlaneChart, err, stderr.String())
	}

	var configMap struct {
		Data map[string]string `yaml:"data"`
	}
	if err := yaml.Unmarshal(rendered, &configMap); err != nil {
		t.Fatalf("failed to parse the rendered ConfigMap: %v\n%s", err, rendered)
	}
	env := map[string]string{}
	for name, value := range configMap.Data {
		if strings.HasPrefix(name, "MEMORY_") {
			env[name] = value
		}
	}
	return env
}

func TestRCAConfigMap_MemoryOffByDefault(t *testing.T) {
	if diff := cmp.Diff(map[string]string{}, renderRCAMemoryEnv(t)); diff != "" {
		t.Errorf("memory settings mismatch (-want +got):\n%s", diff)
	}
}

func TestRCAConfigMap_MemoryEnabled(t *testing.T) {
	want := map[string]string{
		"MEMORY_ENABLED": "true",
		"MEMORY_RECORD":  "true",
		"MEMORY_TOP_K":   "3",
	}
	if diff := cmp.Diff(want, renderRCAMemoryEnv(t, "--set", "rca.memory.enabled=true")); diff != "" {
		t.Errorf("memory settings mismatch (-want +got):\n%s", diff)
	}
}

func TestRCAConfigMap_MemoryOverrides(t *testing.T) {
	got := renderRCAMemoryEnv(t,
		"--set", "rca.memory.enabled=true",
		"--set", "rca.memory.record=false",
		"--set", "rca.memory.topK=5",
		"--set", "rca.memory.embedding.model=text-embedding-3-small",
		"--set", "rca.memory.embedding.baseUrl=http://embeddings.example.com/v1",
	)
	want := map[string]string{
		"MEMORY_ENABLED":            "true",
		"MEMORY_RECORD":             "false",
		"MEMORY_TOP_K":              "5",
		"MEMORY_EMBEDDING_MODEL":    "text-embedding-3-small",
		"MEMORY_EMBEDDING_BASE_URL": "http://embeddings.example.com/v1",
	}
	if diff := cmp.Diff(want, got); diff != "" {
		t.Errorf("memory settings mismatch (-want +got):\n%s", diff)
	}
}
