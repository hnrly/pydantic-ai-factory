"""Offline tests for Warp Open Factory Spec (OFS) directory interoperability."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import Agent
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models.test import TestModel
from pydantic_ai_harness.skills import Skills

from pydantic_ai_factory import (
    Artifact,
    Budget,
    Checkpoint,
    Evidence,
    Factory,
    Gate,
    Goal,
    MemoryStore,
    Rework,
    Station,
    StationContext,
    Verdict,
)
from pydantic_ai_factory.ofs import (
    WARP_OFS_SCHEMA_VERSION,
    OFSPathError,
    OFSResolutionError,
    OFSValidationError,
    export_ofs_directory,
    load_ofs,
    load_ofs_bundle,
    load_ofs_directory,
    parse_ofs_directory,
)
from pydantic_ai_factory.triggers import (
    CronTrigger,
    GitHubTrigger,
    SlackTrigger,
    WebhookTrigger,
)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.lstrip("\n"), encoding="utf-8")
    return path


class _RecordingMethodology(AbstractCapability[Any]):
    """Minimal registry-resolved methodology for testing x-pydantic-factory bindings."""

    id = "recording-methodology"


def _build_realistic_warp_factory(root: Path, *, include_extensions: bool = True) -> Path:
    """Create a realistic multi-file Warp OFS v0.2.0 directory tree."""
    stage_ext = (
        """
      x-pydantic-factory:
        gate: non_empty
        methodology: recording
        budget:
          max_tokens: 8000
        rework:
          to: assess
          limit: 2
          on_limit: escalate
"""
        if include_extensions
        else ""
    )
    factory_ext = (
        """
x-pydantic-factory:
  version: "2"
  budget:
    max_tokens: 20000
"""
        if include_extensions
        else ""
    )
    _write(
        root / "factory.yaml",
        f"""
schemaVersion: "{WARP_OFS_SCHEMA_VERSION}"
name: cve-remediation
description: Triage and remediate dependency vulnerabilities.
repositories:
  - owner: acme
    name: web-app
workerDefaults:
  model: test
  runner: linux-node
scorerDefaults:
  model: test
  runner: linux-node
blueprint:
  worker: foreman
  start:
    to: assess
  stages:
    assess:
      worker: assessor
      prompt:
        file: stages/assess.md
      inputs: CVE advisory details.
      outputs: Severity rating and affected packages.
      to:
        - stage: remediate
          when: Affected packages found.
        - stage: end
          when: Not affected.
    remediate:
      worker: remediator
      prompt:
        file: stages/remediate.md
      inputs: Assessment summary.
      outputs: Patch summary and verification notes.
      gates:
        release_signoff:
          prompt: Approve the dependency upgrade before merging.
          outputs: approved or changes requested
          x-pydantic-factory:
            approvers:
              - security-lead
      to: end{stage_ext}{factory_ext}
""",
    )

    _write(
        root / "stages" / "assess.md",
        """
Inspect the CVE advisory and confirm whether the affected dependency is reachable.
""",
    )
    _write(
        root / "stages" / "remediate.md",
        """
Upgrade the affected dependency, run the test suite, and report verification results.
""",
    )

    _write(
        root / "workers" / "foreman" / "worker.md",
        """
---
description: Coordinates the remediation workflow.
workerRole: foreman
---
Follow the blueprint stages and report status cleanly.
""",
    )
    _write(
        root / "workers" / "assessor" / "worker.md",
        """
---
description: Assesses CVE reachability and impact.
workerRole: triage
---
Determine whether the reported CVE affects the target repository.
""",
    )
    _write(
        root / "workers" / "remediator" / "worker.md",
        """
---
description: Applies safe dependency upgrades.
workerRole: implement
---
Apply minimal, tested dependency upgrades and summarize the verification steps.
""",
    )

    # Factory-wide skill + worker-scoped override skill
    _write(
        root / "skills" / "cve-triage" / "SKILL.md",
        """
