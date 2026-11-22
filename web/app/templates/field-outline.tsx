"use client";

import type { ReactNode } from "react";
import type {
  Proposal,
  ReviewField,
  ReviewGroup,
  ReviewHeading,
} from "../../lib/contract";
import { Icon } from "../../lib/ui";
import type { FieldEdit } from "./field-editor";
import { compareOrder, onceSection } from "./field-sections";

type HeadingSection = {
  heading: ReviewHeading;
  fields: ReviewField[];
  children: Map<string, HeadingSection>;
};

export function FieldOutline({
  mapping,
  editable,
  disabled,
  open,
  show,
  correction,
}: {
  mapping: NonNullable<Proposal["mapping"]>;
  editable: boolean;
  disabled: boolean;
  open: (edit: FieldEdit) => void;
  show: (field: ReviewField) => void;
  correction: (id: string) => ReactNode;
}) {
  const documentOutline = mapping.document_outline;

  function orderedFields(fields: ReviewField[]) {
    return fields.toSorted((a, b) =>
      compareOrder(
        documentOutline?.fields[a.field_id]?.order,
        documentOutline?.fields[b.field_id]?.order
      )
    );
  }

  const namedSections = new Map<string, HeadingSection>();
  const onceFields: ReviewField[] = [];
  for (const field of orderedFields(mapping.fields)) {
    let fields = onceFields;
    let headings = namedSections;
    for (const heading of documentOutline?.fields[field.field_id]?.headings ??
      []) {
      let current = headings.get(heading.id);
      if (!current) {
        current = { heading, fields: [], children: new Map() };
        headings.set(heading.id, current);
      }
      fields = current.fields;
      headings = current.children;
    }
    fields.push(field);
  }

  function repeatSection(group: ReviewGroup): ReactNode {
    // The summary includes surrounding Word excerpts following the section name.
    const title = group.context.split(" / ")[0] || group.group_id;
    return section(
      group.group_id,
      title,
      orderedFields(group.fields),
      group.groups
        .toSorted((a, b) =>
          compareOrder(
            documentOutline?.groups[a.group_id],
            documentOutline?.groups[b.group_id]
          )
        )
        .map(repeatSection),
      true
    );
  }

  function namedSection({
    heading,
    fields,
    children,
  }: HeadingSection): ReactNode {
    return section(
      heading.id,
      heading.label,
      fields,
      Array.from(children.values())
        .sort((a, b) => compareOrder(a.heading.order, b.heading.order))
        .map(namedSection)
    );
  }

  function section(
    id: string,
    name: string,
    fields: ReviewField[],
    children: ReactNode[],
    repeats = false
  ) {
    return (
      <section key={id} className="field-section" aria-label={name}>
        <header>
          <div>
            <h5>{name}</h5>
            {repeats && (
              <p className="repeat-indicator">Repeats for each entry</p>
            )}
          </div>
          {editable && (
            <button
              className="outline-tool"
              type="button"
              disabled={disabled}
              aria-label={`Add field to ${name}`}
              title={`Add field to ${name}`}
              onClick={() =>
                open({ kind: "add", destination: { id, label: name } })
              }
            >
              <Icon name="plus" />
            </button>
          )}
        </header>
        {!fields.length && !children.length && (
          <p className="outline-empty">No fields</p>
        )}
        <dl className="outline-fields">
          {fields.map((field) => (
            <div className="outline-field" key={field.field_id}>
              <dt>
                <span>{field.label}</span>
                {editable && (
                  <span className="outline-tools">
                    <button
                      className="outline-tool"
                      title={`Edit ${field.label}`}
                      aria-label={`Edit field ${field.label}`}
                      disabled={disabled}
                      onClick={() => open({ kind: "edit", field })}
                    >
                      <Icon name="pencil" />
                    </button>
                    <button
                      className="outline-tool remove-tool"
                      title={`Remove ${field.label}`}
                      aria-label={`Remove ${field.label}`}
                      disabled={disabled}
                      onClick={() => open({ kind: "remove", field })}
                    >
                      <Icon name="cross" />
                    </button>
                  </span>
                )}
              </dt>
              <dd className="source-key">
                {field.source.kind === "cv"
                  ? "From the CV"
                  : field.source.key === "job_title"
                    ? "From Position job title"
                    : "From Position hiring company"}
              </dd>
              {field.target_context && (
                <dd className="word-context">
                  <button
                    type="button"
                    className="show-word-location"
                    aria-label={`Show in document: ${field.label}`}
                    onClick={() => show(field)}
                  >
                    {field.target_context}
                  </button>
                </dd>
              )}
              {field.description && field.description !== field.label && (
                <dd className="outline-description">{field.description}</dd>
              )}
              {correction(field.field_id)}
            </div>
          ))}
        </dl>
        {children}
      </section>
    );
  }
  const sections = [
    {
      order: documentOutline?.fields[onceFields[0]?.field_id]?.order,
      content: section(onceSection.id, onceSection.label, onceFields, []),
    },
    ...Array.from(namedSections.values(), (node) => ({
      order: node.heading.order,
      content: namedSection(node),
    })),
    ...mapping.groups.map((group) => ({
      order: documentOutline?.groups[group.group_id],
      content: repeatSection(group),
    })),
  ].sort((a, b) => compareOrder(a.order, b.order));

  return (
    <div className="field-outline">
      {sections.map(({ content }) => content)}
    </div>
  );
}
