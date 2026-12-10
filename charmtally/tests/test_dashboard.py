"""Tests for the dashboard rendering — focused on the low-count
precision-floor annotation added with the scan-detector follow-ups."""

from __future__ import annotations

import json

from .. import catalogue
from ..catalogue import Detector, Feature
from ..dashboard import (
    _evidence_index,
    _feature_definition_lines,
    _integration_view,
    _note_paragraphs,
    _ops_cohort,
    _ops_cohort_order,
    render,
)


def _empty_meta() -> dict:
    return {
        "has_containers": False,
        "is_reactive": False,
        "is_legacy_classic": False,
        "is_subordinate": False,
        "is_workload_less": False,
        "architecture": [],
        "charm_name": None,
        "charmcraft_plugins": [],
        "bases": [],
        "min_juju_version": None,
        "max_juju_version": None,
        "library_count": 0,
        "provides_own_library": False,
        "has_terraform_module": False,
        "tooling": [],
    }


def _charm(
    name: str,
    *,
    present_features: set[str],
    all_features: list[str],
    team: str = "team-a",
    gaps: set[str] = frozenset(),  # type: ignore[assignment]
    meta: dict | None = None,
) -> dict:
    feats: dict[str, dict] = {}
    for fname in all_features:
        if fname in present_features:
            score = "present"
        elif fname in gaps:
            score = "clear-gap"
        else:
            score = "not-applicable"
        feats[fname] = {
            "present": fname in present_features,
            "evidence": [],
            "score": score,
            "rationale": "",
        }
    feats["__meta__"] = {**_empty_meta(), **(meta or {})}
    return {"name": name, "team": team, "repo_url": f"https://x/{name}", "features": feats}


def _feature(name: str, *, expected_rare: bool = False) -> Feature:
    return Feature(
        name=name,
        library="ops",
        summary="s",
        scope="src",
        detectors=(Detector(kind="regex", config={"pattern": "x"}),),
        expected_rare=expected_rare,
    )


def test_low_count_marker_appears_when_present_below_floor() -> None:
    """A feature held by < 5 charms gets the ⚠ marker in the feature view."""
    feats = [_feature("rare-thing")]
    charms = [
        _charm(
            f"c{i}",
            present_features=({"rare-thing"} if i < 2 else set()),
            all_features=["rare-thing"],
        )
        for i in range(10)
    ]
    html = render({c["name"]: c for c in charms}, feats)
    assert 'class="low-count"' in html


def test_low_count_marker_absent_when_at_or_above_floor() -> None:
    """At the floor (5 hits) the marker should not appear."""
    feats = [_feature("common-thing")]
    charms = [
        _charm(
            f"c{i}",
            present_features=({"common-thing"} if i < 5 else set()),
            all_features=["common-thing"],
        )
        for i in range(10)
    ]
    html = render({c["name"]: c for c in charms}, feats)
    assert 'class="low-count"' not in html


def test_expected_rare_suppresses_low_count_marker() -> None:
    """A feature with `expected_rare: true` doesn't get the marker even at 0 hits."""
    feats = [_feature("genuinely-rare", expected_rare=True)]
    charms = [
        _charm(f"c{i}", present_features=set(), all_features=["genuinely-rare"]) for i in range(10)
    ]
    html = render({c["name"]: c for c in charms}, feats)
    assert 'class="low-count"' not in html


# ── Pairs view (k8s/machine pair detection) ──────────────────────────────────


def test_pairs_view_absent_when_no_pairs_passed() -> None:
    """Without pairs= the Pairs section and nav link are not in the page."""
    feats = [_feature("f1")]
    charms = [_charm("c1", present_features={"f1"}, all_features=["f1"])]
    html = render({c["name"]: c for c in charms}, feats)
    assert 'id="pairs-view"' not in html
    assert "Pairs</a>" not in html


