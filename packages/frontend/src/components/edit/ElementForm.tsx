"use client";

/**
 * ElementForm — create/edit a specification element (task 9.6, design doc
 * §"Phase 9" defect D6 / row 9.6). Two modes:
 *
 *   - `mode="create"`: `defaultAspect`/`defaultElementType` preselect the
 *     aspect/type (both still changeable — e.g. `EditToolbar`'s "＋ New
 *     element" passes just `defaultAspect`; `ElementDetail`'s "＋ New
 *     sibling" passes both, from the element it was opened from). The `id`
 *     field is auto-suggested (`nextIdFor`, `src/edit/model.ts`) the moment
 *     the aspect/type are known, and re-suggested whenever either changes
 *     — until the user edits `id` directly, after which it's left alone.
 *   - `mode="edit"`: `initialValues` (a `read_element` result) seeds every
 *     field. `aspect` is locked (shown as static text, not a `<select>`)
 *     per the task's contract; `element_type` stays editable (the contract
 *     only calls out `aspect` as locked).
 *
 * Both modes call `write_element` and report through `onSaved(id, action)`
 * on success, or render the server's own error message inline
 * (`edit-form-error-banner`) on failure — never swallowed.
 *
 * ── The attributes gap (read this before touching attribute rendering) ──
 * `get_methodology`'s live response does not serialize `ElementTypeDef.
 * attributes` (confirmed against a running server — see `src/edit/
 * types.ts`'s header) even though real `methodology.yaml` files declare
 * real ones (module: `responsibility`/`technology`, ...) and the server
 * still validates/coerces them by name on `write_element`. Three sources
 * feed this form's attribute fields, merged by key (declared wins):
 *   1. `formFieldsFor(methodology, aspect, elementType)`'s declared fields
 *      — today, always empty against the live server; wired up for the
 *      day `get_methodology` is extended (out of scope here — Python).
 *   2. (edit mode only) every key already present on the element's own
 *      `attributes` object, type inferred from its JSON shape
 *      (`inferAttributeType`) — so existing attributes stay editable (and,
 *      critically, get *resent* on every save: `write_element_tool` does
 *      NOT inherit `attributes` on update the way it does `tags`/`content`/
 *      `derived_from` — an update call that omits `attributes` entirely
 *      wipes them. This form always seeds + resends every existing key for
 *      exactly that reason.).
 *   3. Attributes the user adds by name via "+ Add attribute" (any mode) —
 *      the server is the final authority on whether the name/type is
 *      valid for this element type; its rejection surfaces inline same as
 *      any other server error.
 */
