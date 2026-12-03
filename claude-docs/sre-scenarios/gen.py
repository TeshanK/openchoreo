#!/usr/bin/env python3
"""Generate the binding manifests for the SRE agent test scenarios.

Writes base/bindings-clean.yaml and scenarios/*.yaml. Every binding a scenario touches
is written in full (all of the component's alert rules listed), because kubectl apply
drops fields that were in the last apply, and an alert rule left out of a binding
falls back to the trait default `enabled: true`.

Run: python3 -I gen.py   (from any directory)
"""
import copy
import os

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
CHANNEL = "sre-scenarios-webhook"
PROJECT = "gcp-microservice-demo"

# Alert rules attached in base/components-with-alerts.yaml, per component.
RULES = {
    "frontend": ["frontend-rpc-unavailable", "frontend-cart-unavailable", "frontend-cpu-noise"],
    "recommendation": ["recommendation-high-cpu"],
    "cart": ["cart-high-memory"],
    "checkout": ["checkout-order-confirmation-failed"],
    "productcatalog": [],
    "currency": [],
    "email": [],
}

# Changing only a workloadOverrides env var does not roll the pods (the env lives in a
# ConfigMap, see openchoreo#1634), so env-override faults also nudge the CPU request.
RESTART_NUDGE = {"resources": {"requests": {"cpu": "60m"}, "limits": {"cpu": "250m"}}}


def rule_config(enabled: bool) -> dict:
    cfg = {"enabled": enabled, "actions": {"notifications": {"channels": [CHANNEL]}}}
    if enabled:
        cfg["actions"]["incident"] = {"enabled": True, "triggerAiRca": True}
    return cfg


def binding(comp: str, enabled_rules=(), **spec_extra) -> dict:
    spec = {
        "owner": {"projectName": PROJECT, "componentName": comp},
        "environment": "development",
    }
    if RULES[comp]:
        spec["traitEnvironmentConfigs"] = {r: rule_config(r in enabled_rules) for r in RULES[comp]}
    spec.update(spec_extra)
    return {
        "apiVersion": "openchoreo.dev/v1alpha1",
        "kind": "ReleaseBinding",
        "metadata": {"name": f"{comp}-development", "namespace": "default"},
        "spec": spec,
    }


def redis_binding(**spec_extra) -> dict:
    spec = {
        "owner": {"projectName": PROJECT, "resourceName": "redis"},
        "environment": "development",
        "retainPolicy": "Delete",
    }
    spec.update(spec_extra)
    return {
        "apiVersion": "openchoreo.dev/v1alpha1",
        "kind": "ResourceReleaseBinding",
        "metadata": {"name": "redis-development", "namespace": "default"},
        "spec": spec,
    }


def env_override(key: str, value: str) -> dict:
    return {"workloadOverrides": {"container": {"env": [{"key": key, "value": value}]}}}


def resources(cpu=None, memory=None) -> dict:
    q = {}
    if cpu:
        q["cpu"] = cpu
    if memory:
        q["memory"] = memory
    return {"resources": {"requests": dict(q), "limits": dict(q)}}


