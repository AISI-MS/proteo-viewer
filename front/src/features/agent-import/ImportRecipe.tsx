import { useEffect, useState } from "react";
import { api } from "@/api/client";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { CategoryPicker, categoryPayload, DEFAULT_IMPORT_CATEGORIES, NEW_CATEGORY,
  type CategorySelection, type ImportCategory } from "./ImportCategories";

export type ImportRecipe = {
  recipe_id: string; name: string; version: number; parent_case_id: string;
  analysis_category: string; display_category: string;
};
type RecipeOptions = {
  suggestion: { category_id: string | null; name: string; reason: string; source: string };
  related_recipe_ids: string[];
};

export function SaveImportRecipe({ caseId, defaultName, maintenanceTaskId }: {
  caseId: string; defaultName: string; maintenanceTaskId?: string;
}) {
  const [name, setName] = useState(defaultName);
  const [recipes, setRecipes] = useState<ImportRecipe[]>([]);
  const [categories, setCategories] = useState<ImportCategory[]>(DEFAULT_IMPORT_CATEGORIES);
  const [options, setOptions] = useState<RecipeOptions | null>(null);
  const [category, setCategory] = useState<CategorySelection>({ categoryId: "", newName: "" });
  const [selected, setSelected] = useState("");
  const [relatedCount, setRelatedCount] = useState(0);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let cancelled = false;
    setLoading(true); setError("");
    void Promise.all([
      api.get<ImportRecipe[]>("/import-recipes"), api.get<ImportCategory[]>("/import-categories"),
      api.get<RecipeOptions>(`/agent-import-cases/${caseId}/import-recipe-options`, { params: { maintenance_task_id: maintenanceTaskId } }),
    ]).then(([formats, groups, choices]) => {
      if (cancelled) return;
      setRecipes(formats.data);
      setCategories(groups.data.length ? groups.data : DEFAULT_IMPORT_CATEGORIES);
      const related = formats.data.filter(item => (choices.data.related_recipe_ids ?? []).includes(item.recipe_id));
      const current = related.length === 1 ? related[0] : null;
      setRelatedCount(related.length); setSelected(current?.recipe_id ?? "");
      setName(current?.name ?? defaultName);
      const suggestion = choices.data.suggestion;
      setOptions(suggestion ? choices.data : null);
      setCategory({ categoryId: current?.display_category ?? suggestion?.category_id ?? (suggestion ? NEW_CATEGORY : ""), newName: suggestion?.name ?? "" });
    }).catch(() => { if (!cancelled) setError("Unable to load saved format settings. Refresh before saving."); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [caseId, defaultName, maintenanceTaskId]);
  function selectRecipe(id: string) {
    setSelected(id);
    const item = recipes.find(format => format.recipe_id === id);
    if (item) { setName(item.name); setCategory({ categoryId: item.display_category, newName: "" }); }
  }
  async function save(createNew = false) {
    setBusy(true); setError(""); setMessage("");
    try {
      const prior = createNew ? undefined : recipes.find(item => item.recipe_id === selected);
      const { data } = await api.post<ImportRecipe>(`/agent-import-cases/${caseId}/import-recipe`, {
        name: name.trim(), recipe_id: prior?.recipe_id ?? null, expected_version: prior?.version ?? null,
        maintenance_task_id: maintenanceTaskId ?? null, create_new: createNew, ...categoryPayload(category),
      });
      setRecipes(items => [...items.filter(item => item.recipe_id !== data.recipe_id), data]);
      setSelected(data.recipe_id); setName(data.name);
      setCategory({ categoryId: data.display_category, newName: "" });
      const refreshed = await api.get<ImportCategory[]>("/import-categories").catch(() => null);
      const groups = Array.isArray(refreshed?.data) ? refreshed.data : categories;
      setCategories(groups.length ? groups : DEFAULT_IMPORT_CATEGORIES);
      const label = (groups.find(group => group.category_id === data.display_category)?.name ?? category.newName.trim()) || "the selected category";
      setMessage(`${data.name} v${data.version} is available in ${label} default imports.`);
    } catch { setError("The format could not be saved. Refresh its current name and category before retrying."); }
    finally { setBusy(false); }
  }
  const disabled = loading || busy || !name.trim() || !category.categoryId || (category.categoryId === NEW_CATEGORY && !category.newName.trim());
  return <section className="space-y-3 rounded-md border p-3">
    <h3 className="font-semibold">Save to default imports</h3>
    <Input aria-label="Default import format name" value={name} maxLength={160} disabled={loading || busy} onChange={event => setName(event.target.value)} />
    {recipes.length > 0 && <select aria-label="Default import to update" className="w-full rounded border bg-background p-2"
      value={selected} disabled={loading || busy} onChange={event => selectRecipe(event.target.value)}>
      <option value="">{relatedCount > 1 ? "Select the existing format to update" : "No existing format selected"}</option>
      {recipes.map(item => <option key={item.recipe_id} value={item.recipe_id}>{item.name} v{item.version}</option>)}
    </select>}
    {options?.suggestion && <div className="rounded-md bg-muted/40 p-2 text-sm">
      <p>Agent suggestion: <strong>{options.suggestion.name}</strong></p>
      <p className="mt-1 text-xs text-muted-foreground">Based on the approved source analysis. You can choose or create another category.</p>
      <Button variant="outline" size="sm" className="mt-2" disabled={busy} onClick={() => setCategory({
        categoryId: options.suggestion.category_id ?? NEW_CATEGORY, newName: options.suggestion.name,
      })}>Use Agent suggestion</Button>
    </div>}
    <CategoryPicker categories={categories} value={category} onChange={setCategory} disabled={loading || busy} />
    <div className="flex flex-wrap gap-2">
      <Button disabled={disabled || (relatedCount > 1 && !selected)} onClick={() => void save()}>{selected ? "Update default import" : "Save default import"}</Button>
      {recipes.length > 0 && <Button variant="outline" disabled={disabled} onClick={() => void save(true)}>Save as new format</Button>}
    </div>
    {message && <p role="status">{message}</p>}
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
  </section>;
}

export function EditImportRecipe({ recipe, categories, onUpdated, onCancel }: {
  recipe: ImportRecipe; categories: ImportCategory[]; onUpdated: (recipe: ImportRecipe) => Promise<void>; onCancel: () => void;
}) {
  const [name, setName] = useState(recipe.name);
  const [category, setCategory] = useState<CategorySelection>({ categoryId: recipe.display_category, newName: "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function save() {
    setBusy(true); setError("");
    try {
      const { data } = await api.patch<ImportRecipe>(`/import-recipes/${recipe.recipe_id}`, {
        name: name.trim(), ...categoryPayload(category), expected_version: recipe.version,
        expected_name: recipe.name, expected_category_id: recipe.display_category,
      });
      await onUpdated(data);
    } catch { setError("The format changed or could not be saved. Close this editor and refresh before retrying."); }
    finally { setBusy(false); }
  }
  return <section aria-label="Edit saved import format" className="space-y-3 rounded-md border p-3">
    <h4 className="font-medium">Edit saved format</h4>
    <Input aria-label="Saved format name" value={name} maxLength={160} disabled={busy} onChange={event => setName(event.target.value)} />
    <CategoryPicker label="Saved format category" categories={categories} value={category} onChange={setCategory} disabled={busy} />
    <div className="flex gap-2"><Button disabled={busy || !name.trim() || !category.categoryId || (category.categoryId === NEW_CATEGORY && !category.newName.trim())} onClick={() => void save()}>Save changes</Button>
      <Button variant="outline" disabled={busy} onClick={onCancel}>Cancel editing</Button></div>
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
  </section>;
}
