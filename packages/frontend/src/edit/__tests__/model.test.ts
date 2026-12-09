import { describe, expect, it } from "vitest";
import {
  attributeValueToFormValue,
  coerceAttributeValue,
  formFieldsFor,
  inferAttributeType,
  nextIdFor,
  relationshipTypesFor,
  toWritePayload,
  validateForm,
} from "@/edit/model";
import type { FormField, FormValues, MethodologyResult } from "@/edit/types";

// A small mock methodology, shaped like the real `get_methodology` result
// (confirmed against a running server) but trimmed to what these tests
// need, plus one aspect/type carrying declared attributes (module) to
// exercise the path `get_methodology_tool` doesn't currently populate.
const METHODOLOGY: MethodologyResult = {
  name: "waterfall",
  version: "1.2",
  aspects: [
    {
      name: "modules",
      title: "Software System Modules",
      element_types: [
        {
          name: "module",
          title: "Software Module",
          attributes: [
            { name: "responsibility", type: "string", title: "Module responsibility area" },
            { name: "technology", type: "string", title: "Technology" },
          ],
        },
        { name: "component", title: "Module Component" },
      ],
      relationship_types: [
        {
          name: "consists_of",
          title: "Module consists of components",
          source_aspects: ["modules"],
          target_aspects: ["modules"],
          cardinality: "1-to-many",
        },
        {
          name: "depends_on",
          title: "Dependency between modules",
          source_aspects: ["modules"],
          target_aspects: ["modules"],
          cardinality: "many-to-many",
        },
      ],
    },
    {
      name: "user_interface",
      title: "User Interface",
      element_types: [
        { name: "screen", title: "Screen" },
        { name: "widget", title: "Widget" },
      ],
      relationship_types: [
        {
          name: "consists_of",
          title: "Interface composition",
          source_aspects: ["user_interface"],
          target_aspects: ["user_interface"],
          cardinality: "1-to-many",
        },
      ],
    },
  ],
};

function baseValues(overrides: Partial<FormValues> = {}): FormValues {
  return {
    aspect: "modules",
    element_type: "module",
    id: "MOD-001",
    title: "Checkout module",
    status: "draft",
    tags: [],
    parent: "",
    derived_from: [],
    content: "",
    attributes: {},
    ...overrides,
  };
}

describe("formFieldsFor", () => {
  it("always returns the core fields, in order", () => {
    const fields = formFieldsFor(METHODOLOGY, "modules", "component");
    expect(fields.map((f) => f.key)).toEqual([
      "aspect",
      "element_type",
      "id",
      "title",
      "status",
      "tags",
      "parent",
      "derived_from",
      "content",
    ]);
    expect(fields.every((f) => f.kind !== "attribute")).toBe(true);
  });

  it("appends one field per declared attribute for the matching aspect/type", () => {
    const fields = formFieldsFor(METHODOLOGY, "modules", "module");
    const attrFields = fields.filter((f) => f.kind === "attribute");
    expect(attrFields).toEqual([
      { key: "responsibility", label: "Module responsibility area", kind: "attribute", required: false, attributeType: "string" },
      { key: "technology", label: "Technology", kind: "attribute", required: false, attributeType: "string" },
    ]);
  });

  it("degrades to zero attribute fields when the methodology doesn't declare any — today's real get_methodology gap", () => {
    const fields = formFieldsFor(METHODOLOGY, "user_interface", "screen");
    expect(fields.filter((f) => f.kind === "attribute")).toEqual([]);
  });

  it("degrades to core fields only for an unknown aspect/type, or a null methodology", () => {
    expect(formFieldsFor(METHODOLOGY, "bogus", "bogus").filter((f) => f.kind === "attribute")).toEqual([]);
    expect(formFieldsFor(null, "modules", "module").filter((f) => f.kind === "attribute")).toEqual([]);
  });
});

