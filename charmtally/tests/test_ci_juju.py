"""Tests for charmtally.ci_juju: evaluating which Juju channels a repo's CI installs.

Each shape here is one the corpus actually uses; the comment names a repo
that has it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .. import ci_juju, workflows

if TYPE_CHECKING:
    from pathlib import Path

_RAW = workflows.RAW_BASE


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "repo"
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _read(tmp_path: Path, files: dict[str, str], remote: dict[str, str] | None = None) -> list:
    root = _repo(tmp_path, files)
    with workflows.session(tmp_path / "cache", lambda url: (remote or {}).get(url)):
        return ci_juju.read(root, follow=True, branch="main")


def _channels(installs: list) -> list[str | None]:
    return [i.channel for i in installs]


def test_parse_channel() -> None:
    assert ci_juju.parse_channel("3.6/stable") == (3, 6)
    assert ci_juju.parse_channel("4/edge") == (4, None)
    assert ci_juju.parse_channel("2.9") == (2, 9)
    assert ci_juju.parse_channel("latest/stable") is None


def test_matrix_drives_a_snap_install(tmp_path: Path) -> None:
    """notary-k8s-operator: one job per channel, 4.0 allowed to fail."""
    wf = """\
on: [pull_request]
jobs:
  integration:
    strategy:
      matrix:
        juju-version: ["3.6/stable", "4.0/stable"]
    continue-on-error: ${{ matrix.juju-version == '4.0/stable' }}
    steps:
      - run: |
          sudo snap install juju --channel=${{ matrix.juju-version }}
"""
    installs = _read(tmp_path, {".github/workflows/ci.yaml": wf})
    assert _channels(installs) == ["3.6/stable", "4.0/stable"]
    assert installs[0].path == ".github/workflows/ci.yaml"


_OPERATOR_WORKFLOWS = (
    f"{_RAW}/canonical/operator-workflows/main/.github/workflows/integration_test.yaml"
)
_INTEGRATION_TEST = """\
on:
  workflow_call:
    inputs:
      juju-channel:
        type: string
        default: 2.9/stable
jobs:
  integration-test:
    steps:
      - uses: charmed-kubernetes/actions-operator@main
        with:
          juju-channel: ${{ inputs.juju-channel }}
"""


def test_a_callers_input_overrides_the_shared_workflows_default(tmp_path: Path) -> None:
    """operator-workflows defaults to 2.9; a caller passing 3 is not testing 2.9."""
    wf = """\
on: pull_request
jobs:
  integration-tests:
    uses: canonical/operator-workflows/.github/workflows/integration_test.yaml@main
    with:
      juju-channel: 3/stable
"""
    installs = _read(
        tmp_path, {".github/workflows/ci.yaml": wf}, {_OPERATOR_WORKFLOWS: _INTEGRATION_TEST}
    )
    assert _channels(installs) == ["3/stable"]
    # Cited at the local `uses:` that led there, with the hop named.
    assert installs[0].anchor.startswith("canonical/operator-workflows/")
    assert installs[0].via == (
        "canonical/operator-workflows@main:.github/workflows/integration_test.yaml",
    )


def test_the_shared_workflows_default_applies_when_nobody_overrides_it(tmp_path: Path) -> None:
    wf = """\
on: pull_request
jobs:
  integration-tests:
    uses: canonical/operator-workflows/.github/workflows/integration_test.yaml@main
"""
    installs = _read(
        tmp_path, {".github/workflows/ci.yaml": wf}, {_OPERATOR_WORKFLOWS: _INTEGRATION_TEST}
    )
    assert _channels(installs) == ["2.9/stable"]


def test_remote_workflows_are_not_read_without_follow(tmp_path: Path) -> None:
    wf = """\
on: pull_request
jobs:
  t:
    uses: canonical/operator-workflows/.github/workflows/integration_test.yaml@main
"""
    root = _repo(tmp_path, {".github/workflows/ci.yaml": wf})
    with workflows.session(tmp_path / "cache", {_OPERATOR_WORKFLOWS: _INTEGRATION_TEST}.get):
        assert ci_juju.read(root, follow=False, branch="main") == []
    # And with follow but no cache installed, nothing is fetched either.
    assert ci_juju.read(root, follow=True, branch="main") == []


def test_actions_operator_default_is_read_from_its_action_metadata(tmp_path: Path) -> None:
    wf = """\