---
name: cve-triage
description: Factory-wide CVE triage guide.
---
Follow the factory-wide triage checklist.
""",
    )
    _write(
        root / "skills" / "shared-policy" / "SKILL.md",
        """
---
name: shared-policy
description: Shared security policy.
---
Never commit credentials or disable lockfile verification.
""",
    )
    _write(
        root / "workers" / "remediator" / "skills" / "cve-triage" / "SKILL.md",
        """
---
name: cve-triage
description: Remediator-specific override of CVE triage.
---
Prefer patch-level upgrades when fixing CVEs.
""",
    )

    # Runner
    _write(
        root / "runners" / "linux-node.yaml",
        """
description: Standard Linux Node runner.
platform:
  os: linux
  linux:
    dockerImage: node:22-bookworm
capabilities:
  cpu: 2
  memoryGb: 4
""",
    )

    # Webhook
    _write(
        root / "webhooks" / "scanner-alerts.yaml",
        """
authMode: signature
secretName: SCANNER_WEBHOOK_SECRET
signatureScheme: hmac-sha256
deliveryIdHeader: X-Scanner-Delivery
enabled: true
""",
    )

    # Automations (schedule, github, slack, webhook)
    _write(
        root / "automations" / "weekly-sweep" / "automation.md",
        """
---
worker: foreman
triggers:
  - provider: schedule
    event: cron_fired
    schedule:
      name: weekly-cve-cron
      cron: "@weekly"
---
Run a weekly dependency vulnerability sweep.
""",
    )
    _write(
        root / "automations" / "github-cve" / "automation.md",
        """
---
stage: assess
triggers:
  - provider: github
    event: issue_labeled
    filter:
      repos:
        - acme/web-app
      labels:
        - security
---
Investigate the security-labeled GitHub issue.
""",
    )
    _write(
        root / "automations" / "slack-alert" / "automation.md",
        """
---
worker: foreman
triggers:
  - provider: slack
    event: app_mention
    filter:
      channels:
        - C01SECURITY
---
Respond to the security alert from Slack.
""",
    )
    _write(
        root / "automations" / "scanner-webhook" / "automation.md",
        """
---
worker: foreman
triggers:
  - provider: webhook
    event: alert_received
    filter:
      webhook: scanner-alerts
---
Triage the incoming scanner vulnerability alert.
""",
    )

    # Scorer
    _write(
        root / "scorers" / "remediation-quality" / "scorer.md",
        """
---
name: Remediation Quality
description: Evaluates whether the CVE fix is minimal and verified.
workers:
  - remediator
labels:
  - value: pass
    score: 1.0
    description: Minimal upgrade with tests passing.
  - value: fail
    score: 0.0
    description: Incomplete or unverified fix.
passingScore: 0.8
samplingRate: 50
---
Verify that the patch upgrades only the vulnerable package and includes test output.
""",
    )

    # Benchmark suite + task
    _write(
        root / "benchmarks" / "cve-suite" / "suite.yaml",
        """
name: CVE Remediation Suite
description: Regression benchmark for CVE triage and remediation.
worker: remediator
tasks:
  - lodash-prototype-pollution
""",
    )
    _write(
        root / "benchmarks" / "cve-suite" / "tasks" / "lodash-prototype-pollution.yaml",
        """