def test_pairs_view_renders_when_pairs_passed() -> None:
    feats = [_feature("f1")]
    charms = [_charm("c1", present_features={"f1"}, all_features=["f1"])]
    pairs = [
        {
            "root": "postgresql",
            "k8s_name": "postgresql-k8s",
            "machine_name": "postgresql",
            "k8s_repo_url": "https://x/p-k8s",
            "machine_repo_url": "https://x/p",
            "confidence": "high",
            "same_repo": False,
            "sharing_mechanism": "charmlib",
        },
    ]
    html = render({c["name"]: c for c in charms}, feats, pairs=pairs)
    assert 'id="pairs-view"' in html
    assert "postgresql-k8s" in html
    assert ">charmlib</span>" in html


def test_pairs_view_renders_each_sharing_mechanism() -> None:
    """All three values reach the page as their own chip, copy-paste included."""
    feats = [_feature("f1")]
    charms = [_charm("c1", present_features={"f1"}, all_features=["f1"])]

    def _pair(root: str, mechanism: str) -> dict:
        return {
            "root": root,
            "k8s_name": f"{root}-k8s",
            "machine_name": root,
            "k8s_repo_url": f"https://x/{root}-k8s",
            "machine_repo_url": f"https://x/{root}",
            "confidence": "high",
            "same_repo": mechanism == "shared-src",
            "sharing_mechanism": mechanism,
        }

    pairs = [
        _pair("alpha", "charmlib"),
        _pair("beta", "shared-src"),
        _pair("gamma", "copy-paste"),
    ]
    html = render({c["name"]: c for c in charms}, feats, pairs=pairs)
    assert ">charmlib</span>" in html
    assert ">shared-src</span>" in html
    assert ">copy-paste</span>" in html


# ── filter bars ──────────────────────────────────────────────────────────────
#
# The bars are driven entirely by markup the JS reads back — `data-filter-bar`
# on the bar, facet-derived buttons/options, and one data- attribute per
# filterable axis on each row. These assert the contract between the two
# halves; the behaviour on top of it is plain DOM code.


def test_charm_rows_carry_every_filterable_axis() -> None:
    feats = [_feature("f1"), _feature("f2")]
    charm = _charm(
        "sub-charm",
        present_features={"f1"},
        gaps={"f2"},
        all_features=["f1", "f2"],
        team="Data Platform",
        meta={
            "is_subordinate": True,
            "provides_own_library": True,
            "has_containers": True,
            "charmcraft_plugins": ["charm"],
            "bases": ["24.04"],
            "tooling": ["tox"],
        },
    )
    html = render({"sub-charm": charm}, feats)

    assert 'data-flags="lib-provider subordinate"' in html
    assert 'data-team="Data Platform"' in html
    assert 'data-tooling="tox"' in html
    assert 'data-features="f1"' in html
    assert 'data-gaps="f2"' in html
    assert 'data-shape="k8s"' in html
    assert 'data-status="has-gaps"' in html
    # `stack:` search matches plugin / base / tooling text, not just the name.
    assert 'data-stack="k8s charm 24.04 tox"' in html


def test_filter_facets_are_populated_from_the_corpus() -> None:
    feats = [_feature("f1")]
    charms = [
        _charm(
            "a",
            present_features={"f1"},
            all_features=["f1"],
            team="Observability",
            meta={"tooling": ["tox"]},
        ),
        _charm(
            "b", present_features=set(), all_features=["f1"], team="", meta={"tooling": ["just"]}
        ),
    ]
    html = render({c["name"]: c for c in charms}, feats)

    assert '<option value="Observability">' in html
    assert '<option value="(no team)">' in html  # charms with no owner stay filterable
    assert '<option value="tox">' in html
    assert '<option value="just">' in html
    # The architecture taxonomy is fixed, not corpus-derived: a bucket with no
    # charms this week still gets a button so the bar doesn't shift about.
    assert '<button data-value="reconcile-all"' in html
    assert '<button data-value="component-graph"' in html


