"""The file-independent detector kinds.

These read the charm root directly rather than the Python files
`_select_files` returns, which makes them the only detectors that can see a
charm's YAML, INI, TOML and requirements files. They take a `CharmSource` rather than a
`SourceFile`, run once per charm rather than once per file, and build their
own `Evidence` — there is no node to point at.

`repo-file` is the one that reads above the charm root, at the repo root,
because the questions it answers — how is this charm built, tested, and
released — are answered by files a monorepo sub-charm does not own.
`zaza-config` reads above it too, but only as far as `layout` says the
charm's integration suite is: nearest `tests/` up to the repo root.
"""

from __future__ import annotations

import configparser
import re
from typing import TYPE_CHECKING

from .. import layout as _layout
from .. import workflows as _workflows
from .._toml import tomllib
from ._files import Evidence

if TYPE_CHECKING:
    from ._files import CharmSource


def _detect_pytest_config_key(source: CharmSource, config: dict) -> list[Evidence]:
    """Look for pytest config keys (e.g. `log_level`) in the four standard.

    config-file locations a charm might use.

    File / section conventions:
      * pyproject.toml -> [tool.pytest.ini_options]   (TOML)
      * pytest.ini     -> [pytest]                    (INI)
      * setup.cfg      -> [tool:pytest]               (INI)
      * tox.ini        -> [pytest]                    (INI)

    Stops on the first parse error per file; treats malformed config the
    same as absent.
    """
    charm_root = source.charm_root
    keys = set(config["keys"])
    results: list[Evidence] = []

    pp = charm_root / "pyproject.toml"
    if pp.is_file():
        try:
            data = tomllib.loads(pp.read_text(encoding="utf-8", errors="replace"))
        except (tomllib.TOMLDecodeError, OSError):
            data = {}
        ini_opts = ((data.get("tool") or {}).get("pytest") or {}).get("ini_options") or {}
        if isinstance(ini_opts, dict):
            results.extend(
                Evidence(
                    "pyproject.toml",
                    0,
                    "pytest-config-key",
                    f"[tool.pytest.ini_options] {key}={ini_opts[key]!r}"[:120],
                )
                for key in keys
                if key in ini_opts
            )

    for filename, section_name in (
        ("pytest.ini", "pytest"),
        ("setup.cfg", "tool:pytest"),
        ("tox.ini", "pytest"),
    ):
        path = charm_root / filename
        if not path.is_file():
            continue
        cp = configparser.ConfigParser()
        try:
            cp.read_string(path.read_text(encoding="utf-8", errors="replace"))
        except (configparser.Error, ValueError, OSError):
            continue
        if section_name not in cp:
            continue
        results.extend(
            Evidence(
                filename,
                0,
                "pytest-config-key",
                f"[{section_name}] {key}={cp[section_name][key]}"[:120],
            )
            for key in keys
            if key in cp[section_name]
        )
    return results


# Directories a YAML sweep must not descend into: vendored charm libs ship


def _find_mapping_key(node: object, keys: set[str]) -> str | None:
    """Return the first of `keys` present as a mapping key anywhere in `node`."""
    if isinstance(node, dict):
        for key in node:
            if isinstance(key, str) and key in keys:
                return key
        for value in node.values():
            found = _find_mapping_key(value, keys)
            if found:
                return found
    elif isinstance(node, list):
        for item in node:
            found = _find_mapping_key(item, keys)
            if found:
                return found
    return None


def _detect_yaml_key(source: CharmSource, config: dict) -> list[Evidence]:
    """Match YAML files declaring one of `keys` as a mapping key.

    config:
      files: list of globs relative to the charm root
             (default: ``["**/*.yaml", "**/*.yml"]``).
      key:   a single key name, or
      keys:  a list of key names. At least one of the two is required.

    Matching is structural rather than textual — the file is parsed and
    searched at any nesting depth — so a `checks:` appearing inside a string
    or a comment doesn't count. The reported line is found by scanning for
    the key afterwards, purely so the dashboard can deep-link; a structural
    match with no locatable line still reports line 0.
    """
    globs = list(config.get("files") or ["**/*.yaml", "**/*.yml"])
    keys = set(config.get("keys") or [])
    if "key" in config:
        keys.add(config["key"])
    if not keys:
        return []

    results: list[Evidence] = []
    for path in source.yaml_files(globs):
        text, documents = source.yaml_documents(path)
        if not documents:
            continue
        found = next((k for k in (_find_mapping_key(doc, keys) for doc in documents) if k), None)
        if not found:
            continue
        rel = str(path.relative_to(source.charm_root))
        key_re = re.compile(rf"^\s*[\"']?{re.escape(found)}[\"']?\s*:", re.MULTILINE)
        match = key_re.search(text)
        line = text.count("\n", 0, match.start()) + 1 if match else 0
        results.append(Evidence(rel, line, "yaml-key", f"{found}:"))
    return results


