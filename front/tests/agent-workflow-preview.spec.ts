import { expect, test, type Page, type Route } from "@playwright/test";
import type { AgentImportArtifactOut, AgentImportCaseOut, AgentImportMessageOut } from "../src/api/types";
import { buildAgentWorkflow } from "../src/features/agent-import/workflow";

const NOW = "2026-10-20T08:00:00.000Z";

function caseData(): AgentImportCaseOut {
  return {case_id: "workflow-case", workspace_id: "default", status: "READY_FOR_REVIEW", source_mode: "LOCAL_PATH",
    source_ref: "agent-case:workflow-case", dataset_fingerprint: "a".repeat(32), analysis_category: "BOTTOM_UP", source_profile: "Example import",
    format_details: null, interaction_mode: "autonomous", autonomous_attempt_used: 1, guided_attempt_no: 0,
    context_revision: 1, version: 4, stop_requested_at: null, candidate_zp_sha256: "b".repeat(64), verification: {passed: true},
    dataset_id: null, dataset_slug: null, created_at: NOW, updated_at: NOW, delivery_policy: "manual", ever_published: false};
}

function message(identifier: string, sequence: number, event: string, content: string, actor = "SYSTEM"): AgentImportMessageOut {
  return {message_id: identifier, case_id: "workflow-case", sequence_no: sequence, context_revision: 1, sender_type: actor,
    message_kind: "STATUS", content, structured_payload: {event}, created_at: NOW};
}

async function json(route: Route, value: unknown, status = 200) {
  await route.fulfill({status, contentType: "application/json", body: JSON.stringify(value)});
}

async function setup(page: Page, options: {beforePreview?: () => Promise<void>; previewError?: boolean} = {}) {
  const state = {item: caseData(), messages: [message("created", 1, "case_created", "Case received."), message("ready", 2, "ready_for_review", "Candidate passed deep validation.")], artifacts: [] as AgentImportArtifactOut[], approvals: 0, previewVersions: [] as string[], approvalHeaders: {} as Record<string, string>};
  await page.route("**/api/v1/**", async route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    if (path.endsWith("/preview/spectrum")) return json(route, {case_id: state.item.case_id, version: state.item.version, candidate_sha256: state.item.candidate_zp_sha256,
      spectrum_id: "spectrum-1", run_id: "run-1", ms_level: 2, scan: 7, native_id: "scan=7", rt_seconds: 12,
      mz: [100, 200], intensity: [0, 25], total_peak_count: 2, displayed_peak_count: 2});
    if (path.endsWith("/preview")) {
      state.previewVersions.push(url.searchParams.get("version") ?? "");
      await options.beforePreview?.();
      if (options.previewError) return json(route, {detail: {code: "AGENT_PREVIEW_CHANGED", message: "The candidate changed. Open the latest preview."}}, 409);
      const section = url.searchParams.get("section") ?? "matches";
      const records: Record<string, unknown[]> = {
        matches: [{id: "match-1", source_record_id: "one", sequence: "PEPTIDE", run: "Run A", charge: 2, rt_seconds: 12, q_value: null,
          spectrum_id: "spectrum-1", spectrum_link_state: "DIRECT", source_fields: {zero: 0, missing: null}},
          {id: "match-2", source_record_id: "two", sequence: "ANOTHER", run: "Run A", spectrum_link_state: "MISSING", spectrum_id: null}],
        peptides: [{id: "peptide-1", sequence: "PEPTIDE", modified_sequences: [], protein_count: 1, match_count: 1}],
        proteins: [{id: "protein-1", accession: "P1", name: null, gene: null, sequence: "MPEPTIDEK", sequence_state: "DIRECT", peptide_count: 1, match_count: 2}],
        spectra: [{id: "spectrum-1", spectrum_id: "spectrum-1", run: "Run A", ms_level: 2, scan: 7, native_id: "scan=7", rt_seconds: 12}],
      };
      return json(route, {case_id: state.item.case_id, version: state.item.version, candidate_sha256: state.item.candidate_zp_sha256, read_only: true,
        analysis_category: "BOTTOM_UP", source_profile: "Example import", semantic_available: true, section,
        counts: {matches: 2, peptides: 1, proteins: 1, spectra: 1}, items: records[section], total: records[section].length, page: 1, page_size: 25, warnings: []});
    }
    if (path.endsWith("/review/approve")) {
      state.approvals += 1;
      state.approvalHeaders = request.headers();
      state.item = {...state.item, status: "SUCCESS", version: state.item.version + 1, dataset_id: 17, dataset_slug: "preview-output", ever_published: true};
      return json(route, state.item);
    }
    if (path.endsWith("/messages")) return json(route, state.messages);
    if (path.endsWith("/artifacts")) return json(route, state.artifacts);
    if (path.endsWith("/revisions")) return json(route, {active_revision_id: "legacy", revisions: []});
    if (path.endsWith("/workflow-case")) return json(route, state.item);
    return json(route, []);
  });
  return state;
}

