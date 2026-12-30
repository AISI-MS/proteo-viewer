import { expect, test, type Page, type Route } from "@playwright/test";

const initialGroups = [
  { category_id: "TOP_DOWN", name: "Top-Down", version: 1 },
  { category_id: "BOTTOM_UP", name: "Bottom-Up", version: 1 },
  { category_id: "DDA", name: "DDA", version: 1 },
];
const initialRecipe = { recipe_id: "original-format", name: "Unknown format", version: 1,
  parent_case_id: "published-case", analysis_category: "BOTTOM_UP", display_category: "DDA" };
const delivery = { case_id: "published-case", workspace_id: "default", status: "SUCCESS", source_mode: "LOCAL_PATH",
  source_ref: "agent-case:published-case", dataset_fingerprint: "a".repeat(32), analysis_category: "BOTTOM_UP",
  source_profile: "Unknown format", format_details: null, interaction_mode: "guided", autonomous_attempt_used: 0,
  guided_attempt_no: 1, context_revision: 1, version: 8, stop_requested_at: null,
  candidate_zp_sha256: "b".repeat(64), dataset_id: 2, dataset_slug: "example", verification: null,
  ever_published: true, created_at: "2026-10-27T00:00:00Z", updated_at: "2026-10-27T00:00:00Z" };
async function json(route: Route, body: unknown) { await route.fulfill({ contentType: "application/json", body: JSON.stringify(body) }); }

const selectableRecipes = [
  { ...initialRecipe, name: "maxquant", display_category: "BOTTOM_UP" },
  { ...initialRecipe, recipe_id: "second-format", name: "Second format", display_category: "BOTTOM_UP" },
];
async function mockSelectableRecipes(page: Page) {
  const writes: string[] = [];
  await page.route("**/api/v1/**", async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (request.method() !== "GET") writes.push(`${request.method()} ${path}`);
    if (path === "/api/v1/import-categories") return json(route, initialGroups);
    if (path === "/api/v1/import-recipes") return json(route, selectableRecipes);
    return json(route, []);
  });
  await page.goto("/datasets");
  await page.getByRole("button", { name: "Upload local dataset", exact: true }).click();
  return writes;
}

test("editing belongs to the selected saved format and disappears for native formats", async ({ page }, testInfo) => {
  const writes = await mockSelectableRecipes(page);
  const dialog = page.getByRole("dialog", { name: "Upload local dataset" });
  const editor = dialog.getByRole("region", { name: "Edit saved import format" });
  const maxquant = dialog.getByRole("radio", { name: "maxquant", exact: true });
  const editMaxquant = dialog.getByRole("button", { name: "Edit format maxquant", exact: true });
  await dialog.getByRole("radio", { name: "Bottom-Up", exact: true }).click();
  await expect(editMaxquant).toHaveCount(0);
  await maxquant.click();
  await expect(maxquant).toBeChecked();
  await editMaxquant.click();
  await dialog.getByLabel("Saved format name").fill("Unsaved maxquant draft");
  await editMaxquant.click();
  await expect(dialog.getByLabel("Saved format name")).toHaveValue("Unsaved maxquant draft");

  const nativeFormat = dialog.getByRole("radio", { name: "πdia-clip", exact: true });
  await nativeFormat.click();
  await expect(nativeFormat).toBeChecked();
  await expect(editor).toHaveCount(0);
  await expect(editMaxquant).toHaveCount(0);
  await expect(dialog.getByLabel("Saved import source folder")).toHaveCount(0);
  await expect(dialog.getByLabel("Slug (URL id)", { exact: true })).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("切换到πdia-clip后编辑已收起.png"), fullPage: true });

  await maxquant.click();
  await expect(editor).toHaveCount(0);
  await editMaxquant.click();
  await expect(dialog.getByLabel("Saved format name")).toHaveValue("maxquant");
  await dialog.getByRole("radio", { name: "Second format", exact: true }).click();
  await expect(editor).toHaveCount(0);
  await expect(editMaxquant).toHaveCount(0);
  await dialog.getByRole("button", { name: "Edit format Second format", exact: true }).click();
  await expect(dialog.getByLabel("Saved format name")).toHaveValue("Second format");
  await dialog.getByRole("button", { name: "Cancel editing", exact: true }).click();
  await expect(editor).toHaveCount(0);
  expect(writes).toEqual([]);
});