title: Upgrade lodash
prompt: Remediate CVE-2020-8203 in acme/web-app.
successCriteria: lodash upgraded to >=4.17.19 with tests passing.
""",
    )

    return root


def _non_empty_gate() -> Gate[str]:
    def _check(artifact: Artifact[Any], _evidence: Evidence) -> Verdict:
        if str(artifact.payload).strip():
            return Verdict(judgement="passed", reasons=("Output is non-empty.",))
        return Verdict(judgement="failed", reasons=("Output must be non-empty.",))

    return Gate(name="non_empty", check=_check, version="1")


@pytest.mark.anyio
async def test_parse_and_load_realistic_warp_ofs_directory(tmp_path: Path) -> None:
    root = _build_realistic_warp_factory(tmp_path / "cve-factory")

    spec = parse_ofs_directory(root)
    assert spec.name == "cve-remediation"
    assert spec.schema_version == WARP_OFS_SCHEMA_VERSION
    assert set(spec.workers) == {"foreman", "assessor", "remediator"}
    assert set(spec.skill_names) == {"cve-triage", "shared-policy"}
    assert spec.workers["remediator"].skill_names == ("cve-triage",)
    assert "linux-node" in spec.runners
    assert "scanner-alerts" in spec.webhooks
    assert "remediation-quality" in spec.scorers
    assert "cve-suite" in spec.benchmarks
    assert len(spec.benchmarks["cve-suite"].tasks) == 1

    bundle = load_ofs_bundle(
        root,
        model=TestModel(custom_output_text="ok"),
        gates={"non_empty": _non_empty_gate()},
        methodologies={"recording": _RecordingMethodology()},
        secrets={"SCANNER_WEBHOOK_SECRET": "top-secret"},
    )

    # Factory structure & bindings
    assert bundle.factory.name == "cve-remediation"
    assert bundle.factory.version == "2"
    assert bundle.factory.budget == Budget(max_tokens=20000, on_exceed="halt")
    assert [st.name for st in bundle.factory.stations] == ["assess", "remediate"]

    remediate_station = bundle.factory.stations[1]
    assert remediate_station.gate is not None
    assert remediate_station.gate.name == "non_empty"
    assert remediate_station.budget == Budget(max_tokens=8000, on_exceed="halt")
    assert isinstance(remediate_station.approval, Checkpoint)
    assert remediate_station.approval.approvers == ("security-lead",)
    assert remediate_station.approval.reason is not None
    assert "Approve the dependency upgrade" in remediate_station.approval.reason
    assert len(bundle.factory.rework) == 1
    assert bundle.factory.rework[0].limit == 2

    # Skills capability attached with read_files=True and worker-scoped precedence
    remediator_agent = bundle.workers["remediator"]
    skills_caps = [
        c
        for c in remediator_agent._root_capability.capabilities  # type: ignore[attr-defined]
        if isinstance(c, Skills)
    ]
    assert len(skills_caps) == 1
    assert skills_caps[0].read_files is True
    catalog = await skills_caps[0].load()
    by_name = {s.name: s for s in catalog.skills}
    assert set(by_name) == {"cve-triage", "shared-policy"}
    assert "Remediator-specific override" in by_name["cve-triage"].description
    assert catalog.skipped == ()

    # Typed Triggers compiled from automations/ + webhooks/
    assert len(bundle.triggers) == 4
    assert any(isinstance(t, CronTrigger) and t.schedule == "0 0 * * 0" for t in bundle.triggers)
    assert any(
        isinstance(t, GitHubTrigger)
        and "issues" in t.events
        and "labeled" in t.actions
        and "security" in t.labels
        for t in bundle.triggers
    )
    assert any(isinstance(t, SlackTrigger) and "C01SECURITY" in t.channels for t in bundle.triggers)
    assert any(
        isinstance(t, WebhookTrigger)
        and t.secret == "top-secret"
        and t.delivery_id_header == "X-Scanner-Delivery"
        for t in bundle.triggers
    )


@pytest.mark.anyio
async def test_execute_loaded_warp_ofs_factory_end_to_end_with_test_model(tmp_path: Path) -> None:
    root = _build_realistic_warp_factory(tmp_path / "run-factory")
    factory = load_ofs(
        root,
        model=TestModel(
            call_tools=[],
            custom_output_text="Upgraded lodash to 4.17.21; all tests green.",
        ),
        gates={"non_empty": _non_empty_gate()},
        methodologies={"recording": _RecordingMethodology()},
    )

    store = MemoryStore()
    run = await factory.run(Goal("Remediate CVE-2020-8203 in acme/web-app"), store=store)
    assert run.outcome == "waiting"
    assert run.waiting is not None
    assert run.waiting.station == "remediate"

    approved_run = await factory.resume(run.approve(by="security-lead"), store=store)
    assert approved_run.outcome == "passed"
    assert approved_run.steps[-1].output_ref is not None
    final_artifact = await store.get(approved_run.steps[-1].output_ref, str)
    assert final_artifact.payload == "Upgraded lodash to 4.17.21; all tests green."


@pytest.mark.anyio
async def test_load_ofs_auto_detects_directory_and_preserves_single_file_yaml(
    tmp_path: Path,
) -> None:
    # 1. Single-file YAML manifest (backwards compatibility)
    single_file = _write(
        tmp_path / "single.yaml",
        """