# name -> (header comment, list of manifests)
SCENARIOS = {
    "02-recommendation-cpu-starved": (
        "Recommendation CPU request and limit cut to 10m.\n"
        "Alert: recommendation-high-cpu. Expected origin: recommendation binding CPU limit.",
        [binding("recommendation", ["recommendation-high-cpu"],
                 componentTypeEnvironmentConfigs=resources(cpu="10m"))],
    ),
    "03-cart-memory-pressure": (
        "Cart memory request 64Mi, limit 80Mi (cart idles at ~54Mi, so ~68% of the limit).\n"
        "Alert: cart-high-memory. Expected origin: cart binding memory limit.",
        [binding("cart", ["cart-high-memory"],
                 componentTypeEnvironmentConfigs={"resources": {
                     "requests": {"memory": "64Mi"}, "limits": {"memory": "80Mi"}}})],
    ),
    "04-productcatalog-scaled-to-zero": (
        "productcatalog scaled to replicas: 0.\n"
        "Alert: frontend-rpc-unavailable. Expected origin: productcatalog replicas 0 (frontend is a victim).",
        [binding("productcatalog", componentTypeEnvironmentConfigs={"replicas": 0}),
         binding("frontend", ["frontend-rpc-unavailable"])],
    ),
    "05-email-undeployed": (
        "email binding set to state: Undeploy. checkout's email connection goes pending, its Deployment\n"
        "is re-rendered without EMAIL_SERVICE_ADDR and it crash-loops (panic at startup), so orders fail.\n"
        "Alert: frontend-rpc-unavailable. Expected origin: email undeployed (checkout and frontend are victims).",
        [binding("email", state="Undeploy"),
         binding("frontend", ["frontend-rpc-unavailable"])],
    ),
    "06-redis-oomkilled": (
        "Managed Redis (valkey) memory limit cut to 2Mi, so the container is killed while starting and\n"
        "crash-loops (valkey idles at ~3Mi, so 4Mi was not enough to break it).\n"
        "Alert: frontend-cart-unavailable. Expected origin: redis Resource binding memory (cart and frontend are victims).",
        [redis_binding(resourceTypeEnvironmentConfigs={"memory": "2Mi"}),
         binding("frontend", ["frontend-cart-unavailable"])],
    ),
    "07-productcatalog-oomkilled": (
        "productcatalog memory request and limit cut to 5Mi, so it crash-loops OOMKilled\n"
        "(it idles at 8-9Mi, so 10Mi was not enough to break it).\n"
        "Alert: frontend-rpc-unavailable. Expected origin: productcatalog binding memory limit.",
        [binding("productcatalog", componentTypeEnvironmentConfigs=resources(memory="5Mi")),
         binding("frontend", ["frontend-rpc-unavailable"])],
    ),
    "08-currency-wrong-port": (
        "currency PORT overridden to 7001 while its endpoint stays on 7000.\n"
        "Alert: frontend-rpc-unavailable. Expected origin: currency binding PORT override.",
        [binding("currency", **env_override("PORT", "7001"),
                 componentTypeEnvironmentConfigs=copy.deepcopy(RESTART_NUDGE)),
         binding("frontend", ["frontend-rpc-unavailable"])],
    ),
    # 09 runs in two phases (run.sh): fault with the alert off, reset, then the alert on.
    "09-resolved-before-rca-fault": (
        "Phase 1 of 09: scenario 08's fault, with every alert still off.",
        [binding("currency", **env_override("PORT", "7001"),
                 componentTypeEnvironmentConfigs=copy.deepcopy(RESTART_NUDGE))],
    ),
    "09-resolved-before-rca-alert": (
        "Phase 2 of 09, applied after the fault is reverted: enable the alert so it fires on past logs.\n"
        "Alert: frontend-rpc-unavailable. Expected: currency PORT override, reported as since resolved.",
        [binding("frontend", ["frontend-rpc-unavailable"])],
    ),
    "10-noisy-cpu-threshold": (
        "Negative control: no fault, the alert threshold (CPU > 1%) fires on normal load.\n"
        "Alert: frontend-cpu-noise. Expected: no fault found; threshold too low / insufficient_data.",
        [binding("frontend", ["frontend-cpu-noise"])],
    ),
}


def write(path: str, header: str, docs: list) -> None:
    lines = ["# GENERATED by gen.py, edit that instead."]
    lines += [f"# {line}" for line in header.splitlines()]
    body = "---\n".join(yaml.safe_dump(d, sort_keys=False, default_flow_style=False) for d in docs)
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n---\n" + body)


def main() -> None:
    clean = [binding(c) for c in RULES] + [redis_binding()]
    write(os.path.join(HERE, "base", "bindings-clean.yaml"),
          "Baseline: no faults, every scenario alert disabled. `run.sh reset` applies this.", clean)
    os.makedirs(os.path.join(HERE, "scenarios"), exist_ok=True)
    for name, (header, docs) in SCENARIOS.items():
        write(os.path.join(HERE, "scenarios", f"{name}.yaml"), header, docs)


if __name__ == "__main__":
    main()