test("leaving the category, workflow or dialog discards the saved format editor", async ({ page }) => {
  const writes = await mockSelectableRecipes(page);
  const dialog = page.getByRole("dialog", { name: "Upload local dataset" });
  const editor = dialog.getByRole("region", { name: "Edit saved import format" });
  const switches = [
    { name: "category", leave: async () => {
      await dialog.getByRole("radio", { name: "DDA", exact: true }).click();
    }, return: async () => {} },
    { name: "workflow", leave: async () => {
      await dialog.getByRole("radio", { name: "Unknown format import", exact: true }).click();
    }, return: async () => {
      await dialog.getByRole("radio", { name: "Supported format import", exact: true }).click();
    } },
    { name: "dialog", leave: async () => {
      await dialog.getByRole("button", { name: "Close upload dialog", exact: true }).click();
    }, return: async () => {
      await page.getByRole("button", { name: "Upload local dataset", exact: true }).click();
    } },
  ];
  for (const change of switches) {
    await test.step(change.name, async () => {
      await dialog.getByRole("radio", { name: "Bottom-Up", exact: true }).click();
      await dialog.getByRole("radio", { name: "maxquant", exact: true }).click();
      await dialog.getByRole("button", { name: "Edit format maxquant", exact: true }).click();
      await dialog.getByLabel("Saved format name").fill("Discard this draft");
      await change.leave();
      await expect(editor).toHaveCount(0);
      await change.return();
      await expect(editor).toHaveCount(0);
      await dialog.getByRole("radio", { name: "Bottom-Up", exact: true }).click();
      await dialog.getByRole("radio", { name: "maxquant", exact: true }).click();
      await expect(editor).toHaveCount(0);
      await dialog.getByRole("button", { name: "Edit format maxquant", exact: true }).click();
      await expect(dialog.getByLabel("Saved format name")).toHaveValue("maxquant");
      await dialog.getByRole("button", { name: "Cancel editing", exact: true }).click();
    });
  }
  expect(writes).toEqual([]);
});

for (const destination of ["native format", "reopened editor"] as const) {
  test(`a pending save does not replace the current ${destination}`, async ({ page }) => {
    let recipe = { ...selectableRecipes[0] };
    let edits = 0;
    let heldRequests = 0;
    let releaseResponse = () => {};
    const responseGate = new Promise<void>(resolve => { releaseResponse = resolve; });
    await page.route("**/api/v1/**", async route => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (path === "/api/v1/import-categories") return json(route, initialGroups);
      if (path === "/api/v1/import-recipes") {
        if (edits && destination === "reopened editor") { heldRequests++; await responseGate; }
        return json(route, [recipe]);
      }
      if (path === "/api/v1/import-recipes/original-format") {
        expect(request.method()).toBe("PATCH");
        edits++;
        recipe = { ...recipe, name: request.postDataJSON().name };
        if (destination === "native format") { heldRequests++; await responseGate; }
        return json(route, recipe);
      }
      return json(route, []);
    });
    await page.goto("/datasets");
    await page.getByRole("button", { name: "Upload local dataset", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Upload local dataset" });
    await dialog.getByRole("radio", { name: "Bottom-Up", exact: true }).click();
    await dialog.getByRole("radio", { name: "maxquant", exact: true }).click();
    await dialog.getByRole("button", { name: "Edit format maxquant", exact: true }).click();
    await dialog.getByLabel("Saved format name").fill("Renamed maxquant");
    await dialog.getByRole("button", { name: "Save changes", exact: true }).click();
    await expect.poll(() => heldRequests).toBe(1);
    await dialog.getByRole("radio", { name: "πdia-clip", exact: true }).click();
    if (destination === "native format") {
      await dialog.getByLabel("Slug (URL id)", { exact: true }).fill("keep_this_selection");
    } else {
      await dialog.getByRole("radio", { name: "maxquant", exact: true }).click();
      await dialog.getByRole("button", { name: "Edit format maxquant", exact: true }).click();
      await dialog.getByLabel("Saved format name").fill("New editor draft");
    }
    releaseResponse();
    await expect(dialog.getByRole("radio", { name: "Renamed maxquant", exact: true })).toBeVisible();
    if (destination === "native format") {
      await expect(dialog.getByRole("radio", { name: "πdia-clip", exact: true })).toBeChecked();
      await expect(dialog.getByLabel("Slug (URL id)", { exact: true })).toHaveValue("keep_this_selection");
      await expect(dialog.getByRole("region", { name: "Edit saved import format" })).toHaveCount(0);
      await expect(dialog.getByRole("button", { name: "Edit format Renamed maxquant", exact: true })).toHaveCount(0);
    } else {
      await expect(dialog.getByRole("radio", { name: "Renamed maxquant", exact: true })).toBeChecked();
      await expect(dialog.getByLabel("Saved format name")).toHaveValue("New editor draft");
    }
    expect(edits).toBe(1);
  });
}

test("saved format edit keeps its identity and user categories survive a reload", async ({ page }) => {
  let groups = initialGroups.map(item => ({ ...item }));
  let recipe = { ...initialRecipe };
  let edits = 0;
  await page.route("**/api/v1/**", async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/v1/import-categories") {
      if (request.method() === "POST") {
        const group = { category_id: "user-category", name: request.postDataJSON().name, version: 1 };
        groups.push(group); return json(route, group);
      }
      return json(route, groups);
    }
    if (path === "/api/v1/import-categories/user-category") {
      expect(request.postDataJSON().expected_version).toBe(1);
      const renamed = { category_id: "user-category", name: request.postDataJSON().name, version: 2 };
      groups = groups.map(item => item.category_id === renamed.category_id ? renamed : item);
      return json(route, renamed);
    }
    if (path === "/api/v1/import-recipes") { expect(request.method()).toBe("GET"); return json(route, [recipe]); }
    if (path === "/api/v1/import-recipes/original-format") {
      expect(request.method()).toBe("PATCH");
      expect(request.postDataJSON()).toEqual({ name: "maxquant", category_id: "user-category", new_category_name: null,
        expected_version: 1, expected_name: "Unknown format", expected_category_id: "DDA" });
      edits++; recipe = { ...recipe, name: "maxquant", display_category: "user-category" };
      return json(route, recipe);
    }
    return json(route, []);
  });
  await page.goto("/datasets");
  await page.getByRole("button", { name: "Upload local dataset" }).click();
  let dialog = page.getByRole("dialog", { name: "Upload local dataset" });
  await dialog.getByRole("button", { name: "Manage categories", exact: true }).click();
  await dialog.getByLabel("Add category name").fill("User experiments");
  await dialog.getByRole("button", { name: "Add category", exact: true }).click();
  await expect(dialog.getByRole("radio", { name: "User experiments", exact: true })).toBeVisible();
  await dialog.getByRole("radio", { name: "DDA", exact: true }).click();
  await dialog.getByRole("radio", { name: "Unknown format", exact: true }).click();
  await dialog.getByRole("button", { name: "Edit format Unknown format", exact: true }).click();
  await dialog.getByLabel("Saved format name").fill("maxquant");
  await dialog.getByLabel("Saved format category").selectOption("user-category");
  await dialog.getByRole("button", { name: "Save changes", exact: true }).click();
  await expect(dialog.getByRole("radio", { name: "maxquant", exact: true })).toBeChecked();
  await expect(dialog.getByRole("region", { name: "Edit saved import format" })).toHaveCount(0);
  await expect(dialog.getByRole("radio", { name: "Unknown format", exact: true })).toHaveCount(0);
  await dialog.getByLabel("Category name User experiments").fill("My proteomics");
  await dialog.getByRole("button", { name: "Rename category User experiments", exact: true }).click();
  await expect(dialog.getByRole("radio", { name: "My proteomics", exact: true })).toBeVisible();
  await page.reload();
  await page.getByRole("button", { name: "Upload local dataset" }).click();
  dialog = page.getByRole("dialog", { name: "Upload local dataset" });
  await dialog.getByRole("radio", { name: "My proteomics", exact: true }).click();
  await expect(dialog.getByRole("radio", { name: "maxquant", exact: true })).toHaveCount(1);
  expect(edits).toBe(1);
});