ofs_version: "0.1"
name: legacy-single
version: "1"
stations:
  - name: draft
    worker:
      model: test
      instructions: Draft a brief note.
""",
    )
    single_factory = load_ofs(
        single_file, model=TestModel(call_tools=[], custom_output_text="single-ok")
    )
    assert single_factory.name == "legacy-single"
    single_store = MemoryStore()
    single_run = await single_factory.run(Goal("Write note"), store=single_store)
    assert single_run.outcome == "passed"
    assert single_run.steps[-1].output_ref is not None
    single_artifact = await single_store.get(single_run.steps[-1].output_ref, str)
    assert single_artifact.payload == "single-ok"

    # 2. Warp OFS directory auto-detected by load_ofs(dir_path)
    warp_dir = _build_realistic_warp_factory(tmp_path / "warp-dir", include_extensions=False)
    dir_factory = load_ofs(warp_dir, model=TestModel(call_tools=[], custom_output_text="dir-ok"))
    assert dir_factory.name == "cve-remediation"
    assert [st.name for st in dir_factory.stations] == ["assess", "remediate"]


@pytest.mark.anyio
async def test_export_ofs_directory_round_trip_for_factory_and_bundle(tmp_path: Path) -> None:
    # Round-trip a pure Python Factory
    writer = Agent(
        TestModel(custom_output_text="written"),
        name="writer",
        instructions="Write clear prose.",
        description="Drafting worker.",
    )
    reviewer = Agent(
        TestModel(custom_output_text="reviewed"),
        name="reviewer",
        instructions="Review drafts for accuracy.",
        description="Review worker.",
    )

    async def _write_step(ctx: StationContext[Any], item: Any) -> str:
        res = await ctx.run_agent(writer, str(item))
        return str(res.output)

    async def _review_step(ctx: StationContext[Any], item: Any) -> str:
        res = await ctx.run_agent(reviewer, str(item))
        return str(res.output)

    draft_station = Station(
        name="draft",
        function=_write_step,
        input_type=Goal,
        output_type=str,
        agents=(writer,),
    )
    review_station = Station(
        name="review",
        function=_review_step,
        input_type=str,
        output_type=str,
        gate=_non_empty_gate(),
        agents=(reviewer,),
        approval=Checkpoint(approvers=("editor",), reason="Final editorial sign-off."),
        budget=Budget(max_tokens=5000),
    )
    original = Factory(
        "editorial-factory",
        [draft_station, review_station],
        rework=[Rework(station=review_station, to=draft_station, limit=2, on_limit="escalate")],
        version="3",
        budget=Budget(max_tokens=15000),
    )

    export_dir = export_ofs_directory(original, tmp_path / "exported-factory", default_model="test")
    assert (export_dir / "factory.yaml").is_file()
    assert (export_dir / "stages" / "draft.md").is_file()
    assert (export_dir / "stages" / "review.md").is_file()
    assert (export_dir / "workers" / "writer" / "worker.md").is_file()
    assert (export_dir / "workers" / "reviewer" / "worker.md").is_file()

    reloaded = load_ofs_directory(
        export_dir,
        model=TestModel(call_tools=[], custom_output_text="roundtrip-ok"),
        gates={"non_empty": _non_empty_gate()},
    )
    assert reloaded.name == "editorial-factory"
    assert reloaded.version == "3"
    assert reloaded.budget == Budget(max_tokens=15000)
    assert [st.name for st in reloaded.stations] == ["draft", "review"]
    assert isinstance(reloaded.stations[1].approval, Checkpoint)
    assert reloaded.stations[1].approval.approvers == ("editor",)
    assert reloaded.stations[1].budget == Budget(max_tokens=5000)
    assert len(reloaded.rework) == 1

    store = MemoryStore()
    run = await reloaded.run(Goal("Publish article"), store=store)
    assert run.outcome == "waiting"
    done = await reloaded.resume(run.approve(by="editor"), store=store)
    assert done.outcome == "passed"
    assert done.steps[-1].output_ref is not None
    done_artifact = await store.get(done.steps[-1].output_ref, str)
    assert done_artifact.payload == "roundtrip-ok"

    # Round-trip a full OFSDirectoryBundle preserving skills, runners, webhooks, etc.
    src_root = _build_realistic_warp_factory(tmp_path / "src-bundle")
    src_bundle = load_ofs_bundle(
        src_root,
        model=TestModel(custom_output_text="bundle-ok"),
        gates={"non_empty": _non_empty_gate()},
        methodologies={"recording": _RecordingMethodology()},
    )
    exported_bundle_dir = export_ofs_directory(src_bundle, tmp_path / "exported-bundle")
    reloaded_bundle = load_ofs_bundle(
        exported_bundle_dir,
        model=TestModel(custom_output_text="bundle-ok"),
        gates={"non_empty": _non_empty_gate()},
        methodologies={"recording": _RecordingMethodology()},
    )
    assert set(reloaded_bundle.runners) == {"linux-node"}
    assert set(reloaded_bundle.webhooks) == {"scanner-alerts"}
    assert set(reloaded_bundle.automations) == set(src_bundle.automations)
    assert set(reloaded_bundle.scorers) == {"remediation-quality"}
    assert set(reloaded_bundle.benchmarks) == {"cve-suite"}
    assert set(reloaded_bundle.spec.skill_names) == {"cve-triage", "shared-policy"}


def test_default_allow_imports_false_rejects_dotted_gate_and_methodology(tmp_path: Path) -> None:
    root = _build_realistic_warp_factory(tmp_path / "imports-blocked", include_extensions=False)
    _write(
        root / "factory.yaml",
        """