on: push
jobs:
  t:
    steps:
      - uses: charmed-kubernetes/actions-operator@main
        with:
          provider: microk8s
"""
    action = "inputs:\n  juju-channel:\n    default: 3/stable\nruns:\n  using: node20\n"
    installs = _read(
        tmp_path,
        {".github/workflows/ci.yaml": wf},
        {f"{_RAW}/charmed-kubernetes/actions-operator/main/action.yml": action},
    )
    assert _channels(installs) == ["3/stable"]


def test_branch_dependent_selection_through_github_output(tmp_path: Path) -> None:
    """observability: a bash step picks the channel from the branch name."""
    wf = """\
on: pull_request
jobs:
  snap-channels:
    outputs:
      juju-channel: ${{ steps.channels.outputs.juju-channel }}
    env:
      BRANCH_NAME: ${{ github.base_ref || github.ref_name }}
    steps:
      - id: channels
        run: |
          if [[ -n "${{ inputs.juju-channel }}" ]]; then
            echo "juju-channel=${{ inputs.juju-channel }}" >> "$GITHUB_OUTPUT"
          elif [[ "${BRANCH_NAME#refs/heads/}" == "track/1" ]]; then
            echo "juju-channel=3.1/stable" >> "$GITHUB_OUTPUT"
          else
            echo "juju-channel=3.6/stable" >> "$GITHUB_OUTPUT"
          fi
  integration:
    needs: [snap-channels]
    steps:
      - env:
          CONCIERGE_JUJU_CHANNEL: "${{ needs.snap-channels.outputs.juju-channel }}"
        run: |
          sudo snap install concierge --classic
          sudo -E concierge prepare -p microk8s
"""
    assert _channels(_read(tmp_path, {".github/workflows/ci.yaml": wf})) == ["3.6/stable"]


def test_an_unknowable_condition_keeps_every_arm() -> None:
    script = """\
if [[ "$UNSET" == "x" ]]; then
  echo "c=3.1/stable" >> "$GITHUB_OUTPUT"
else
  echo "c=3.6/stable" >> "$GITHUB_OUTPUT"
fi
"""
    assert ci_juju.step_outputs(script, {}) == {"c": ["3.1/stable", "3.6/stable"]}


def test_a_repo_variable_is_unresolved_not_guessed(tmp_path: Path) -> None:
    """`vars.*` lives in repo settings; its `||` fallback may never apply."""
    wf = """\
on: push
jobs:
  t:
    steps:
      - uses: charmed-kubernetes/actions-operator@main
        with:
          juju-channel: ${{ vars.JUJU_VERSION || '3/stable' }}
"""
    installs = _read(tmp_path, {".github/workflows/ci.yaml": wf})
    assert _channels(installs) == [None]
    assert installs[0].unresolved == "${{ vars.JUJU_VERSION || '3/stable' }}"


def test_an_unexpandable_matrix_still_runs_its_steps(tmp_path: Path) -> None:
    """A suite split one runner per file (`fromJSON`) still installs a pinned Juju."""
    wf = """\
on: push
jobs:
  t:
    strategy:
      matrix: ${{ fromJSON(needs.collect.outputs.tests) }}
    steps:
      - run: sudo concierge prepare -p k8s --juju-channel=3.6/stable
"""
    assert _channels(_read(tmp_path, {".github/workflows/ci.yaml": wf})) == ["3.6/stable"]


def test_concierge_flags_built_in_a_bash_array(tmp_path: Path) -> None:
    """workflows-team's juju-nightly assembles `args=(...)` before `prepare`."""
    wf = """\
on: schedule
jobs:
  t:
    steps:
      - env:
          JUJU_CHANNEL: 4.1/edge
        run: |
          args=(-p k8s --juju-channel="$JUJU_CHANNEL")
          sudo -E concierge prepare "${args[@]}"
"""
    assert _channels(_read(tmp_path, {".github/workflows/ci.yaml": wf})) == ["4.1/edge"]