test("workflow is built from recorded events, not future phases", () => {
  const item = {...caseData(), status: "ANALYZING", candidate_zp_sha256: null};
  const nodes = buildAgentWorkflow(item, [message("one", 1, "case_created", "Received")], []);
  expect(nodes.map(node => node.title)).toEqual(["Import case received"]);
  expect(nodes.some(node => node.preview)).toBe(false);
});

test("new messages grow the workflow without duplicating previous nodes", async ({page}) => {
  const state = await setup(page);
  state.item = {...state.item, status: "ANALYZING", candidate_zp_sha256: null};
  state.messages = [message("created", 1, "case_created", "Case received.")];
  await page.goto("/agent-import-cases/workflow-case");
  await expect(page.getByTestId("agent-workflow-node")).toHaveCount(1);
  await expect(page.getByTestId("agent-candidate-preview-node")).toHaveCount(0);
  state.messages.push(message("research", 2, "analyzing", "Inspecting source files.", "AGENT_1"));
  await expect(page.getByTestId("agent-workflow-node")).toHaveCount(2);
  await page.getByTestId("agent-workflow-node").first().click();
  await expect(page.getByTestId("agent-workflow-node-detail")).toContainText("Case received.");
  await expect(page.getByLabel("Follow latest")).not.toBeChecked();
  await page.getByLabel("Follow latest").check();
  await expect(page.getByTestId("agent-workflow-node-detail")).toContainText("Inspecting source files.");
  await expect(page.getByTestId("agent-workflow-node")).toHaveCount(2);
});

test("candidate node opens actual data and approval is gated on successful preview", async ({page}) => {
  let releasePreview!: () => void;
  const gate = new Promise<void>(resolve => {releasePreview = resolve;});
  const state = await setup(page, {beforePreview: () => gate});
  await page.goto("/agent-import-cases/workflow-case");
  await expect(page.getByRole("button", {name: "Confirm and import", exact: true})).toHaveCount(0);
  await page.getByTestId("agent-candidate-preview-node").click();
  const preview = page.getByRole("dialog", {name: "Candidate preview", exact: true});
  await expect(preview).toBeVisible();
  await expect(preview.getByRole("button", {name: "Confirm and import", exact: true})).toBeDisabled();
  expect(state.approvals).toBe(0);
  releasePreview();
  await expect(preview.getByRole("button", {name: "Inspect one", exact: true})).toBeVisible();
  await expect(preview.getByRole("button", {name: "Confirm and import", exact: true})).toBeEnabled();
  await preview.getByRole("button", {name: "Inspect one", exact: true}).click();
  await expect(preview.locator("pre")).toContainText('"zero": 0');
  await expect(preview.locator("pre")).toContainText('"missing": null');
  await preview.getByRole("button", {name: "View linked spectrum"}).click();
  await expect(preview.getByTestId("candidate-spectrum-plot")).toBeVisible();
  await expect(preview.getByRole("img", {name: "Actual candidate spectrum, scan 7, MS2"})).toBeVisible();
  await preview.getByRole("tab", {name: /^Proteins/}).click();
  await preview.getByRole("button", {name: "Inspect P1", exact: true}).click();
  await expect(preview.locator("pre")).toContainText("MPEPTIDEK");
  await preview.getByRole("tab", {name: /^Peptides/}).click();
  await expect(preview.getByRole("button", {name: "Inspect PEPTIDE", exact: true})).toBeVisible();
  await preview.getByRole("tab", {name: /^Spectra/}).click();
  await expect(preview.getByRole("button", {name: "Inspect scan=7", exact: true})).toBeVisible();
  expect(await preview.innerText()).not.toMatch(/[\u3400-\u9fff]/);
  expect(state.approvals).toBe(0);
  await preview.getByRole("button", {name: "Confirm and import", exact: true}).click();
  await expect(preview).toHaveCount(0);
  await expect(page.getByRole("link", {name: "Open dataset", exact: true})).toHaveAttribute("href", "/datasets/preview-output");
  expect(state.approvals).toBe(1);
  expect(state.approvalHeaders["if-match"]).toBe('"4"');
});