def test_feature_and_team_rows_carry_filter_attributes() -> None:
    feats = [_feature("used"), _feature("unused")]
    charms = [
        _charm("a", present_features={"used"}, gaps={"unused"}, all_features=["used", "unused"]),
    ]
    html = render({c["name"]: c for c in charms}, feats)

    assert 'data-filter-bar="feature-table"' in html
    assert 'data-filter-bar="charm-table"' in html
    assert 'data-filter-bar="team-table"' in html
    # `unused` is held by nobody and is a clear gap for charm a.
    assert 'data-only="gaps unused' in html


def test_summary_and_rollups_link_into_the_filtered_charm_view() -> None:
    feats = [_feature("f1")]
    charms = [_charm("a", present_features={"f1"}, all_features=["f1"], team="Data Platform")]
    html = render({c["name"]: c for c in charms}, feats)

    assert 'href="?charm.shape=k8s#charm-view"' in html
    assert 'href="?charm.feat=has:f1#charm-view"' in html
    assert 'href="?charm.feat=gap:f1#charm-view"' in html
    assert 'href="?charm.team=Data%20Platform#charm-view"' in html


# ── autoescaping ─────────────────────────────────────────────────────────────


def test_charm_supplied_strings_are_escaped() -> None:
    """Charm names, repo URLs and rationales come from third-party
    repositories and the hyrum CSV, and the rendered page is published to
    GitHub Pages. select_autoescape(["html"]) tested the `j2` extension of
    `dashboard.html.j2` and returned False, so none of this was escaped.
    """
    feats = [_feature("ops.collect-status")]
    charm = _charm("evil", present_features=set(), all_features=["ops.collect-status"])
    charm["name"] = "<script>alert(1)</script>"
    charm["repo_url"] = 'https://x/y" onmouseover="alert(1)'
    charm["features"]["ops.collect-status"]["score"] = "clear-gap"
    charm["features"]["ops.collect-status"]["rationale"] = "<img src=x onerror=alert(1)>"

    html = render({"evil": charm}, feats)

    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "<img src=x onerror=alert(1)>" not in html
    assert 'onmouseover="alert(1)' not in html


def test_filter_data_attributes_are_escaped() -> None:
    """Team names reach the page as data- attribute values and as <option>
    values in the team picker; both come from the hyrum CSV."""
    feats = [_feature("f1")]
    charm = _charm(
        "c1", present_features={"f1"}, all_features=["f1"], team='x" onmouseover="alert(1)'
    )
    html = render({"c1": charm}, feats)

    assert 'onmouseover="alert(1)' not in html
    assert "&#34; onmouseover=&#34;alert(1)" in html


# ── evidence permalinks ──────────────────────────────────────────────────────


def _charm_with_evidence(
    fname: str,
    *,
    file: str = "src/charm.py",
    line: int = 12,
    repo_sha: str | None = "a" * 40,
    subpath: str | None = None,
) -> dict:
    charm = _charm("c1", present_features={fname}, all_features=[fname])
    charm["repo_url"] = "https://github.com/canonical/foo-operator"
    charm["features"][fname]["evidence"] = [
        {"file": file, "line": line, "detector_kind": "import", "snippet": "x"}
    ]
    charm["features"]["__meta__"]["repo_sha"] = repo_sha
    if subpath is not None:
        charm["subpath"] = subpath
    return charm


def test_evidence_link_is_a_permalink_at_the_scanned_commit() -> None:
    """Links pointed at `main`, so a line number drifted out from under the
    evidence as upstream moved. The scan records the commit it ran at."""
    charm = _charm_with_evidence("f1", repo_sha="deadbeef")
    html = render({"c1": charm}, [_feature("f1")])

    assert "https://github.com/canonical/foo-operator/blob/deadbeef/src/charm.py#L12" in html
    assert "/blob/main/" not in html


def test_evidence_link_of_a_sub_charm_includes_the_subpath() -> None:
    """Evidence paths are relative to the charm root; monorepo records need
    the sub-charm directory prepended or the link 404s."""
    charm = _charm_with_evidence("f1", repo_sha="cafe", subpath="charms/bar")
    html = render({"c1": charm}, [_feature("f1")])

    assert "/blob/cafe/charms/bar/src/charm.py#L12" in html