def test_concierge_reads_its_config_file(tmp_path: Path) -> None:
    wf = "on: push\njobs:\n  t:\n    steps:\n      - run: concierge prepare -c ci.yaml\n"
    files = {".github/workflows/ci.yaml": wf, "ci.yaml": "juju:\n  channel: 3.6/stable\n"}
    assert _channels(_read(tmp_path, files)) == ["3.6/stable"]


def test_an_install_naming_no_channel_is_unpinned(tmp_path: Path) -> None:
    wf = "on: push\njobs:\n  t:\n    steps:\n      - run: sudo snap install juju --classic\n"
    installs = _read(tmp_path, {".github/workflows/ci.yaml": wf})
    assert _channels(installs) == [None]
    assert installs[0].unresolved == ""


def test_other_snaps_are_not_juju(tmp_path: Path) -> None:
    wf = """\
on: push
jobs:
  t:
    steps:
      - run: |
          sudo snap install juju-wait --channel=latest/stable --classic
          sudo snap install charmcraft --channel=3.x/stable
"""
    assert _read(tmp_path, {".github/workflows/ci.yaml": wf}) == []


def test_a_workflow_only_called_is_read_with_the_callers_inputs(tmp_path: Path) -> None:
    """A `workflow_call`-only file is not an entry point; its caller binds it."""
    caller = """\
on: pull_request
jobs:
  it:
    uses: ./.github/workflows/integration.yaml
    with:
      channel: 4.0/stable
"""
    callee = """\
on:
  workflow_call:
    inputs:
      channel: {type: string, default: 2.9/stable}
jobs:
  t:
    steps:
      - run: sudo snap install juju --channel ${{ inputs.channel }}
"""
    files = {".github/workflows/ci.yaml": caller, ".github/workflows/integration.yaml": callee}
    assert _channels(_read(tmp_path, files)) == ["4.0/stable"]


def test_spread_variants(tmp_path: Path) -> None:
    """data-platform charms: one spread job per `CONCIERGE_JUJU_CHANNEL/<variant>`."""
    spread = """\
project: x
backends:
  ci:
    systems: [ubuntu-24.04]
environment:
  CONCIERGE_JUJU_CHANNEL/juju36: 3.6/stable
  CONCIERGE_JUJU_CHANNEL/juju29: 2.9/stable
prepare: |
  concierge prepare --trace
"""
    installs = _read(tmp_path, {"spread.yaml": spread})
    assert sorted(c for c in _channels(installs) if c) == ["2.9/stable", "3.6/stable"]
    assert {i.path for i in installs} == {"spread.yaml"}


def test_spread_files_in_sub_charm_directories(tmp_path: Path) -> None:
    """mysql-router-operators: one `spread.yaml` per sub-charm, none at the root."""
    spread = "environment:\n  CONCIERGE_JUJU_CHANNEL/juju36: {}\n"
    files = {
        "machines/spread.yaml": spread.format("3.6/stable"),
        "kubernetes/spread.yaml": spread.format("4.0/edge"),
        ".hidden/spread.yaml": spread.format("2.9/stable"),
        "a/b/c/d/spread.yaml": spread.format("3.1/stable"),
    }
    installs = _read(tmp_path, files)
    assert [(i.path, i.channel) for i in installs] == [
        ("kubernetes/spread.yaml", "4.0/edge"),
        ("machines/spread.yaml", "3.6/stable"),
    ]


def test_a_sub_charm_spread_reads_its_concierge_config_beside_it(tmp_path: Path) -> None:
    spread = "project: x\nbackends:\n  it:\n    type: integration-test\n"
    files = {
        "charm/spread.yaml": spread,
        "charm/concierge.yaml": "juju:\n  channel: 4.1/edge\n",
        "concierge.yaml": "juju:\n  channel: 2.9/stable\n",
    }
    assert _channels(_read(tmp_path, files)) == ["4.1/edge"]