import { useEffect, useMemo, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { LoadingState, ErrorBanner } from "@/components/ui";
import { SearchPicker } from "@/components/edit/SearchPicker";
import {
  attributeValueToFormValue,
  formFieldsFor,
  inferAttributeType,
  nextIdFor,
  toWritePayload,
  validateForm,
} from "@/edit/model";
import {
  ELEMENT_STATUSES,
  type AttributeType,
  type EditableElementData,
  type ElementIdish,
  type ElementStatusValue,
  type FormErrors,
  type FormField,
  type FormValues,
  type MethodologyResult,
  type WriteToolResult,
} from "@/edit/types";

export interface ElementFormProps {
  mode: "create" | "edit";
  /** create mode only. */
  defaultAspect?: string;
  /** create mode only. */
  defaultElementType?: string;
  /** edit mode only — required then (a `read_element` result). */
  initialValues?: EditableElementData;
  onSaved: (elementId: string, action: "created" | "updated") => void;
  onCancel: () => void;
  className?: string;
}

const ATTRIBUTE_TYPES: AttributeType[] = ["string", "number", "boolean", "list", "object"];

export function ElementForm({
  mode,
  defaultAspect,
  defaultElementType,
  initialValues,
  onSaved,
  onCancel,
  className,
}: ElementFormProps) {
  const mcp = useMcp();
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [methodology, setMethodology] = useState<MethodologyResult | null>(null);
  const [elements, setElements] = useState<ElementIdish[]>([]);
  const [titleCache, setTitleCache] = useState<Record<string, string>>({});
  const [extraAttrFields, setExtraAttrFields] = useState<FormField[]>([]);
  const [idTouched, setIdTouched] = useState(false);
  const [newAttrName, setNewAttrName] = useState("");
  const [newAttrType, setNewAttrType] = useState<AttributeType>("string");
  const [addAttrError, setAddAttrError] = useState<string | null>(null);
  const [errors, setErrors] = useState<FormErrors>({});
  const [serverError, setServerError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const [values, setValues] = useState<FormValues>(() =>
    mode === "edit" && initialValues
      ? {
          aspect: initialValues.aspect,
          element_type: initialValues.element_type,
          id: initialValues.id,
          title: initialValues.title,
          status: initialValues.status,
          tags: initialValues.tags ?? [],
          parent: initialValues.parent ?? "",
          derived_from: initialValues.derived_from ?? [],
          content: initialValues.content ?? "",
          attributes: {},
        }
      : {
          aspect: defaultAspect ?? "",
          element_type: defaultElementType ?? "",
          id: "",
          title: "",
          status: "draft",
          tags: [],
          parent: "",
          derived_from: [],
          content: "",
          attributes: {},
        },
  );

  // ── Load methodology + element list once; seed attributes/id ──────────
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const [method, list] = await Promise.all([
          mcp.callToolJson<MethodologyResult>("get_methodology", {}),
          mcp.callToolJson<{ elements: (ElementIdish & { title?: string })[] }>(
            "list_all_elements",
            {},
          ),
        ]);
        if (cancelled) return;
        setMethodology(method);
        const els = list.elements || [];
        setElements(els);
        const cache: Record<string, string> = {};
        for (const e of els) {
          if (e.title) cache[e.id] = e.title;
        }
        setTitleCache(cache);

        if (mode === "edit" && initialValues) {
          const declared = formFieldsFor(method, initialValues.aspect, initialValues.element_type).filter(
            (f) => f.kind === "attribute",
          );
          const declaredKeys = new Set(declared.map((f) => f.key));
          const existingAttrs = initialValues.attributes ?? {};
          const extra: FormField[] = [];
          const attrValues: Record<string, string | boolean> = {};
          for (const f of declared) {
            attrValues[f.key] = attributeValueToFormValue(existingAttrs[f.key], f.attributeType ?? "string");
          }
          for (const [key, raw] of Object.entries(existingAttrs)) {
            if (declaredKeys.has(key)) continue;
            const type = inferAttributeType(raw);
            extra.push({ key, label: key, kind: "attribute", required: false, attributeType: type });
            attrValues[key] = attributeValueToFormValue(raw, type);
          }
          setExtraAttrFields(extra);
          setValues((v) => ({ ...v, attributes: attrValues }));
        } else if (mode === "create") {
          const aspect =
            defaultAspect && method.aspects.some((a) => a.name === defaultAspect)
              ? defaultAspect
              : method.aspects[0]?.name ?? "";
          const aspectDef = method.aspects.find((a) => a.name === aspect);
          const elementType =
            defaultElementType && aspectDef?.element_types.some((t) => t.name === defaultElementType)
              ? defaultElementType
              : aspectDef?.element_types[0]?.name ?? "";
          const suggestedId = aspect && elementType ? nextIdFor(els, aspect, elementType) : "";
          setValues((v) => ({ ...v, aspect, element_type: elementType, id: suggestedId }));
        }
      } catch (e) {
        if (!cancelled) setLoadError(e instanceof Error ? e.message : "Failed to load methodology");
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
    // Runs once on mount only — mode/initialValues/defaults are fixed for
    // the lifetime of one open form.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // ── create mode: keep the id suggestion in sync until the user edits it ──
  useEffect(() => {
    if (mode !== "create" || loading || idTouched) return;
    if (!values.aspect || !values.element_type) return;
    const suggested = nextIdFor(elements, values.aspect, values.element_type);
    setValues((v) => (v.id === suggested ? v : { ...v, id: suggested }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mode, loading, idTouched, values.aspect, values.element_type, elements]);

  const aspectDef = useMemo(
    () => methodology?.aspects.find((a) => a.name === values.aspect),
    [methodology, values.aspect],
  );

  const coreFields = useMemo(
    () => formFieldsFor(methodology, values.aspect, values.element_type).filter((f) => f.kind !== "attribute"),
    [methodology, values.aspect, values.element_type],
  );
  const declaredAttrFields = useMemo(
    () => formFieldsFor(methodology, values.aspect, values.element_type).filter((f) => f.kind === "attribute"),
    [methodology, values.aspect, values.element_type],
  );
  const allAttrFields = useMemo(() => {
    const declaredKeys = new Set(declaredAttrFields.map((f) => f.key));
    return [...declaredAttrFields, ...extraAttrFields.filter((f) => !declaredKeys.has(f.key))];
  }, [declaredAttrFields, extraAttrFields]);
  const fields = useMemo(() => [...coreFields, ...allAttrFields], [coreFields, allAttrFields]);

  function setAttrValue(key: string, value: string | boolean) {
    setValues((v) => ({ ...v, attributes: { ...v.attributes, [key]: value } }));
  }

  function handleAspectChange(newAspect: string) {
    const def = methodology?.aspects.find((a) => a.name === newAspect);
    const newType = def?.element_types[0]?.name ?? "";
    setValues((v) => ({ ...v, aspect: newAspect, element_type: newType }));
  }

  function handleAddAttribute() {
    const name = newAttrName.trim();
    if (!name) {
      setAddAttrError("Attribute name is required");
      return;
    }
    if (fields.some((f) => f.kind === "attribute" && f.key === name)) {
      setAddAttrError(`Attribute "${name}" already exists`);
      return;
    }
    setExtraAttrFields((prev) => [
      ...prev,
      { key: name, label: name, kind: "attribute", required: false, attributeType: newAttrType },
    ]);
    setAttrValue(name, newAttrType === "boolean" ? false : "");
    setNewAttrName("");
    setNewAttrType("string");
    setAddAttrError(null);
  }

  function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (saving) return;
    const errs = validateForm(values, fields);
    if (Object.keys(errs).length > 0) {
      setErrors(errs);
      return;
    }
    setErrors({});
    setServerError(null);
    setSaving(true);
    const payload = toWritePayload(values, fields);
    mcp
      .callToolJson<WriteToolResult>("write_element", payload as unknown as Record<string, unknown>)
      .then((r) => {
        if (r.status === "error") {
          setServerError(r.message || "write_element failed");
          return;
        }
        onSaved(r.element_id || payload.id, mode === "create" ? "created" : "updated");
      })
      .catch((e: unknown) => {
        setServerError(e instanceof Error ? e.message : "write_element failed");
      })
      .finally(() => setSaving(false));
  }

  if (loading) return <LoadingState message="Loading methodology..." />;
  if (loadError) return <ErrorBanner message={loadError} />;

  return (
    <form className={`edit-form ${className || ""}`} onSubmit={handleSubmit} data-testid="edit-form">
      <div className="edit-form-row">
        <span className="edit-form-label">Aspect</span>
        {mode === "edit" ? (
          <span className="edit-form-static">{values.aspect}</span>
        ) : (
          <select
            className="edit-form-select"
            value={values.aspect}
            onChange={(e) => handleAspectChange(e.target.value)}
          >
            {methodology?.aspects.map((a) => (
              <option key={a.name} value={a.name}>
                {a.title || a.name}
              </option>
            ))}
          </select>
        )}
        {errors.aspect && <span className="edit-form-error">{errors.aspect}</span>}
      </div>

      <div className="edit-form-row">
        <span className="edit-form-label">Element type</span>
        <select
          className="edit-form-select"
          value={values.element_type}
          onChange={(e) => setValues((v) => ({ ...v, element_type: e.target.value }))}
        >
          {(aspectDef?.element_types ?? []).map((t) => (
            <option key={t.name} value={t.name}>
              {t.title || t.name}
            </option>
          ))}
        </select>
        {errors.element_type && <span className="edit-form-error">{errors.element_type}</span>}
      </div>

      <div className="edit-form-row">
        <span className="edit-form-label">ID</span>
        <input
          type="text"
          className="edit-form-input edit-form-input--mono"
          value={values.id}
          disabled={mode === "edit"}
          data-testid="edit-form-id"
          onChange={(e) => {
            setIdTouched(true);
            setValues((v) => ({ ...v, id: e.target.value }));
          }}
        />
        {mode === "create" && !errors.id && (
          <span className="edit-form-hint">Auto-suggested — editable before saving</span>
        )}
        {errors.id && <span className="edit-form-error">{errors.id}</span>}
      </div>

      <div className="edit-form-row">
        <span className="edit-form-label">Title</span>
        <input
          type="text"
          className="edit-form-input"
          value={values.title}
          data-testid="edit-form-title"
          onChange={(e) => setValues((v) => ({ ...v, title: e.target.value }))}
        />
        {errors.title && <span className="edit-form-error">{errors.title}</span>}
      </div>

      <div className="edit-form-row">
        <span className="edit-form-label">Status</span>
        <select
          className="edit-form-select"
          value={values.status}
          onChange={(e) => setValues((v) => ({ ...v, status: e.target.value as ElementStatusValue }))}
        >
          {ELEMENT_STATUSES.map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </select>
        {errors.status && <span className="edit-form-error">{errors.status}</span>}
      </div>

      <div className="edit-form-row">
        <span className="edit-form-label">Tags</span>
        <TagsInput value={values.tags} onChange={(tags) => setValues((v) => ({ ...v, tags }))} />
      </div>

      <div className="edit-form-row">
        <span className="edit-form-label">Parent</span>
        <SearchPicker
          multi={false}
          value={values.parent ? [values.parent] : []}
          excludeIds={values.id ? [values.id] : []}
          placeholder="Search parent element…"
          titleFor={(id) => titleCache[id]}
          onPick={(r) => setTitleCache((c) => ({ ...c, [r.id]: r.title }))}
          onChange={(ids) => setValues((v) => ({ ...v, parent: ids[0] ?? "" }))}
        />
      </div>

      <div className="edit-form-row">
        <span className="edit-form-label">Derived from</span>
        <SearchPicker
          multi
          value={values.derived_from}
          excludeIds={values.id ? [values.id] : []}
          placeholder="Search source requirements…"
          titleFor={(id) => titleCache[id]}
          onPick={(r) => setTitleCache((c) => ({ ...c, [r.id]: r.title }))}
          onChange={(ids) => setValues((v) => ({ ...v, derived_from: ids }))}
        />
      </div>

      <div className="edit-form-row edit-form-row--wide">
        <span className="edit-form-label">Description</span>
        <textarea
          className="edit-form-textarea"
          rows={6}
          value={values.content}
          onChange={(e) => setValues((v) => ({ ...v, content: e.target.value }))}
        />
      </div>

      {allAttrFields.length > 0 && (
        <div className="edit-form-attrs">
          <div className="edit-form-attrs-title">Attributes</div>
          {allAttrFields.map((f) => (
            <AttributeInput
              key={f.key}
              field={f}
              value={values.attributes[f.key]}
              error={errors[`attributes.${f.key}`]}
              onChange={(val) => setAttrValue(f.key, val)}
            />
          ))}
        </div>
      )}

      <div className="edit-form-add-attr">
        <input
          type="text"
          className="edit-form-input"
          placeholder="New attribute name"
          value={newAttrName}
          onChange={(e) => setNewAttrName(e.target.value)}
          data-tip="Name of a new custom attribute to add to this element."
        />
        <select
          className="edit-form-select"
          value={newAttrType}
          onChange={(e) => setNewAttrType(e.target.value as AttributeType)}
          data-tip="Data type for the new attribute's value."
        >
          {ATTRIBUTE_TYPES.map((t) => (
            <option key={t} value={t}>
              {t}
            </option>
          ))}
        </select>
        <button
          type="button"
          className="edit-toolbar-btn"
          onClick={handleAddAttribute}
          data-tip="Appends this name/type pair as a new field on the element."
        >
          + Add attribute
        </button>
        {addAttrError && <span className="edit-form-error">{addAttrError}</span>}
      </div>

      {serverError && <div className="edit-form-error-banner">⚠️ {serverError}</div>}

      <div className="edit-form-actions">
        <button
          type="button"
          className="edit-toolbar-btn"
          onClick={onCancel}
          disabled={saving}
          data-testid="edit-form-cancel"
          data-tip="Discard changes and close this form."
        >
          Cancel
        </button>
        <button
          type="submit"
          className="edit-toolbar-btn edit-toolbar-btn--primary"
          disabled={saving}
          data-testid="edit-form-submit"
          data-tip={mode === "create" ? "Create this element." : "Save changes to this element."}
        >
          {saving ? "Saving…" : mode === "create" ? "Create" : "Save"}
        </button>
      </div>
    </form>
  );
}

// ── Small local sub-inputs (not exported — used only by this form) ───────

function TagsInput({ value, onChange }: { value: string[]; onChange: (tags: string[]) => void }) {
  const [draft, setDraft] = useState("");

  function commit() {
    const t = draft.trim();
    if (t && !value.includes(t)) onChange([...value, t]);
    setDraft("");
  }

  return (
    <div className="edit-chips-input">
      {value.length > 0 && (
        <div className="edit-search-picker-chips">
          {value.map((tag) => (
            <span key={tag} className="edit-chip">
              <span className="edit-chip-id">{tag}</span>
              <button
                type="button"
                className="edit-chip-remove"
                onClick={() => onChange(value.filter((t) => t !== tag))}
                aria-label={`Remove tag ${tag}`}
                data-tip="Drop this tag from the list."
              >
                ×
              </button>
            </span>
          ))}
        </div>
      )}
      <input
        type="text"
        className="edit-form-input"
        placeholder="Add a tag, press Enter"
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === ",") {
            e.preventDefault();
            commit();
          } else if (e.key === "Backspace" && draft === "" && value.length > 0) {
            onChange(value.slice(0, -1));
          }
        }}
        onBlur={commit}
        data-tip="Type a tag, then press Enter or comma to add it."
      />
    </div>
  );
}

function AttributeInput({
  field,
  value,
  error,
  onChange,
}: {
  field: FormField;
  value: string | boolean | undefined;
  error?: string;
  onChange: (value: string | boolean) => void;
}) {
  const type = field.attributeType ?? "string";
  return (
    <div className="edit-form-row">
      <span className="edit-form-label">{field.label}</span>
      {type === "boolean" ? (
        <input
          type="checkbox"
          checked={value === true}
          onChange={(e) => onChange(e.target.checked)}
        />
      ) : type === "list" || type === "object" ? (
        <textarea
          className="edit-form-textarea edit-form-textarea--mono"
          rows={3}
          value={typeof value === "string" ? value : ""}
          placeholder={type === "list" ? '["a", "b"]' : '{"key": "value"}'}
          onChange={(e) => onChange(e.target.value)}
        />
      ) : (
        <input
          type="text"
          className="edit-form-input"
          value={typeof value === "string" ? value : ""}
          onChange={(e) => onChange(e.target.value)}
        />
      )}
      {error && <span className="edit-form-error">{error}</span>}
    </div>
  );
}