schemaVersion: "0.2.0"
name: import-security-check
repositories: []
workerDefaults:
  model: test
blueprint:
  worker: foreman
  start:
    to: assess
  stages:
    assess:
      worker: assessor
      prompt:
        file: stages/assess.md
      to: end
      x-pydantic-factory:
        gate: pydantic_ai_factory.gates:Gate
""",
    )
    with pytest.raises(OFSResolutionError, match="allow_imports=True"):
        load_ofs_directory(root, model=TestModel())


def test_path_traversal_and_symlink_escape_are_rejected(tmp_path: Path) -> None:
    secret_file = _write(tmp_path / "outside-secret.md", "TOP SECRET OUTSIDE ROOT")

    # 1. Relative '..' traversal in stage prompt.file
    dotdot_root = _build_realistic_warp_factory(tmp_path / "dotdot", include_extensions=False)
    _write(
        dotdot_root / "factory.yaml",
        """
schemaVersion: "0.2.0"
name: dotdot-test
repositories: []
workerDefaults:
  model: test
blueprint:
  worker: foreman
  start:
    to: assess
  stages:
    assess:
      worker: assessor
      prompt:
        file: ../outside-secret.md
      to: end
""",
    )
    with pytest.raises(OFSPathError, match="\\.\\."):
        parse_ofs_directory(dotdot_root)

    # 2. Absolute path in stage prompt.file
    abs_root = _build_realistic_warp_factory(tmp_path / "abs", include_extensions=False)
    _write(
        abs_root / "factory.yaml",
        f"""