def test_charm_ci_concierge_config_files(tmp_path: Path) -> None:
    """haproxy-operator: charm-ci's `integration-test` backend provisions from `$CONCIERGE`."""
    spread = """\
project: x
backends:
  integration-test:
    type: integration-test
    systems: [ubuntu-24.04]
environment:
  CONCIERGE: '$(HOST: echo "${CONCIERGE:-concierge-lxd.yaml}")'
integration-suites:
  tests/integration/:
    environment:
      CONCIERGE/legacy: concierge-juju3.yaml
"""
    files = {
        "spread.yaml": spread,
        "concierge-lxd.yaml": "juju:\n  channel: 4.1/edge\n",
        "concierge-juju3.yaml": "juju:\n  channel: 3/stable\n",
    }
    installs = _read(tmp_path, files)
    assert _channels(installs) == ["4.1/edge", "3/stable"]
    assert installs[0].via == ("concierge-lxd.yaml",)


def test_charm_ci_without_concierge_reads_the_default_config(tmp_path: Path) -> None:
    spread = "project: x\nbackends:\n  it:\n    type: integration-test\n"
    files = {"spread.yaml": spread, "concierge.yaml": "juju:\n  channel: 3.6/stable\n"}
    assert _channels(_read(tmp_path, files)) == ["3.6/stable"]


def test_a_concierge_file_is_not_read_without_the_charm_ci_backend(tmp_path: Path) -> None:
    spread = "project: x\nbackends:\n  lxd:\n    type: adhoc\nenvironment:\n  CONCIERGE: c.yaml\n"
    files = {"spread.yaml": spread, "c.yaml": "juju:\n  channel: 3.6/stable\n"}
    assert _read(tmp_path, files) == []


def test_a_local_callee_bound_to_no_inputs_is_still_walked(tmp_path: Path) -> None:
    """any-charm: `on_pull_request.yaml` calls `./ci.yaml` with no `with:` at all."""
    caller = "on: pull_request\njobs:\n  t:\n    uses: ./.github/workflows/ci.yaml\n"
    callee = """\
on: workflow_call
jobs:
  it:
    steps:
      - uses: charmed-kubernetes/actions-operator@main
        with:
          juju-channel: 3.6/stable
"""
    files = {".github/workflows/on_pr.yaml": caller, ".github/workflows/ci.yaml": callee}
    assert _channels(_read(tmp_path, files)) == ["3.6/stable"]


# --- zuul -------------------------------------------------------------------

_ZOSCI = f"{_RAW}/openstack-charmers/zosci-config/master"

_ZOSCI_TEMPLATES = """\
- project-template:
    name: charm-functional-jobs
    check:
      jobs:
        - noble-caracal:
            branches: [main, master]
        - jammy-caracal:
            branches: ['^stable/.*$']
- project-template:
    name: charm-unit-jobs-py310
    check:
      jobs:
        - tox-py310
"""

_ZOSCI_JOBS = """\
- job:
    name: func-target
    vars:
      juju_snap_channel: '2.9/stable'
- job:
    name: noble-caracal
    parent: func-target
    vars:
      juju_snap_channel: '3.5/stable'
- job:
    name: jammy-caracal
    parent: func-target
- job:
    name: tox-py310
"""

_ZOSCI_REMOTE = {
    f"{_ZOSCI}/zuul.d/project-templates.yaml": _ZOSCI_TEMPLATES,
    f"{_ZOSCI}/zuul.d/jobs.yaml": _ZOSCI_JOBS,
}


def test_zuul_project_vars_set_the_channel(tmp_path: Path) -> None:
    """sunbeam-charms: `juju_channel` in the project stanza's `vars:`."""
    zuul = """\
- project:
    check:
      jobs:
        - func-test-core
    vars:
      juju_channel: 3.6/stable
- job:
    name: func-test-core
    run: playbooks/zaza-func-test.yaml
"""
    installs = _read(tmp_path, {"zuul.d/zuul.yaml": zuul})
    assert [(i.path, i.channel, i.anchor, i.via) for i in installs] == [
        ("zuul.d/zuul.yaml", "3.6/stable", "3.6/stable", ()),
    ]