test("Agent suggests a group and changing the saved name defaults to updating its existing id", async ({ page }) => {
  let recipe = { ...initialRecipe };
  const saves: Array<Record<string, unknown>> = [];
  await page.route("**/api/v1/**", async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === "/api/v1/import-categories") return json(route, initialGroups);
    if (path === "/api/v1/import-recipes") return json(route, [recipe]);
    if (path.endsWith("/import-recipe-options")) return json(route, { suggestion: { category_id: "DDA", name: "DDA", source: "agent_candidate_plan", reason: "Agent approved DDA" }, related_recipe_ids: [recipe.recipe_id] });
    if (path.endsWith("/import-recipe")) {
      const body = request.postDataJSON(); saves.push(body);
      recipe = { ...recipe, name: body.name, display_category: body.category_id };
      return json(route, recipe);
    }
    if (path.endsWith("/published-case")) return json(route, delivery);
    if (path.endsWith("/revisions")) return json(route, { active_revision_id: "legacy", revisions: [] });
    return json(route, []);
  });
  await page.goto("/agent-import-cases/published-case");
  await page.getByText("Delivery options", { exact: true }).click();
  await expect(page.getByText("Agent suggestion:")).toBeVisible();
  await expect(page.getByLabel("Default import format name")).toHaveValue("Unknown format");
  await expect(page.getByLabel("Default import to update")).toHaveValue("original-format");
  await page.getByLabel("Default import format name").fill("maxquant");
  await page.getByLabel("Default import category").selectOption("BOTTOM_UP");
  await page.getByRole("button", { name: "Update default import", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("maxquant v1");
  expect(saves[0]).toMatchObject({ recipe_id: "original-format", name: "maxquant", create_new: false, category_id: "BOTTOM_UP" });
  await page.getByRole("button", { name: "Use Agent suggestion", exact: true }).click();
  await expect(page.getByLabel("Default import category")).toHaveValue("DDA");
  await page.getByLabel("Default import format name").fill("another format");
  await page.getByRole("button", { name: "Save as new format", exact: true }).click();
  await expect.poll(() => saves.length).toBe(2);
  expect(saves[1]).toMatchObject({ recipe_id: null, create_new: true, name: "another format", category_id: "DDA" });
});