def test_evidence_link_of_a_sub_charm_climbs_out_for_repo_root_evidence() -> None:
    """`repo-file` evidence is above the charm root and says so with `..`.

    Concatenating that onto the subpath would link to
    `charms/bar/../../.github/...`, which GitHub serves as a 404 rather than
    resolving.
    """
    charm = _charm_with_evidence(
        "f1", file="../../.github/workflows/ci.yaml", line=8, repo_sha="cafe", subpath="charms/bar"
    )
    html = render({"c1": charm}, [_feature("f1")])

    assert "/blob/cafe/.github/workflows/ci.yaml#L8" in html


def test_evidence_link_falls_back_to_the_ref_without_a_repo_sha() -> None:
    """`charmtally local` scans a directory that need not be a git checkout,
    so repo_sha is None there."""
    charm = _charm_with_evidence("f1", repo_sha=None)
    html = render({"c1": charm}, [_feature("f1")])

    assert "/blob/main/src/charm.py#L12" in html


def test_evidence_link_drops_the_anchor_for_an_unlocated_line() -> None:
    """The file-independent detectors report line 0 — a structural match with
    no located line. `#L0` scrolled to nothing."""
    charm = _charm_with_evidence("f1", file="charmcraft.yaml", line=0, repo_sha="cafe")
    html = render({"c1": charm}, [_feature("f1")])

    assert "/blob/cafe/charmcraft.yaml" in html
    assert "#L0" not in html


def test_ops_requirement_shown_in_the_stack_column() -> None:
    feats = [_feature("thing")]
    charm = _charm(
        "c0",
        present_features=set(),
        all_features=["thing"],
        meta={"ops_requirement": ">=2.15"},
    )
    html = render({charm["name"]: charm}, feats)
    assert "ops&nbsp;&gt;=2.15" in html


def test_unpinned_ops_is_shown_rather_than_omitted() -> None:
    """An empty specifier means "any ops", which is not the same as unknown."""
    feats = [_feature("thing")]
    charm = _charm(
        "c0", present_features=set(), all_features=["thing"], meta={"ops_requirement": ""}
    )
    html = render({charm["name"]: charm}, feats)
    assert "ops&nbsp;*" in html

    charm = _charm("c1", present_features=set(), all_features=["thing"])
    assert "ops&nbsp;" not in render({charm["name"]: charm}, feats)


def test_juju_range_shown_in_the_stack_column() -> None:
    feats = [_feature("thing")]
    charm = _charm(
        "c0",
        present_features=set(),
        all_features=["thing"],
        meta={"min_juju_version": "3.4", "max_juju_version": "4.0.0"},
    )
    html = render({charm["name"]: charm}, feats)
    assert "juju&nbsp;&gt;=3.4,&lt;4.0.0" in html


def test_juju_ceiling_alone_is_shown() -> None:
    """A charm asserting only `juju < 4.0.0` used to read as asserting nothing."""
    feats = [_feature("thing")]
    charm = _charm(
        "c0", present_features=set(), all_features=["thing"], meta={"max_juju_version": "4.0.0"}
    )
    html = render({charm["name"]: charm}, feats)
    assert "juju&nbsp;&lt;4.0.0" in html

    charm = _charm("c1", present_features=set(), all_features=["thing"])
    assert "juju&nbsp;" not in render({charm["name"]: charm}, feats)


def _pinned(name: str, requirement: str | None, floor: str | None, *, has: bool, **meta) -> dict:
    return _charm(
        name,
        present_features={"thing"} if has else set(),
        all_features=["thing"],
        meta={"ops_requirement": requirement, "ops_min_version": floor, **meta},
    )