schemaVersion: "0.2.0"
name: abs-test
repositories: []
workerDefaults:
  model: test
blueprint:
  worker: foreman
  start:
    to: assess
  stages:
    assess:
      worker: assessor
      prompt:
        file: {secret_file}
      to: end
""",
    )
    with pytest.raises(OFSPathError, match="relative"):
        parse_ofs_directory(abs_root)

    # 3. Symlink inside stages/ pointing outside the OFS root
    sym_stage_root = _build_realistic_warp_factory(tmp_path / "sym-stage", include_extensions=False)
    (sym_stage_root / "stages" / "assess.md").unlink()
    (sym_stage_root / "stages" / "assess.md").symlink_to(secret_file)
    with pytest.raises(OFSPathError, match="outside"):
        parse_ofs_directory(sym_stage_root)

    # 4. Symlink inside skills/ pointing outside the OFS root
    sym_skill_root = _build_realistic_warp_factory(tmp_path / "sym-skill", include_extensions=False)
    outside_skill_dir = tmp_path / "outside-skill"
    _write(
        outside_skill_dir / "SKILL.md",
        """
---
name: escaped
description: Escaped skill.
---
Escaped body.
""",
    )
    (sym_skill_root / "skills" / "escaped").symlink_to(outside_skill_dir)
    with pytest.raises(OFSPathError, match="outside"):
        parse_ofs_directory(sym_skill_root)


def test_warp_ofs_validation_rules_reject_invalid_manifests(tmp_path: Path) -> None:
    # Duplicate YAML key rejected
    dup_root = _build_realistic_warp_factory(tmp_path / "dup-yaml", include_extensions=False)
    _write(
        dup_root / "factory.yaml",
        """
schemaVersion: "0.2.0"
name: first
name: second
repositories: []
workerDefaults:
  model: test
""",
    )
    with pytest.raises(OFSValidationError, match="Duplicate YAML key"):
        parse_ofs_directory(dup_root)

    # Unknown non-x- field rejected
    unknown_root = _build_realistic_warp_factory(tmp_path / "unknown-key", include_extensions=False)
    _write(
        unknown_root / "factory.yaml",
        """
schemaVersion: "0.2.0"
name: unknown-key
mysteryField: true
repositories: []
workerDefaults:
  model: test
""",
    )
    with pytest.raises(OFSValidationError, match="x-"):
        parse_ofs_directory(unknown_root)

    # Credential-bearing deliveryIdHeader rejected in webhook
    bad_wh_root = _build_realistic_warp_factory(tmp_path / "bad-webhook", include_extensions=False)
    _write(
        bad_wh_root / "webhooks" / "scanner-alerts.yaml",
        """
authMode: token
secretName: MY_SECRET
deliveryIdHeader: Authorization
""",
    )
    with pytest.raises(OFSValidationError, match="deliveryIdHeader"):
        parse_ofs_directory(bad_wh_root)

    # Linux runner missing dockerImage rejected
    bad_runner_root = _build_realistic_warp_factory(
        tmp_path / "bad-runner", include_extensions=False
    )
    _write(
        bad_runner_root / "runners" / "linux-node.yaml",
        """
platform:
  os: linux
  linux: {}
""",
    )
    with pytest.raises(OFSValidationError, match="dockerImage"):
        parse_ofs_directory(bad_runner_root)


@pytest.mark.anyio
async def test_review_regressions_webhook_auth_export_symlinks_nested_scopes_and_auto_model(
    tmp_path: Path,
) -> None:
    # 1. Missing webhook secret never emits an unsigned WebhookTrigger
    root = _build_realistic_warp_factory(tmp_path / "missing-secret", include_extensions=False)
    bundle_no_secret = load_ofs_bundle(
        root, model=TestModel(call_tools=[], custom_output_text="ok")
    )
    assert not any(isinstance(t, WebhookTrigger) for t in bundle_no_secret.triggers)

    # 2. Disabled webhook referenced by an enabled automation is skipped
    disabled_root = _build_realistic_warp_factory(
        tmp_path / "disabled-webhook", include_extensions=False
    )
    _write(
        disabled_root / "webhooks" / "scanner-alerts.yaml",
        """