test("Follow latest keeps the latest node visible in a long recorded workflow", async ({page}) => {
  const state = await setup(page);
  state.item = {...state.item, status: "ANALYZING", candidate_zp_sha256: null};
  state.messages = Array.from({length: 20}, (_, index) => message(`recorded-${index}`, index + 1, "analyzing", `Recorded source event ${index + 1}.`, "AGENT_1"));
  await page.goto("/agent-import-cases/workflow-case");
  await expect(page.getByTestId("agent-workflow-node")).toHaveCount(20);
  await expect.poll(() => page.evaluate(() => {
    const pane = document.querySelector(".agent-workflow-scroller")!.getBoundingClientRect();
    const selected = document.querySelector(".agent-workflow-selected")!.getBoundingClientRect();
    return selected.top < pane.bottom && selected.bottom > pane.top;
  })).toBe(true);
  await page.getByLabel("Follow latest").uncheck();
  await page.getByTestId("agent-workflow-node").first().click();
  await expect(page.getByLabel("Follow latest")).not.toBeChecked();
  await expect(page.getByTestId("agent-workflow-node-detail")).toContainText("Recorded source event 1.");
});

test("closing a preview does not import a dataset", async ({page}) => {
  const state = await setup(page);
  await page.goto("/agent-import-cases/workflow-case");
  await page.getByTestId("agent-candidate-preview-node").click();
  await expect(page.getByRole("button", {name: "Confirm and import", exact: true})).toBeEnabled();
  await page.getByRole("button", {name: "Back to workflow", exact: true}).click();
  await expect(page.getByRole("dialog", {name: "Candidate preview", exact: true})).toHaveCount(0);
  expect(state.approvals).toBe(0);
});

test("preview failures never enable confirmation", async ({page}) => {
  const state = await setup(page, {previewError: true});
  await page.goto("/agent-import-cases/workflow-case");
  await page.getByTestId("agent-candidate-preview-node").click();
  await expect(page.getByRole("dialog").getByRole("alert")).toContainText("candidate changed");
  await expect(page.getByRole("button", {name: "Confirm and import", exact: true})).toBeDisabled();
  expect(state.approvals).toBe(0);
});

test("a new candidate version closes the stale preview and requires reopening it", async ({page}) => {
  const state = await setup(page);
  await page.goto("/agent-import-cases/workflow-case");
  await page.getByTestId("agent-candidate-preview-node").click();
  await expect(page.getByRole("button", {name: "Confirm and import", exact: true})).toBeEnabled();
  state.item = {...state.item, version: 5, candidate_zp_sha256: "c".repeat(64)};
  await expect(page.getByRole("dialog", {name: "Candidate preview", exact: true})).toHaveCount(0);
  expect(state.approvals).toBe(0);
  await page.getByTestId("agent-candidate-preview-node").click();
  await expect(page.getByRole("button", {name: "Confirm and import", exact: true})).toBeEnabled();
  expect(state.previewVersions).toEqual(["4", "5"]);
});

test("the sidebar exposes only evidence for the selected workflow node", async ({page}) => {
  const state = await setup(page);
  const report = {schema_version: 1, dataset_id: 17, source_case_id: "workflow-case", provenance: "VALIDATED_FACTS", enforcement: "ENFORCED", entities: [], views: [], missing_inputs: [], ambiguities: [], warnings: []};
  state.item = {...state.item, status: "SUCCESS", dataset_id: 17, dataset_slug: "preview-output", ever_published: true, verification: {dataset_capability_report: report}};
  state.messages = [message("created", 1, "case_created", "Case received."),
    {...message("blueprint", 2, "strategy_ready", "Research recorded.", "AGENT_1"), structured_payload: {event: "strategy_ready", strategy: {blueprint: {dataset_family: "Recorded research", executive_summary: "Research evidence."}}}},
    {...message("mapping", 3, "candidate_ready", "Mapping recorded.", "AGENT_2"), structured_payload: {event: "candidate_ready", candidate: {zp_conversion_plan: {declarative_plan: {plan_id: "recorded-plan", sources: [], field_mappings: []}}}}},
    {...message("validated", 4, "ready_for_review", "Validation recorded."), structured_payload: {event: "ready_for_review", verification: {dataset_capability_report: report}}},
    message("imported", 5, "import_success", "Dataset registered.")];
  await page.goto("/agent-import-cases/workflow-case");
  const sidebar = page.getByRole("complementary", {name: "Case details and actions"});
  await expect(sidebar.getByRole("link", {name: "Open dataset", exact: true})).toBeVisible();
  await expect(sidebar.getByRole("heading", {name: "Agent 1 Dataset Blueprint", exact: true})).toHaveCount(0);
  await expect(sidebar.getByRole("heading", {name: "ZP mapping plan", exact: true})).toHaveCount(0);
  await expect(sidebar.getByTestId("dataset-capability-report")).toHaveCount(0);
  await expect(sidebar.getByTestId("agent-node-technical-details")).not.toHaveAttribute("open", "");
  await expect(sidebar.getByRole("button", {name: "Save default import", exact: true})).not.toBeVisible();
  await expect(sidebar.getByLabel("Published delivery feedback")).not.toBeVisible();
  await page.getByLabel("Follow latest").uncheck();
  await page.getByTestId("agent-workflow-node").filter({hasText: "Dataset Blueprint ready"}).click();
  await expect(sidebar.getByTestId("agent-node-blueprint")).toContainText("Recorded research");
  await expect(sidebar.getByRole("link", {name: "Open dataset", exact: true})).toHaveCount(0);
  await page.getByTestId("agent-workflow-node").filter({hasText: "Candidate mapping proposed"}).click();
  await expect(sidebar.getByTestId("agent-node-mapping")).toContainText("recorded-plan");
  await expect(sidebar.getByTestId("agent-node-blueprint")).toHaveCount(0);
  await page.getByTestId("agent-workflow-node").filter({hasText: "Candidate validation completed"}).click();
  await expect(sidebar.getByTestId("dataset-capability-report")).toBeVisible();
  await expect(sidebar.getByTestId("agent-node-mapping")).toHaveCount(0);
  await page.getByTestId("agent-workflow-node").filter({hasText: "Import committed"}).click();
  await sidebar.getByText("Delivery options", {exact: true}).click();
  await expect(sidebar.getByRole("button", {name: "Save default import", exact: true})).toBeVisible();
  await sidebar.getByText("Report a problem", {exact: true}).click();
  await expect(sidebar.getByLabel("Published delivery feedback")).toBeVisible();
});