def _detect_repo_file(source: CharmSource, config: dict) -> list[Evidence]:
    """Match files at the *repo* root, optionally on their contents.

    config:
      files:   list of globs relative to the repo root (required). Dotted
               directories are in scope, unlike every other sweep here.
      pattern: optional regex matched against each file's text. Omitted, the
               existence of a matching file is itself the evidence.

    The repo root is the checkout, not the charm root, so in a monorepo every
    sub-charm sees the same `.github/` — which is the honest reading for a CI
    question (one workflow does test all five sub-charms) but means the
    *repo's* decision is counted once per charm it covers. Evidence paths keep
    their `..` segments so that is visible rather than implied.

    Text matching rather than parsing: a workflow expresses the same fact as a
    `uses:` value, a `run:` line or an `env:` entry, and the three have no
    structure in common worth matching against. One hit per file — the
    question is whether the repo does the thing, not how often.

    `follow_uses: true` extends the search through the reusable workflows the
    swept files call, transitively — see `charmtally.workflows`. Only files
    that matched no pattern locally are followed: a repo that already answers
    the question answers it, and there is no reason to spend a fetch proving
    it twice. Requires both the flag here and a run that has installed a
    workflow cache, so an offline run silently reads only what is on disk.
    """
    globs = list(config.get("files") or [])
    if not globs:
        return []
    raw = config.get("pattern")
    pattern: re.Pattern[str] | None = re.compile(str(raw), flags=re.MULTILINE) if raw else None

    results: list[Evidence] = []
    unmatched: list[tuple[str, str]] = []
    for path in source.repo_files(globs):
        rel = source.rel_to_charm(path)
        if pattern is None:
            results.append(Evidence(rel, 0, "repo-file", rel))
            continue
        text = source.repo_text(path)
        match = pattern.search(text)
        if match is None:
            unmatched.append((rel, text))
            continue
        line = text.count("\n", 0, match.start()) + 1
        results.append(Evidence(rel, line, "repo-file", match.group(0).strip()[:120]))
    if not results and pattern is not None and config.get("follow_uses") and _workflows.enabled():
        results.extend(_follow_uses(unmatched, pattern))
    return results


def _follow_uses(unmatched: list[tuple[str, str]], pattern: re.Pattern[str]) -> list[Evidence]:
    """Match `pattern` against the reusable workflows `unmatched` files call.

    Evidence is attributed to the local `uses:` line rather than to the remote
    file, because the evidence path is charm-root-relative by contract and the
    dashboard re-bases it onto this charm's repo — a remote path would resolve
    to a file that repo does not have. The snippet carries the hops and the
    remote match, so the reading stays traceable to where it was actually made.

    One hit per calling file, matching the local rule above: the question is
    whether this repo's CI does the thing, and it does not become more true
    for being reached down two branches of the call graph.
    """
    out: list[Evidence] = []
    for rel, text in unmatched:
        for hit in _workflows.resolve(text):
            match = pattern.search(hit.text)
            if match is None:
                continue
            snippet = f"{match.group(0).strip()} — via {hit.ref.slug}"
            out.append(Evidence(rel, hit.origin.line, "repo-file", snippet[:120]))
            break
    return out


