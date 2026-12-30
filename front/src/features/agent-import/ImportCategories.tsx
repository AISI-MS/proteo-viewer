import { useEffect, useState } from "react";
import { api } from "@/api/client";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

export type ImportCategory = { category_id: string; name: string; version: number };
export type CategorySelection = { categoryId: string; newName: string };
export const NEW_CATEGORY = "__new__";
export const DEFAULT_IMPORT_CATEGORIES: ImportCategory[] = [
  { category_id: "TOP_DOWN", name: "Top-Down", version: 1 },
  { category_id: "BOTTOM_UP", name: "Bottom-Up", version: 1 },
  { category_id: "DDA", name: "DDA", version: 1 },
];

export function categoryPayload(selection: CategorySelection) {
  return { category_id: selection.categoryId === NEW_CATEGORY ? null : selection.categoryId,
    new_category_name: selection.categoryId === NEW_CATEGORY ? selection.newName.trim() : null };
}

export function CategoryPicker({ categories, value, onChange, disabled, label = "Default import category" }: {
  categories: ImportCategory[]; value: CategorySelection; onChange: (value: CategorySelection) => void;
  disabled?: boolean; label?: string;
}) {
  return <div className="space-y-2">
    <label className="block space-y-1 text-sm"><span>Category</span>
      <select aria-label={label} className="w-full rounded-md border bg-background p-2" value={value.categoryId}
        disabled={disabled} onChange={event => onChange({ ...value, categoryId: event.target.value })}>
        <option value="" disabled>Choose a category</option>
        {categories.map(category => <option key={category.category_id} value={category.category_id}>{category.name}</option>)}
        <option value={NEW_CATEGORY}>Create a new category…</option>
      </select>
    </label>
    {value.categoryId === NEW_CATEGORY && <Input aria-label="New category name" maxLength={80}
      placeholder="Enter a category name" value={value.newName} disabled={disabled}
      onChange={event => onChange({ ...value, newName: event.target.value })} />}
  </div>;
}

function CategoryRow({ category, onChanged }: { category: ImportCategory; onChanged: (category: ImportCategory) => Promise<void> }) {
  const [name, setName] = useState(category.name);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => setName(category.name), [category.name]);
  async function save() {
    setBusy(true); setError("");
    try {
      const { data } = await api.patch<ImportCategory>(`/import-categories/${category.category_id}`,
        { name: name.trim(), expected_version: category.version });
      await onChanged(data);
    } catch { setError("Unable to rename this category. Check for duplicate names and refresh before retrying."); }
    finally { setBusy(false); }
  }
  return <div className="space-y-1">
    <div className="flex gap-2"><Input aria-label={`Category name ${category.name}`} value={name} maxLength={80}
      disabled={busy} onChange={event => setName(event.target.value)} />
      <Button variant="outline" disabled={busy || !name.trim() || name.trim() === category.name}
        aria-label={`Rename category ${category.name}`} onClick={() => void save()}>Rename</Button></div>
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
  </div>;
}

export function ImportCategoryManager({ categories, onChanged }: {
  categories: ImportCategory[]; onChanged: (category: ImportCategory) => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function add() {
    setBusy(true); setError("");
    try {
      const { data } = await api.post<ImportCategory>("/import-categories", { name: name.trim() });
      await onChanged(data); setName("");
    } catch { setError("Unable to add this category. Refresh and try again."); }
    finally { setBusy(false); }
  }
  return <div className="space-y-2">
    <Button variant="outline" size="sm" aria-expanded={open} onClick={() => setOpen(!open)}>Manage categories</Button>
    {open && <section aria-label="Import categories" className="space-y-3 rounded-md border p-3">
      <p className="text-sm text-muted-foreground">Choose how saved import formats are grouped. Names are shared in this workspace.</p>
      {categories.map(category => <CategoryRow key={category.category_id} category={category} onChanged={onChanged} />)}
      <div className="flex gap-2"><Input aria-label="Add category name" placeholder="New category" maxLength={80}
        value={name} disabled={busy} onChange={event => setName(event.target.value)} />
        <Button disabled={busy || !name.trim()} onClick={() => void add()}>Add category</Button></div>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    </section>}
  </div>;
}