test("historical nodes do not use newer blueprints, mappings, or a prior candidate's review", async ({page}) => {
  const state = await setup(page);
  state.item = {...state.item, status: "BUILDING", context_revision: 2};
  state.messages = [
    {...message("research-1", 1, "strategy_ready", "Original research.", "AGENT_1"), structured_payload: {event: "strategy_ready", strategy: {blueprint: {dataset_family: "Original family"}}}},
    {...message("candidate-1", 2, "candidate_ready", "Original candidate.", "AGENT_2"), structured_payload: {event: "candidate_ready", candidate: {zp_conversion_plan: {declarative_plan: {plan_id: "original-plan"}}}}},
    {...message("review-1", 3, "review_approved", "Original candidate approved.", "AGENT_1"), structured_payload: {event: "review_approved", review: {status: "APPROVED"}}},
    {...message("research-2", 4, "strategy_ready", "Updated research.", "AGENT_1"), context_revision: 2, structured_payload: {event: "strategy_ready", strategy: {blueprint: {dataset_family: "Updated family"}}}},
    {...message("candidate-2", 5, "candidate_ready", "Updated candidate.", "AGENT_2"), context_revision: 2, structured_payload: {event: "candidate_ready", candidate: {zp_conversion_plan: {declarative_plan: {plan_id: "updated-plan"}}}}},
  ];
  await page.goto("/agent-import-cases/workflow-case");
  const details = page.getByTestId("agent-workflow-node-detail");
  await expect(details.getByTestId("agent-node-mapping")).toContainText("updated-plan");
  await expect(details.getByText("APPROVED", {exact: true})).toHaveCount(0);
  await page.getByLabel("Follow latest").uncheck();
  await page.getByTestId("agent-workflow-node").filter({hasText: "Original candidate."}).click();
  await expect(details.getByTestId("agent-node-mapping")).toContainText("original-plan");
  await expect(details.getByText("APPROVED", {exact: true})).toHaveCount(0);
  await page.getByTestId("agent-workflow-node").filter({hasText: "Original candidate approved."}).click();
  await expect(details.getByText("APPROVED", {exact: true})).toBeVisible();
  await page.getByTestId("agent-workflow-node").filter({hasText: "Original research."}).click();
  await expect(details.getByTestId("agent-node-blueprint")).toContainText("Original family");
  await expect(details.getByText("Updated family", {exact: true})).toHaveCount(0);
  await page.getByTestId("agent-workflow-node").filter({hasText: "Updated research."}).click();
  await expect(details.getByTestId("agent-node-blueprint")).toContainText("Updated family");
});

test("current answer controls and a draft remain available while inspecting history", async ({page}) => {
  const state = await setup(page);
  state.item = {...state.item, status: "NEEDS_USER", context_revision: 2};
  state.messages = [message("root", 1, "case_created", "Original submission."), {...message("question", 2, "candidate_needs_user", "Confirm the acquisition mode.", "AGENT_2"), context_revision: 2}];
  await page.goto("/agent-import-cases/workflow-case");
  await page.getByLabel("Your answer", {exact: true}).fill("Acquisition mode is DDA.");
  await page.getByLabel("Follow latest").uncheck();
  await page.getByTestId("agent-workflow-node").filter({hasText: "Original submission."}).click();
  await expect(page.getByLabel("Your answer", {exact: true})).toHaveValue("Acquisition mode is DDA.");
  await expect(page.getByRole("button", {name: "Send answer", exact: true})).toBeEnabled();
  expect(state.approvals).toBe(0);
});