def test_ops_cohort_buckets_a_charm_by_the_major_it_asks_for() -> None:
    assert _ops_cohort({"ops_requirement": ">=2.17", "ops_min_version": "2.17"}) == "ops 2"
    assert _ops_cohort({"ops_requirement": ">=3.8.2", "ops_min_version": "3.8.2"}) == "ops 3"


def test_unpinned_ops_is_its_own_cohort_not_unknown() -> None:
    """Bare `ops` resolves to the newest release; that is a reading, not a gap."""
    assert _ops_cohort({"ops_requirement": "", "ops_min_version": None}) == "unpinned"
    assert _ops_cohort({}) == "unknown"


def test_a_specifier_with_no_lower_bound_is_unknown() -> None:
    """`<4` asks for something, but names no oldest release to bucket on."""
    assert _ops_cohort({"ops_requirement": "<4", "ops_min_version": None}) == "unknown"


def test_ops_cohorts_sort_by_major_with_the_others_last() -> None:
    order = _ops_cohort_order(["unknown", "ops 3", "unpinned", "ops 1", "ops 2"])
    assert order == ["ops 1", "ops 2", "ops 3", "unpinned", "unknown"]


def test_ops_cohort_order_grows_a_new_major_rather_than_dropping_it() -> None:
    assert _ops_cohort_order(["ops 4", "ops 2"]) == ["ops 2", "ops 4"]


def test_ops_cohort_order_omits_cohorts_with_no_charms() -> None:
    assert _ops_cohort_order(["ops 2"]) == ["ops 2"]


def test_feature_row_reports_adoption_per_ops_cohort() -> None:
    """The point of the column: a row that climbs with the major is a pin gap."""
    feats = [_feature("thing")]
    charms = [
        _pinned("old0", ">=2.1", "2.1", has=False),
        _pinned("old1", ">=2.1", "2.1", has=False),
        _pinned("new0", ">=3.8", "3.8", has=True),
        _pinned("new1", ">=3.8", "3.8", has=False),
    ]
    html = render({c["name"]: c for c in charms}, feats)
    assert "0 / 2 charms in the ops 2 cohort have this feature" in html
    assert "1 / 2 charms in the ops 3 cohort have this feature" in html


def test_ops_cohorts_exclude_charms_whose_scores_are_not_applicable() -> None:
    """A reactive charm's feature scores short-circuit, so its pin says nothing."""
    feats = [_feature("thing")]
    charms = [
        _pinned("plain", ">=2.1", "2.1", has=True),
        _pinned("react", ">=2.1", "2.1", has=False, is_reactive=True),
        _pinned("classic", ">=2.1", "2.1", has=False, is_legacy_classic=True),
    ]
    html = render({c["name"]: c for c in charms}, feats)
    assert "1 / 1 charms in the ops 2 cohort have this feature" in html


def _related(name: str, *, provides=(), requires=(), ceiling: str | None = None) -> dict:
    relations = [{"name": i, "role": "provides", "interface": i} for i in provides]
    relations += [{"name": i, "role": "requires", "interface": i} for i in requires]
    return _charm(
        name,
        present_features=set(),
        all_features=["thing"],
        meta={"relations": relations, "max_juju_version": ceiling},
    )


def test_inherited_juju_ceiling_is_shown_and_attributed() -> None:
    """The point of #73: the cell names the partner that imposes the cap, not
    just the cap, because the charm's own `assumes:` does not mention it."""
    feats = [_feature("thing")]
    corpus = [
        _related("db", provides=["sql"], ceiling="4"),
        _related("app", requires=["sql"]),
    ]
    html = render({c["name"]: c for c in corpus}, feats)
    assert "inherits&nbsp;juju&nbsp;&lt;4&nbsp;via&nbsp;sql" in html
    assert 'data-ceiling="inherited"' in html


def test_unresolvable_partner_reads_as_unknown_not_clear() -> None:
    feats = [_feature("thing")]
    corpus = [_related("app", requires=["ingress"]), _related("db", provides=["sql"])]
    html = render({c["name"]: c for c in corpus}, feats)
    assert 'data-ceiling="unknown"' in html
    assert 'data-ceiling="none"' in html
    # Only the inherited state earns a chip; unknown is the majority state.
    assert "inherits&nbsp;juju" not in html