describe("validateForm", () => {
  const fields = formFieldsFor(METHODOLOGY, "modules", "module");

  it("passes for a well-formed create", () => {
    expect(validateForm(baseValues(), fields)).toEqual({});
  });

  it("flags every missing required core field", () => {
    const errors = validateForm(
      baseValues({ aspect: "", element_type: "", id: "", title: "" }),
      fields,
    );
    expect(errors.aspect).toBeTruthy();
    expect(errors.element_type).toBeTruthy();
    expect(errors.id).toBeTruthy();
    expect(errors.title).toBeTruthy();
  });

  it("rejects an id that doesn't look like PREFIX-suffix", () => {
    expect(validateForm(baseValues({ id: "mod001" }), fields).id).toBeTruthy();
    expect(validateForm(baseValues({ id: "MOD 001" }), fields).id).toBeTruthy();
    expect(validateForm(baseValues({ id: "-001" }), fields).id).toBeTruthy();
  });

  it("accepts real-world id shapes, including multi-hyphen prefixes", () => {
    expect(validateForm(baseValues({ id: "MOD-001" }), fields).id).toBeUndefined();
    expect(validateForm(baseValues({ id: "SRC-BUG-014" }), fields).id).toBeUndefined();
  });

  it("rejects an invalid status", () => {
    const errors = validateForm(baseValues({ status: "bogus" as never }), fields);
    expect(errors.status).toBeTruthy();
  });

  it("ignores an empty attribute value (optional, simply omitted)", () => {
    expect(validateForm(baseValues({ attributes: { responsibility: "" } }), fields)).toEqual({});
  });

  it("flags an attribute value that fails to coerce to its declared type", () => {
    const numberField: FormField = { key: "priority", label: "Priority", kind: "attribute", required: false, attributeType: "number" };
    const errors = validateForm(
      baseValues({ attributes: { priority: "not-a-number" } }),
      [...fields, numberField],
    );
    expect(errors["attributes.priority"]).toBeTruthy();
  });

  it("accepts a well-formed attribute value", () => {
    expect(validateForm(baseValues({ attributes: { responsibility: "Payments" } }), fields)).toEqual({});
  });
});

describe("coerceAttributeValue", () => {
  it("string: passes through as a string", () => {
    expect(coerceAttributeValue("hello", "string")).toEqual({ value: "hello" });
  });

  it("number: parses numeric strings, rejects non-numeric ones", () => {
    expect(coerceAttributeValue("42", "number")).toEqual({ value: 42 });
    expect(coerceAttributeValue("nope", "number").error).toBeTruthy();
    expect(coerceAttributeValue("", "number").error).toBeTruthy();
  });

  it("boolean: accepts real booleans and the strings 'true'/'false' only", () => {
    expect(coerceAttributeValue(true, "boolean")).toEqual({ value: true });
    expect(coerceAttributeValue("false", "boolean")).toEqual({ value: false });
    expect(coerceAttributeValue("yes", "boolean").error).toBeTruthy();
  });

  it("list: parses a JSON array, rejects non-array JSON and invalid JSON", () => {
    expect(coerceAttributeValue('["a", "b"]', "list")).toEqual({ value: ["a", "b"] });
    expect(coerceAttributeValue("{}", "list").error).toBeTruthy();
    expect(coerceAttributeValue("not json", "list").error).toBeTruthy();
  });

  it("object: parses a JSON object, rejects arrays/non-objects", () => {
    expect(coerceAttributeValue('{"a": 1}', "object")).toEqual({ value: { a: 1 } });
    expect(coerceAttributeValue("[1,2]", "object").error).toBeTruthy();
    expect(coerceAttributeValue("not json", "object").error).toBeTruthy();
  });
});

describe("nextIdFor", () => {
  // @implements REQ-193 — bugs share the source type with plain requirements.
  it("suggests a plain Source Requirement id even when bugs dominate the source list", () => {
    const elements = [
      { id: "SRC-684", aspect: "sources", element_type: "source" },
      { id: "SRC-BUG-703", aspect: "sources", element_type: "source" },
      { id: "SRC-BUG-707", aspect: "sources", element_type: "source" },
      { id: "SRC-BUG-709", aspect: "sources", element_type: "source" },
    ];
    expect(nextIdFor(elements, "sources", "source")).toBe("SRC-685");
  });

  it("suggests the base prefix when only bug sources exist, as in the e2e fixture", () => {
    expect(nextIdFor([
      { id: "SRC-BUG-1", aspect: "sources", element_type: "source" },
    ], "sources", "source")).toBe("SRC-001");
  });

  it("continues the existing prefix for that aspect/type, zero-padded to 3 digits", () => {
    const elements = [
      { id: "MOD-001", aspect: "modules", element_type: "module" },
      { id: "MOD-002", aspect: "modules", element_type: "module" },
      { id: "SCR-001", aspect: "user_interface", element_type: "screen" },
    ];
    expect(nextIdFor(elements, "modules", "module")).toBe("MOD-003");
  });

  it("picks the most common prefix in use, ignoring unrelated aspect/type elements", () => {
    const elements = [
      { id: "MOD-001", aspect: "modules", element_type: "module" },
      { id: "MOD-002", aspect: "modules", element_type: "module" },
      { id: "MOD-030", aspect: "modules", element_type: "module" },
      { id: "COMP-001", aspect: "modules", element_type: "component" },
    ];
    expect(nextIdFor(elements, "modules", "module")).toBe("MOD-031");
  });

  it("falls back to the element_type-initials heuristic when nothing exists yet", () => {
    expect(nextIdFor([], "user_scenarios", "high_level_scenario")).toBe("HLS-001");
    expect(nextIdFor([], "modules", "module")).toBe("MOD-001");
  });

  it("pads beyond 3 digits without truncating", () => {
    const elements = [{ id: "MOD-999", aspect: "modules", element_type: "module" }];
    expect(nextIdFor(elements, "modules", "module")).toBe("MOD-1000");
  });

  it("ignores ids that don't match the PREFIX-NNN shape when computing the max suffix", () => {
    const elements = [
      { id: "MOD-001", aspect: "modules", element_type: "module" },
      { id: "MOD-abc", aspect: "modules", element_type: "module" },
    ];
    expect(nextIdFor(elements, "modules", "module")).toBe("MOD-002");
  });
});