def _detect_ci_juju_channel(source: CharmSource, config: dict) -> list[Evidence]:
    """Find a Juju version the repo's CI installs, by major or major.minor.

    config:
      major:       the Juju major to look for (required).
      minor:       the minor, if the feature is about one; omitted, any
                   channel in the major matches — including a bare track
                   like `4/stable`, which names no minor and so matches no
                   minor-specific feature.
      follow_uses: read remote reusable workflows and actions too. Like
                   `repo-file`'s flag, a no-op unless the run installed a
                   workflow cache.

    The reading is `ci_juju`'s evaluation of the workflows, not a text match,
    and is computed once per charm however many features ask. Evidence cites
    the local file the install was reached from — the channel itself where
    that file spells it out, otherwise the `uses:` that led to a shared
    workflow, which the snippet names. One hit per file, like `repo-file`.
    """
    if "major" not in config:
        return []
    major = int(config["major"])
    minor = config.get("minor")
    results: list[Evidence] = []
    cited: set[str] = set()
    for install in source.ci_juju(follow=bool(config.get("follow_uses"))):
        if not install.matches(major, None if minor is None else int(minor)):
            continue
        if install.path in cited:
            continue
        cited.add(install.path)
        path = source.repo_root / install.path
        text = source.repo_text(path) if path.is_file() else ""
        at = text.find(install.anchor) if install.anchor else -1
        line = text.count("\n", 0, at) + 1 if at >= 0 else 0
        snippet = f"{install.channel} — via {install.via[-1]}" if install.via else install.channel
        results.append(Evidence(source.rel_to_charm(path), line, "ci-juju-channel", snippet[:120]))
    return results


def _detect_zaza_config(source: CharmSource, config: dict) -> list[Evidence]:
    """Find a zaza test description — `tests/tests.yaml` naming bundles and test classes.

    No config. The OpenStack charms drive their integration tests with zaza,
    whose suite is a YAML file of bundles plus dotted `zaza.*` class names,
    not a `tests/integration/` directory of pytest modules — so nothing a
    Python-file detector can see. `layout.zaza_configs` finds the file(s):
    the charm's own `tests/tests.yaml` or `tests/<suite>/tests.yaml`, else
    the nearest set above it up to the repo root, which is how
    `sunbeam-charms` keeps one description for all of its charms. The
    snippet is the first key that marks the file as zaza's.

    Evidence paths are charm-root-relative like every other detector's, so a
    repo-root description above a sub-charm reports with `..` segments.
    """
    results: list[Evidence] = []
    for path in _layout.zaza_configs(source.charm_root):
        text = source.repo_text(path)
        match = _ZAZA_KEY_RE.search(text)
        line = text.count("\n", 0, match.start()) + 1 if match else 0
        snippet = match.group(0) if match else "tests.yaml"
        results.append(Evidence(source.rel_to_charm(path), line, "zaza-config", snippet))
    return results


_ZAZA_KEY_RE = re.compile(r"^(?:gate_bundles|smoke_bundles|dev_bundles|tests):", re.MULTILINE)


def _detect_requires_interface(source: CharmSource, config: dict) -> list[Evidence]:
    """Match relation interfaces in charmcraft.yaml / metadata.yaml.

    config:
      interfaces: list of interface names to match.
      role:       which block to read — "requires" (the default, and what
                  every `db.*` feature wants), "provides" or "peers". The
                  observability interfaces are split across both sides
                  (a charm *provides* `prometheus_scrape` but *requires*
                  `loki_push_api`), so a feature wanting both lists two
                  detectors rather than one that ignores the role.
      invert:     bool — if True, evidence is emitted only when the charm
                  has metadata but NONE of the listed interfaces are required
                  (used for `db.none`-style "absence of any known variant"
                  features). Defaults to False.
    """
    wanted = set(config.get("interfaces") or [])
    invert = bool(config.get("invert"))
    role = config.get("role", "requires")
    meta_files = source.metadata_files()
    if not meta_files:
        return []
    matches: list[Evidence] = []
    first_meta_rel: str | None = None
    for meta_path in meta_files:
        data = source.metadata_data(meta_path)
        if not data:
            continue
        rel = str(meta_path.relative_to(source.charm_root))
        if first_meta_rel is None:
            first_meta_rel = rel
        block = data.get(role) or {}
        if not isinstance(block, dict):
            continue
        for name, info in block.items():
            iface = (info or {}).get("interface", "") if isinstance(info, dict) else ""
            if iface in wanted:
                matches.append(
                    Evidence(rel, 0, "requires-interface", f"{role} {name}: {iface}"[:120])
                )
    if invert:
        if first_meta_rel is not None and not matches:
            return [
                Evidence(first_meta_rel, 0, "requires-interface", "no listed interface required")
            ]
        return []
    return matches