def test_zuul_template_jobs_come_from_the_config_repo(tmp_path: Path) -> None:
    """charm-aodh: `osci.yaml` names a zosci-config template, which names the jobs."""
    osci = "- project:\n    templates:\n      - charm-unit-jobs-py310\n      - charm-functional-jobs\n"
    installs = _read(tmp_path, {"osci.yaml": osci}, _ZOSCI_REMOTE)
    # Only the job whose `branches:` takes main runs; the unit job sets no channel.
    assert [(i.path, i.channel, i.anchor) for i in installs] == [
        ("osci.yaml", "3.5/stable", "charm-functional-jobs"),
    ]
    assert installs[0].via == ("openstack-charmers/zosci-config@master:zuul.d/jobs.yaml",)


def test_zuul_job_vars_outrank_project_vars(tmp_path: Path) -> None:
    osci = """\
- project:
    templates: [charm-functional-jobs]
    vars:
      juju_snap_channel: 4.0/edge
"""
    installs = _read(tmp_path, {"osci.yaml": osci}, _ZOSCI_REMOTE)
    assert _channels(installs) == ["3.5/stable"]


def test_a_zuul_job_variant_overrides_the_definition(tmp_path: Path) -> None:
    osci = """\
- project:
    check:
      jobs:
        - noble-caracal:
            vars:
              juju_snap_channel: 4.0/edge
"""
    installs = _read(tmp_path, {"osci.yaml": osci}, _ZOSCI_REMOTE)
    assert [(i.channel, i.anchor, i.via) for i in installs] == [("4.0/edge", "4.0/edge", ())]


def test_a_zuul_job_inherits_its_parents_channel(tmp_path: Path) -> None:
    zuul = """\
- project:
    check:
      jobs: [func-smoke]
- job:
    name: func-base
    vars: {juju_channel: 3.6/stable}
- job:
    name: func-smoke
    parent: func-base
"""
    assert _channels(_read(tmp_path, {".zuul.yaml": zuul})) == ["3.6/stable"]


def test_zuul_config_repos_are_not_read_without_follow(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"osci.yaml": "- project:\n    templates: [charm-functional-jobs]\n"})
    with workflows.session(tmp_path / "cache", _ZOSCI_REMOTE.get):
        assert ci_juju.read(root, follow=False, branch="main") == []


def test_a_templated_zuul_channel_is_unresolved(tmp_path: Path) -> None:
    zuul = """\
- project:
    check:
      jobs: [func]
    vars:
      juju_channel: "{{ juju_track }}/stable"
- job:
    name: func
"""
    installs = _read(tmp_path, {"zuul.yaml": zuul})
    assert [(i.channel, i.unresolved) for i in installs] == [(None, "{{ juju_track }}/stable")]


def test_a_named_zuul_project_is_some_other_repos(tmp_path: Path) -> None:
    zuul = "- project:\n    name: other\n    vars: {juju_channel: 3.6/stable}\n    check:\n      jobs: [x]\n"
    assert _read(tmp_path, {"zuul.yaml": zuul}) == []


def test_a_zuul_job_falls_back_to_its_roles_default(tmp_path: Path) -> None:
    """charm-octavia: its own jobs' parent sets no channel; `juju-setup`'s defaults do."""
    jobs = """\
- job:
    name: configure-juju
    pre-run: playbooks/juju/pre.yaml
- job:
    name: func-target
    parent: configure-juju
"""
    remote = {
        f"{_ZOSCI}/zuul.d/jobs.yaml": jobs,
        f"{_ZOSCI}/playbooks/juju/pre.yaml": "- hosts: all\n  roles:\n    - juju-setup\n",
        f"{_ZOSCI}/roles/juju-setup/defaults/main.yaml": 'juju_snap_channel: "2.9/stable"\n',
    }
    osci = """\
- project:
    check:
      jobs: [jammy-caracal-ha]
- job:
    name: jammy-caracal-ha
    parent: func-target
"""
    installs = _read(tmp_path, {"osci.yaml": osci}, remote)
    assert [(i.channel, i.anchor, i.via) for i in installs] == [
        (
            "2.9/stable",
            "jammy-caracal-ha",
            ("openstack-charmers/zosci-config@master:roles/juju-setup/defaults/main.yaml",),
        )
    ]


