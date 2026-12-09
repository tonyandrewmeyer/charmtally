"""Rule-based scoring (PLAN.md §C).

For each absent feature, emit `not-applicable | worth-considering | clear-gap`
plus a one-line rationale. Default for unmatched cases is `not-applicable`
with rationale "no rule fired" so the dashboard can filter on it.

The rules are deterministic and explicit — easy to audit, easy to add to.
LLM refinement is a later optional pass (see PLAN.md §C "LLM-assisted").
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .metadata import CharmMeta

SCORE_NOT_APPLICABLE = "not-applicable"
SCORE_WORTH_CONSIDERING = "worth-considering"
SCORE_CLEAR_GAP = "clear-gap"


@dataclass(frozen=True)
class Score:
    """The score assigned to one charm/feature combination, with its rationale."""

    label: str
    rationale: str


def _is_present(features: dict[str, dict], name: str) -> bool:
    return bool(features.get(name, {}).get("present"))


def score_absent(
    feature_name: str,
    features: dict[str, dict],
    meta: CharmMeta,
    architecture: list[str] | None = None,
) -> Score:
    """Score a feature that is *absent* from the charm.

    `features` is the per-charm features dict from scan output, used so rules
    can reference *other* features' presence (e.g. "has integration tests but
    no jubilant"). `architecture` is the list of pattern names that matched
    the charm (see `catalogue.load_patterns`); used to suppress gap rules
    for charms that delegate the feature to a framework or shared reconcile.
    """
    architecture = architecture or []

    # Reactive charms (charms.reactive framework) predate ops; none of the
    # ops.* / pebble.* / charmlibs.* / jubilant.* features in the catalogue
    # apply. Short-circuit before any per-feature rule so the dashboard
    # doesn't suggest migrations that aren't even meaningful for this charm.
    if meta.is_reactive:
        return Score(
            SCORE_NOT_APPLICABLE,
            "reactive charm (charms.reactive framework) — ops feature catalogue does not apply",
        )

    # Legacy classic charms (pre-ops, hooks/ + charmhelpers/ layout) similarly
    # pre-date the ops framework. CALIBRATION #15: openstack-charmers
    # `charm-helpers` charms + a few IS-team legacy charms share this shape.
    if meta.is_legacy_classic:
        return Score(
            SCORE_NOT_APPLICABLE,
            "legacy classic charm (pre-ops hooks/ layout) — ops feature catalogue does not apply",
        )

    # Architecture-axis short-circuits (PLAN.md "Architecture axis").
    # A charm in the holistic family or using a component-graph framework
    # delegates event wiring (including pebble-ready) and status aggregation
    # to a shared reconcile / framework, so the per-feature absence rules
    # don't apply.
    if feature_name in ("ops.pebble-ready", "ops.collect-status"):
        if "component-graph" in architecture:
            return Score(
                SCORE_NOT_APPLICABLE,
                "component-graph charm (chisme / ops_sunbeam / coordinated_workers / paas_charm) "
                "— framework handles this",
            )
        if "reconcile-all" in architecture:
            return Score(
                SCORE_NOT_APPLICABLE,
                "reconcile-all charm — single handler bound to every event covers this",
            )
        if "reconcile" in architecture:
            return Score(
                SCORE_NOT_APPLICABLE,
                "reconcile-style charm — shared reconcile handler covers this",
            )
        if "unconditional-init" in architecture:
            return Score(
                SCORE_NOT_APPLICABLE,
                "unconditional-init charm — reconcile runs from __init__ on every event",
            )

    if feature_name.startswith("iface."):
        return _score_iface(feature_name, features, meta)

    if feature_name == "pebble.checks":
        if meta.has_containers:
            return Score(
                SCORE_WORTH_CONSIDERING,
                "K8s workload charm (has `containers:`) — pebble checks are the standard "
                "health-check mechanism",
            )
        return Score(SCORE_NOT_APPLICABLE, "not a K8s workload charm")

    if feature_name == "ops.pebble-custom-notice":
        if meta.has_containers:
            return Score(
                SCORE_WORTH_CONSIDERING,
                "K8s workload charm — custom notices let the workload signal events back to the "
                "charm",
            )
        return Score(SCORE_NOT_APPLICABLE, "not a K8s workload charm")

    if feature_name == "ops.pebble-ready":
        if meta.has_containers:
            return Score(
                SCORE_CLEAR_GAP,
                "K8s workload charm with no pebble-ready handler — almost certainly missing setup "
                "logic",
            )
        return Score(SCORE_NOT_APPLICABLE, "not a K8s workload charm")

    if feature_name == "ops.relation-app-data":
        non_peer = [r for r in meta.relations if r.role != "peers"]
        if non_peer:
            return Score(
                SCORE_WORTH_CONSIDERING,
                f"charm has {len(non_peer)} provides/requires relations — app-scope data is the "
                "canonical bag",
            )
        return Score(SCORE_NOT_APPLICABLE, "no provides/requires relations")

    if feature_name == "ops.collect-status":
        # Direct status assignment is the strongest signal: the charm is already
        # setting status but bypassing the collect-status machinery.
        if _is_present(features, "ops.status-set-directly"):
            return Score(
                SCORE_CLEAR_GAP,
                "charm sets status directly — migrate to collect-status for proper status "
                "aggregation",
            )
        # PLAN.md: "Has active relations but no CollectAppStatusEvent" → clear gap.
        # Read "active relations" as having any provides/requires/peers — most
        # non-trivial charms qualify.
        if meta.relations:
            return Score(
                SCORE_CLEAR_GAP,
                "charm has integrations — collect-status is the right way to aggregate status "
                "across handlers",
            )
        return Score(
            SCORE_WORTH_CONSIDERING,
            "small charm — collect-status is still good practice but lower-priority",
        )

    if feature_name == "ops.secrets":
        # CALIBRATION #13: Juju 3.3+ `type: secret` config options ARE
        # using the Juju secrets API — the operator creates a Juju secret
        # out-of-band, the charm reads `self.config[name]` and Juju
        # transparently resolves the URI to the secret content. No
        # `model.get_secret(...)` call needed.
        typed = set(meta.secret_typed_config)
        secret_like = set(meta.secret_like_config)
        if secret_like and secret_like <= typed:
            return Score(
                SCORE_NOT_APPLICABLE,
                "all secret-like config options declare `type: secret` — uses Juju secrets API",
            )
        if secret_like and typed:
            still_plain = sorted(secret_like - typed)
            names = ", ".join(still_plain[:3])
            suffix = "…" if len(still_plain) > 3 else ""
            return Score(
                SCORE_WORTH_CONSIDERING,
                f"some secret-like options still plain-typed ({names}{suffix}); rest already use "
                "`type: secret`",
            )
        if secret_like:
            names = ", ".join(sorted(secret_like)[:3])
            suffix = "…" if len(secret_like) > 3 else ""
            return Score(
                SCORE_CLEAR_GAP,
                f"config has secret-like options ({names}{suffix}) — should use Juju secrets API",
            )
        return Score(SCORE_NOT_APPLICABLE, "no obviously sensitive config options")

    if feature_name == "jubilant.integration-tests":
        if features.get("testing.zaza", {}).get("present"):
            return Score(
                SCORE_WORTH_CONSIDERING,
                "integration tests are zaza-driven (tests/tests.yaml) — jubilant is the "
                "charm-tech harness for new suites",
            )
        if meta.has_integration_tests:
            return Score(
                SCORE_WORTH_CONSIDERING,
                "charm has tests/integration/ but no jubilant import — likely using older "
                "harness/pytest-operator",
            )
        return Score(SCORE_NOT_APPLICABLE, "no integration tests present")

    if feature_name == "testing.zaza":
        return Score(SCORE_NOT_APPLICABLE, "descriptive signal — no tests/tests.yaml found")

    if feature_name.startswith("testing.juju-"):
        # Which Juju a charm is tested on is reported, not recommended: a
        # charm missing from `testing.juju-2` is not being told to test on 2.9.
        return Score(
            SCORE_NOT_APPLICABLE, "descriptive signal — CI not seen installing this Juju version"
        )

    if feature_name == "testing.concierge":
        # Only a charm with integration tests has an environment to provision,
        # and the signal is read from the repo's CI rather than the charm's
        # own tree — so a charm with no `tests/integration/` is not being
        # told to adopt anything.
        if meta.has_integration_tests:
            return Score(
                SCORE_WORTH_CONSIDERING,
                "charm has tests/integration/ but its CI provisions Juju by hand — concierge "
                "declares the environment instead, and is what the charm-tech workflows assume",
            )
        return Score(SCORE_NOT_APPLICABLE, "no integration tests to provision an environment for")

    if feature_name == "ops.typed-config.params":
        # A breakdown row rather than a recommendation: a charm that types
        # neither half is `ops.typed-config`'s finding, and a charm with no
        # actions has nothing to type here — which the scan cannot see, so
        # absence is reported rather than scored either way.
        return Score(
            SCORE_NOT_APPLICABLE,
            "typed action parameters are reported, not scored — the charm may have no actions",
        )

    if feature_name == "ops.typed-config.handled-errors":
        # Only meaningful for a charm that calls the typed-data API at all;
        # for anything else the absence is `ops.typed-config`'s finding, not
        # a second one.
        if _is_present(features, "ops.typed-config"):
            return Score(
                SCORE_WORTH_CONSIDERING,
                "typed config/params loaded with the default `errors='raise'` — a bad value puts "
                "the unit in error and blocks every later hook; pass errors='blocked' "
                "(or 'fail' for actions) to report it as a status instead",
            )
        return Score(SCORE_NOT_APPLICABLE, "charm does not use the typed config/params API")

    if feature_name == "ops.tracing.manual":
        # A charm without `ops[tracing]` cannot emit a span at all, so its
        # absence here is `ops.tracing`'s finding rather than a second one.
        if _is_present(features, "ops.tracing"):
            return Score(
                SCORE_WORTH_CONSIDERING,
                "tracing is enabled but nothing in src/ is instrumented — ops traces the hook "
                "and its own Juju calls, so workload calls and long-running loops are the spans "
                "still missing from the trace",
            )
        return Score(SCORE_NOT_APPLICABLE, "charm does not depend on ops[tracing]")

    if feature_name == "ops.stored-state":
        # Special case: presence is a flag for *migration away from*. Absence
        # is the desired state.
        return Score(
            SCORE_NOT_APPLICABLE, "absence is desirable — StoredState is discouraged for new code"
        )

    return Score(SCORE_NOT_APPLICABLE, "no rule defined for this feature")


# The interfaces that make a charm the *other end* of an `iface.*` feature:
# Prometheus is not missing a metrics endpoint, it is what one is for. Keyed
# by feature; each entry is (role, interfaces) on the charm being scored.
# `cos_agent` on the requires side is grafana-agent / opentelemetry-collector,
# which collect all three COS signals on behalf of the charms around them.
_INGRESS_INTERFACES = frozenset({
    "ingress",
    "ingress_per_unit",
    "traefik_route",
    "haproxy-route",
    "haproxy-route-tcp",
    "nginx-route",
    "istio_ingress_route",
})
_IFACE_PROVIDERS: dict[str, tuple[tuple[str, frozenset[str]], ...]] = {
    "iface.ingress": (("provides", _INGRESS_INTERFACES),),
    "iface.metrics": (("requires", frozenset({"prometheus_scrape", "cos_agent"})),),
    "iface.logs": (
        ("provides", frozenset({"loki_push_api"})),
        ("requires", frozenset({"cos_agent"})),
    ),
    "iface.dashboards": (("requires", frozenset({"grafana_dashboard", "cos_agent"})),),
    "iface.tracing": (("provides", frozenset({"tracing", "otlp"})),),
    "iface.tls": (("provides", frozenset({"tls-certificates"})),),
}

# (signal, the interface a K8s charm sends it over). A machine charm sends
# metrics, logs and dashboards over `cos_agent` instead; traces always go over
# `tracing`, which is also how the agent's own tracing pipeline is fed.
_IFACE_OBSERVABILITY = {
    "iface.metrics": ("metrics", "prometheus_scrape"),
    "iface.logs": ("logs", "loki_push_api"),
    "iface.dashboards": ("dashboards", "grafana_dashboard"),
    "iface.tracing": ("traces", "tracing"),
}

# Charms that exist to be someone else's relation partner in a test.
# Matched on the declared charm name; see `ceilings._TEST_FIXTURES`.
_TEST_FIXTURE_NAMES = frozenset({"any-charm"})


def _score_iface(feature_name: str, features: dict[str, dict], meta: CharmMeta) -> Score:
    """Score a missing standard integration (`iface.*`).

    Only ingress, the four observability signals and TLS are ever a gap, and
    only for a charm with a visible workload: a container, or a machine charm
    that opens a port. Not for subordinates, test fixtures, or the charm on
    the other end of the integration (see `_IFACE_PROVIDERS`).
    Object storage and identity are descriptive: whether a workload wants
    them is a fact about the workload, and the metadata cannot tell us.
    """
    if feature_name not in _IFACE_PROVIDERS:
        return Score(
            SCORE_NOT_APPLICABLE,
            "descriptive signal — not every workload needs this integration",
        )
    if meta.charm_name in _TEST_FIXTURE_NAMES:
        return Score(SCORE_NOT_APPLICABLE, "test fixture charm")
    if meta.is_subordinate:
        return Score(
            SCORE_NOT_APPLICABLE, "subordinate charm — integrations belong to its principal"
        )
    # `is_workload_less` cannot answer this: it calls every machine charm
    # workload-less, systemd services included. A container or an opened port
    # is the evidence there is something to observe and reach. A machine
    # charm running a workload that listens on nothing reads as not-applicable.
    if not (meta.has_containers or _is_present(features, "ops.open-ports")):
        return Score(
            SCORE_NOT_APPLICABLE,
            "no container and no opened ports — no visible workload to integrate",
        )
    for role, interfaces in _IFACE_PROVIDERS[feature_name]:
        hit = next(
            (r for r in meta.relations if r.role == role and r.interface in interfaces), None
        )
        if hit is not None:
            return Score(
                SCORE_NOT_APPLICABLE,
                f"charm is the other end of this integration ({role} {hit.interface})",
            )

    observability = _IFACE_OBSERVABILITY.get(feature_name)
    if observability is not None:
        signal, interface = observability
        if not meta.has_containers and feature_name != "iface.tracing":
            interface = "cos_agent"
        return Score(
            SCORE_WORTH_CONSIDERING,
            f"workload charm with no way to send {signal} to COS — integrate via {interface}",
        )

    if feature_name == "iface.ingress":
        return Score(
            SCORE_WORTH_CONSIDERING,
            "charm serves network traffic but declares no ingress integration",
        )
    # iface.tls
    if _is_present(features, "iface.ingress"):
        return Score(SCORE_NOT_APPLICABLE, "TLS can be terminated at the charm's ingress")
    return Score(
        SCORE_WORTH_CONSIDERING,
        "charm serves network traffic with neither ingress nor a tls-certificates integration",
    )


def annotate_present(feature_name: str, meta: CharmMeta) -> Score | None:
    """For features whose *presence* warrants a note (e.g. StoredState migration)."""
    if feature_name == "ops.stored-state":
        return Score(
            SCORE_WORTH_CONSIDERING,
            "StoredState is discouraged — migrate to peer-relation data or external state",
        )
    return None