def _detect_relation_count(source: CharmSource, config: dict) -> list[Evidence]:
    """Bucket a charm by its requires / provides relation count.

    config:
      role:     "requires" | "provides" | "peers".
      min:      inclusive lower bound on the count.
      max:      inclusive upper bound; open-ended if omitted.
      optional: bool — if True, count only relations declared
                ``optional: true`` under `role` (Juju "optional relations",
                Juju 3.6+ / interpreted by charmcraft). Defaults to False.

    Relations are deduped by name across charmcraft.yaml + metadata.yaml,
    matching the merge that metadata.read() does; a relation counts as
    optional if any file declares it optional.
    """
    role = config["role"]
    min_ = int(config["min"])
    max_ = int(config["max"]) if "max" in config else None
    only_optional = bool(config.get("optional"))

    meta_files = source.metadata_files()
    if not meta_files:
        return []
    seen: dict[str, bool] = {}
    first_rel: str | None = None
    for meta_path in meta_files:
        data = source.metadata_data(meta_path)
        if not data:
            continue
        if first_rel is None:
            first_rel = str(meta_path.relative_to(source.charm_root))
        block = data.get(role) or {}
        if not isinstance(block, dict):
            continue
        for name, info in block.items():
            opt = bool(info.get("optional")) if isinstance(info, dict) else False
            seen[name] = seen.get(name, False) or opt

    count = sum(1 for opt in seen.values() if opt) if only_optional else len(seen)
    if count < min_:
        return []
    if max_ is not None and count > max_:
        return []
    label = f"{role}{'-optional' if only_optional else ''}={count}"
    return [Evidence(first_rel or "charmcraft.yaml", 0, "relation-count", label)]


def _canonical_dist(name: str) -> str:
    """Normalise a distribution or extra name the way PEP 503 does."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _requirement_pattern(name: str) -> re.Pattern[str]:
    """Build a pattern matching `name` as a whole requirement, however it is spelled.

    `-`, `_` and `.` are interchangeable in a distribution name and case is
    irrelevant, so `ops-tracing`, `ops_tracing` and `OPS.Tracing` are one
    dependency. The boundaries are what stop `charmlibs-apt` from answering a
    question about `apt`, or `ops-tracing-extras` one about `ops-tracing`.
    """
    body = "[-_.]".join(re.escape(part) for part in _canonical_dist(name).split("-"))
    return re.compile(rf"(?<![\w.-]){body}(?![\w-])", re.IGNORECASE)


def _detect_requirement(source: CharmSource, config: dict) -> list[Evidence]:
    """Match a Python dependency the charm declares.

    config:
      name:  the distribution name, spelled any PEP 503-equivalent way.
      extra: optional — match only when `name` is requested with this extra,
             i.e. `name[extra]` rather than a bare `name`.

    Scans the charm's dependency files as text rather than parsing each
    format: a dependency is spelled the same in a requirements line, a
    `pyproject.toml` dependency list and a charmcraft `python-packages`
    entry, and the three files disagree about everything else. Nothing here
    resolves a version specifier, so `ops-tracing==0.1` and
    `ops-tracing>=2,<3` are both simply "declared".
    """
    name = config.get("name")
    if not name:
        return []
    extra = config.get("extra")
    pattern = _requirement_pattern(name)
    wanted_extra = _canonical_dist(extra) if extra else None

    results: list[Evidence] = []
    for rel, text in source.dependency_files():
        for match in pattern.finditer(text):
            if wanted_extra is not None and not _requests_extra(text, match.end(), wanted_extra):
                continue
            line = text.count("\n", 0, match.start()) + 1
            end = text.find("\n", match.start())
            snippet = text[match.start() : end if end != -1 else len(text)]
            results.append(Evidence(rel, line, "requirement", snippet.strip()[:120]))
            # One hit per file is enough: the feature only asks whether the
            # charm declares the dependency, not how many times.
            break
    return results


def _requests_extra(text: str, offset: int, extra: str) -> bool:
    """Whether the requirement ending at `offset` carries `extra` in its extras list."""
    rest = text[offset:]
    match = re.match(r"\s*\[([^\]]*)\]", rest)
    if not match:
        return False
    return any(_canonical_dist(part.strip().strip("'\"")) == extra for part in match[1].split(","))