describe("relationshipTypesFor", () => {
  it("returns only relationship types declared with this aspect as a source", () => {
    const types = relationshipTypesFor(METHODOLOGY, "modules");
    expect(types.map((t) => t.name).sort()).toEqual(["consists_of", "depends_on"]);
  });

  it("keeps same-named relationship types declared for different aspects distinct", () => {
    const modules = relationshipTypesFor(METHODOLOGY, "modules");
    const ui = relationshipTypesFor(METHODOLOGY, "user_interface");
    const modulesConsists = modules.find((t) => t.name === "consists_of");
    const uiConsists = ui.find((t) => t.name === "consists_of");
    expect(modulesConsists?.title).toBe("Module consists of components");
    expect(uiConsists?.title).toBe("Interface composition");
  });

  it("returns an empty list for a null methodology or an aspect with no matches", () => {
    expect(relationshipTypesFor(null, "modules")).toEqual([]);
    expect(relationshipTypesFor(METHODOLOGY, "bogus")).toEqual([]);
  });
});

describe("toWritePayload", () => {
  const fields = formFieldsFor(METHODOLOGY, "modules", "module");

  it("builds a full payload, omitting parent when unset", () => {
    const payload = toWritePayload(
      baseValues({ tags: ["checkout"], derived_from: ["SRC-001"] }),
      fields,
    );
    expect(payload).toEqual({
      intent: "create",
      aspect: "modules",
      element_type: "module",
      id: "MOD-001",
      title: "Checkout module",
      content: "",
      status: "draft",
      tags: ["checkout"],
      derived_from: ["SRC-001"],
    });
    expect(payload.parent).toBeUndefined();
  });

  it("includes parent when set, trims id/title", () => {
    const payload = toWritePayload(baseValues({ id: "  MOD-002  ", title: "  Billing  ", parent: "MOD-001" }), fields);
    expect(payload.id).toBe("MOD-002");
    expect(payload.title).toBe("Billing");
    expect(payload.parent).toBe("MOD-001");
  });

  it("coerces and includes declared attribute values", () => {
    const payload = toWritePayload(
      baseValues({ attributes: { responsibility: "Payments", technology: "Python" } }),
      fields,
    );
    expect(payload.attributes).toEqual({ responsibility: "Payments", technology: "Python" });
  });

  it("omits attributes entirely when none are set", () => {
    const payload = toWritePayload(baseValues(), fields);
    expect(payload.attributes).toBeUndefined();
  });

  it("defensively drops an attribute value that fails to coerce, rather than sending garbage", () => {
    const numberField: FormField = { key: "priority", label: "Priority", kind: "attribute", required: false, attributeType: "number" };
    const payload = toWritePayload(
      baseValues({ attributes: { priority: "not-a-number" } }),
      [...fields, numberField],
    );
    expect(payload.attributes).toBeUndefined();
  });
});

describe("inferAttributeType / attributeValueToFormValue (edit-mode attribute inference)", () => {
  it("infers a type from an already-decoded JSON value", () => {
    expect(inferAttributeType(true)).toBe("boolean");
    expect(inferAttributeType(3)).toBe("number");
    expect(inferAttributeType(["a"])).toBe("list");
    expect(inferAttributeType({ a: 1 })).toBe("object");
    expect(inferAttributeType("hi")).toBe("string");
    expect(inferAttributeType(null)).toBe("string");
  });

  it("renders a value into the form's string/boolean shape, JSON-encoding list/object", () => {
    expect(attributeValueToFormValue("hi", "string")).toBe("hi");
    expect(attributeValueToFormValue(true, "boolean")).toBe(true);
    expect(attributeValueToFormValue(false, "boolean")).toBe(false);
    expect(attributeValueToFormValue(["a", "b"], "list")).toBe(JSON.stringify(["a", "b"], null, 2));
    expect(attributeValueToFormValue({ a: 1 }, "object")).toBe(JSON.stringify({ a: 1 }, null, 2));
  });

  it("round-trips through coerceAttributeValue", () => {
    const original = { a: 1, b: [1, 2] };
    const rendered = attributeValueToFormValue(original, "object");
    expect(coerceAttributeValue(rendered, "object")).toEqual({ value: original });
  });
});