# ── feature descriptions and the evidence column (#161) ─────────────────────


def test_feature_row_shows_its_summary_and_how_it_is_detected() -> None:
    feature = Feature(
        name="f1",
        library="ops",
        summary="Charm does the thing.",
        scope="tests",
        detectors=(Detector(kind="import", config={"module": "thing", "names": ["A", "B"]}),),
        notes="Caveat one\ncontinues here.\n  - a list item\n    wrapped",
        added_in="ops 2.5",
    )
    charm = _charm("c1", present_features={"f1"}, all_features=["f1"])

    html = render({"c1": charm}, [feature])

    assert '<div class="fsummary">Charm does the thing.</div>' in html
    assert "<code>import</code> <code>module: thing; names: A, B</code>" in html
    assert "scope <code>tests</code>" in html
    assert "<p>Caveat one continues here.</p><p>- a list item wrapped</p>" in html
    assert "ops 2.5" in html


def test_note_paragraphs_reflow_yaml_wrapping() -> None:
    notes = "First para\nsame para.\n\nSecond para:\n  - item one\n    more\n  - item two"

    assert _note_paragraphs(notes) == [
        "First para same para.",
        "Second para:",
        "- item one more",
        "- item two",
    ]


def test_every_shipped_feature_has_a_definition_line() -> None:
    """The text scan finds each catalogue entry, so each row links its recipe."""
    lines = _feature_definition_lines(catalogue.default_path())
    text = catalogue.default_path().read_text().splitlines()

    for feature in catalogue.load(catalogue.default_path()):
        assert text[lines[feature.name] - 1].strip() == f"- name: {feature.name}"


def test_definition_links_only_for_the_shipped_catalogue(tmp_path) -> None:
    """A scan against another catalogue would link to the wrong lines."""
    shipped = catalogue.load(catalogue.default_path())[:1]
    name = shipped[0].name
    charm = _charm("c1", present_features=set(), all_features=[name])

    linked = render({"c1": charm}, shipped)
    other = render({"c1": charm}, shipped, features_path=tmp_path / "features.yaml")

    assert "Definition in features.yaml" in linked
    assert "/charmtally/features.yaml#L" in linked
    assert "Definition in features.yaml" not in other


def test_evidence_index_interns_paths_and_features() -> None:
    charm = _charm_with_evidence("f1", repo_sha="deadbeef", subpath="charms/bar")
    charm["features"]["f1"]["evidence"] = [
        {"file": "src/charm.py", "line": n, "detector_kind": "import", "snippet": "x"}
        for n in (1, 2, 3, 4)
    ]

    index = _evidence_index([charm], ["f0", "f1"], "main")

    assert index["features"] == ["f0", "f1"]
    assert index["paths"] == ["charms/bar/src/charm.py"]
    base, per_feature = index["charms"]["c1"]
    assert base == "https://github.com/canonical/foo-operator/blob/deadbeef/"
    # Feature 1, path 0; capped at three lines.
    assert per_feature == {"1": [0, 1, 0, 2, 0, 3]}


def test_evidence_index_is_embedded_and_escaped() -> None:
    """Evidence paths come from third-party repos and land inside <script>."""
    charm = _charm_with_evidence("f1", file="src/</script><b>.py")

    html = render({"c1": charm}, [_feature("f1")])

    blob = html.split('id="charm-evidence-data">', 1)[1].split("</script>", 1)[0]
    assert "<b>" not in blob
    assert json.loads(blob)["paths"] == ["src/</script><b>.py"]


# ── integrations view (iface.*) ──────────────────────────────────────────────

_IFACE = [
    "iface.ingress",
    "iface.metrics",
    "iface.logs",
    "iface.dashboards",
    "iface.tracing",
    "iface.tls",
    "iface.object-storage",
    "iface.identity",
]