enabled: false
authMode: signature
signatureScheme: hmac_sha256_hex
secretName: SCANNER_WEBHOOK_SECRET
""",
    )
    bundle_disabled = load_ofs_bundle(
        disabled_root,
        model=TestModel(call_tools=[], custom_output_text="ok"),
        secrets={"SCANNER_WEBHOOK_SECRET": "top-secret"},
    )
    assert not any(isinstance(t, WebhookTrigger) for t in bundle_disabled.triggers)

    # 3. Standalone webhook trigger has a default to_goal mapper when secret is provided
    standalone_root = _build_realistic_warp_factory(
        tmp_path / "standalone-webhook", include_extensions=False
    )
    _write(
        standalone_root / "webhooks" / "standalone.yaml",
        """
enabled: true
authMode: token
secretName: STANDALONE_SECRET
""",
    )
    bundle_standalone = load_ofs_bundle(
        standalone_root,
        model=TestModel(call_tools=[], custom_output_text="ok"),
        secrets={"STANDALONE_SECRET": "s3cr3t"},
    )
    standalone_triggers = [
        t
        for t in bundle_standalone.triggers
        if isinstance(t, WebhookTrigger) and t.name == "standalone"
    ]
    assert len(standalone_triggers) == 1
    assert standalone_triggers[0].to_goal is not None

    # 4. export_ofs_directory refuses symlinks inside target_dir
    outside_target = _write(tmp_path / "outside.txt", "do-not-overwrite\n")
    poisoned_dest = tmp_path / "poisoned-export"
    (poisoned_dest / "stages").mkdir(parents=True)
    (poisoned_dest / "stages" / "assess.md").symlink_to(outside_target)
    with pytest.raises(OFSPathError, match="symlink"):
        export_ofs_directory(bundle_no_secret, poisoned_dest)
    assert outside_target.read_text(encoding="utf-8") == "do-not-overwrite\n"

    # 5. model: "auto" without explicit model= or default_model raises OFSValidationError
    auto_root = tmp_path / "auto-model"
    _write(
        auto_root / "factory.yaml",
        """
schemaVersion: "0.2.0"
name: auto-factory
workerDefaults:
  model: auto
blueprint:
  worker: lead
  start:
    to: step1
  stages:
    step1:
      worker: lead
      prompt: Do the work.
      to: end
""",
    )
    _write(
        auto_root / "workers" / "lead" / "worker.md",
        """
---
workerRole: foreman
---
Lead worker.
""",
    )
    with pytest.raises(OFSValidationError, match="auto"):
        load_ofs_directory(auto_root)

    # 6. Nested scope after a leaf stage accepts str input and executes cleanly
    nested_root = tmp_path / "nested-scope"
    _write(
        nested_root / "factory.yaml",
        """
schemaVersion: "0.2.0"
name: nested-factory
workerDefaults:
  model: test
blueprint:
  worker: lead
  start:
    to: intake
  stages:
    intake:
      worker: lead
      prompt: Intake step.
      to: subflow
    subflow:
      worker: lead
      start:
        to: inner
      stages:
        inner:
          worker: lead
          prompt: Inner step.
          to: end
      to: end
""",
    )
    _write(
        nested_root / "workers" / "lead" / "worker.md",
        """
---
workerRole: foreman
---
Lead worker.
""",
    )
    nested_factory = load_ofs_directory(
        nested_root, model=TestModel(call_tools=[], custom_output_text="nested-ok")
    )
    nested_store = MemoryStore()
    nested_run = await nested_factory.run(Goal("Run nested"), store=nested_store)
    assert nested_run.outcome == "passed"