_IDENTITY_CALLEE = """\
on:
  workflow_call:
    inputs:
      juju-channels: {type: string, default: '["3.6/stable"]'}
jobs:
  t:
    strategy:
      matrix:
        juju-channel: ${{ fromJson(inputs.juju-channels) }}
    steps:
      - run: |
          cat << EOF > /tmp/concierge.yaml
          juju:
            channel: ${{ matrix.juju-channel }}
          providers:
            k8s:
              enable: ${{ inputs.k8s-distribution == 'k8s' }}
          EOF
          sudo concierge prepare --trace -c /tmp/concierge.yaml
"""


def test_a_matrix_axis_from_json_of_a_callers_literal(tmp_path: Path) -> None:
    """identity-team: callers pass `juju-channels: '["3.6/stable", "4/stable"]'`."""
    caller = """\
on: pull_request
jobs:
  it:
    uses: ./.github/workflows/integration.yaml
    with:
      juju-channels: '["3.6/stable", "4/stable"]'
"""
    files = {
        ".github/workflows/ci.yaml": caller,
        ".github/workflows/integration.yaml": _IDENTITY_CALLEE,
    }
    assert _channels(_read(tmp_path, files)) == ["3.6/stable", "4/stable"]


def test_a_matrix_axis_from_json_falls_back_to_the_callees_default(tmp_path: Path) -> None:
    caller = "on: pull_request\njobs:\n  it:\n    uses: ./.github/workflows/integration.yaml\n"
    files = {
        ".github/workflows/ci.yaml": caller,
        ".github/workflows/integration.yaml": _IDENTITY_CALLEE,
    }
    assert _channels(_read(tmp_path, files)) == ["3.6/stable"]


def test_a_matrix_axis_from_json_of_an_output_stays_unknown(tmp_path: Path) -> None:
    wf = """\
on: push
jobs:
  t:
    strategy:
      matrix:
        juju: ${{ fromJSON(needs.pick.outputs.channels) }}
    steps:
      - run: sudo snap install juju --channel=${{ matrix.juju }}
"""
    installs = _read(tmp_path, {".github/workflows/ci.yaml": wf})
    assert _channels(installs) == [None]
    assert installs[0].unresolved == "${{ matrix.juju }}"


def test_a_concierge_config_written_elsewhere_is_not_the_repos(tmp_path: Path) -> None:
    """`-c /tmp/x.yaml` with no heredoc writing it is not read off the scanning machine."""
    outside = tmp_path / "outside.yaml"
    outside.write_text("juju:\n  channel: 3.6/stable\n")
    wf = f"on: push\njobs:\n  t:\n    steps:\n      - run: concierge prepare -c {outside}\n"
    assert _channels(_read(tmp_path, {".github/workflows/ci.yaml": wf})) == [None]


_HOST_SPREAD = """\
environment:
  CONCIERGE_JUJU_CHANNEL: "$(HOST: echo ${CONCIERGE_JUJU_CHANNEL:-3.6/stable})"
prepare: |
  # concierge prepare needs to run for each spread job
  concierge prepare --trace
"""
_SPREAD_STEP = """\
on: schedule
jobs:
  t:
    steps:
      - run: ~/go/bin/spread -vv 'github-ci:'
        env:
          CONCIERGE_JUJU_CHANNEL: 4.1/edge
"""


def test_spread_passes_the_hosts_channel_through(tmp_path: Path) -> None:
    """charmed-etcd-operator: a weekly workflow runs spread with 4.1/edge set."""
    files = {"spread.yaml": _HOST_SPREAD, ".github/workflows/juju4.yaml": _SPREAD_STEP}
    installs = _read(tmp_path, files)
    assert [(i.path, i.channel) for i in installs] == [
        ("spread.yaml", "3.6/stable"),
        (".github/workflows/juju4.yaml", "4.1/edge"),
    ]


def test_a_spread_step_channel_needs_a_passthrough(tmp_path: Path) -> None:
    """Spread hands a job only the host variables its spread.yaml asks for."""
    spread = "environment:\n  CONCIERGE_JUJU_CHANNEL/juju36: 3.6/stable\n"
    files = {"spread.yaml": spread, ".github/workflows/juju4.yaml": _SPREAD_STEP}
    assert _channels(_read(tmp_path, files)) == ["3.6/stable"]