def _iface_charm(name: str, cells: dict[str, str], **meta) -> dict:
    """A charm whose iface.* records are `present`, `gap` or `na` per `cells`."""
    feats: dict[str, dict] = {}
    for f in _IFACE:
        state = cells.get(f, "na")
        feats[f] = {
            "present": state == "present",
            "evidence": [],
            "score": {"present": "present", "gap": "worth-considering"}.get(
                state, "not-applicable"
            ),
            "rationale": "" if state == "present" else f"why {f} {state}",
        }
    feats["__meta__"] = {**_empty_meta(), **meta}
    return {"name": name, "team": "team-a", "repo_url": f"https://x/{name}", "features": feats}


def test_integration_view_absent_before_any_iface_reading() -> None:
    feats = [_feature("ops.x")]
    charms = {"a": _charm("a", present_features=set(), all_features=["ops.x"])}
    assert _integration_view(list(charms.values())) is None
    assert 'id="iface-view"' not in render(charms, feats)


def test_integration_view_rows_cells_and_totals() -> None:
    charms = [
        _iface_charm(
            "web", {"iface.ingress": "present", "iface.tracing": "gap"}, has_containers=True
        ),
        _iface_charm("tool", {}),  # nothing present, nothing missing: no row
        _iface_charm("old", {"iface.ingress": "gap"}, is_reactive=True),
    ]
    view = _integration_view(charms)
    assert view is not None
    assert [r["name"] for r in view["rows"]] == ["web"]
    row = view["rows"][0]
    assert row["shape"] == "k8s"
    assert row["gaps"] == ["tracing"]
    assert row["gap_tokens"] == "tracing"
    assert row["has_tokens"] == "ingress"
    states = {c["feature"]: c["state"] for c in row["cells"]}
    assert states["iface.ingress"] == "present"
    assert states["iface.tracing"] == "gap"
    assert states["iface.tls"] == "na"
    totals = {t["label"]: t for t in view["totals"]}
    assert totals["tracing"]["gap"] == 1
    assert totals["ingress"]["present"] == 1
    assert view["with_gaps"] == 1


def test_integration_view_interns_rationales() -> None:
    charms = [
        _iface_charm(n, {"iface.ingress": "present", "iface.tracing": "gap"})
        for n in ("a", "b", "c")
    ]
    view = _integration_view(charms)
    assert view is not None
    assert view["notes"].count("why iface.tracing gap") == 1
    notes = [c["note"] for r in view["rows"] for c in r["cells"] if c["state"] == "gap"]
    assert len(set(notes)) == 1
    present = [c["note"] for r in view["rows"] for c in r["cells"] if c["state"] == "present"]
    assert present == [None, None, None]


def test_integration_view_rows_with_gaps_sort_first() -> None:
    charms = [
        _iface_charm("aaa", {"iface.ingress": "present"}),
        _iface_charm("zzz", {"iface.ingress": "gap", "iface.tls": "gap"}),
    ]
    view = _integration_view(charms)
    assert view is not None
    assert [r["name"] for r in view["rows"]] == ["zzz", "aaa"]


def test_integration_view_renders_filterable_rows() -> None:
    feats = [_feature(f) for f in _IFACE]
    charms = {
        "web": _iface_charm(
            "web", {"iface.ingress": "present", "iface.tracing": "gap"}, has_containers=True
        )
    }
    html = render(charms, feats)
    assert 'id="iface-view"' in html
    assert 'href="#iface-view"' in html
    assert 'data-gaps="tracing"' in html
    assert 'data-has="ingress"' in html
    assert 'id="iface-notes"' in html
    assert "why iface.tracing gap" in html
    # The "missing" filter offers exactly the six features scoring can call a gap.
    bar = html[
        html.index('data-multi="gaps"') : html.index("</div>", html.index('data-multi="gaps"'))
    ]
    assert bar.count("<button") == 6
    assert "identity" not in bar
