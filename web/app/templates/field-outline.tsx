"use client";

import {
  useEffect,
  useRef,
  useState,
  type PointerEvent,
  type ReactNode,
} from "react";
import type {
  Proposal,
  ReviewField,
  ReviewGroup,
  ReviewHeading,
} from "../../lib/contract";
import { Icon } from "../../lib/ui";
import type { FieldEdit } from "./field-editor";
import {
  compareOrder,
  onceSection,
  type FieldDestination,
} from "./field-sections";

type Drag = {
  field: ReviewField;
  origin: string;
  startX: number;
  startY: number;
  x: number;
  y: number;
  moving: boolean;
};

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
  move,
  correction,
}: {
  mapping: NonNullable<Proposal["mapping"]>;
  editable: boolean;
  disabled: boolean;
  open: (edit: FieldEdit) => void;
  move: (field: ReviewField, destination: FieldDestination) => void;
  correction: (id: string) => ReactNode;
}) {
  const outline = useRef<HTMLDivElement>(null);
  const dragLabel = useRef<HTMLSpanElement>(null);
  const drag = useRef<Drag | null>(null);
  const [dragged, setDragged] = useState("");
  const [destination, setDestination] = useState<string | null>(null);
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

  function sectionAt(x: number, y: number) {
    const element = document
      .elementFromPoint(x, y)
      ?.closest<HTMLElement>("[data-field-section]");
    return element && outline.current?.contains(element) ? element : null;
  }

  useEffect(() => {
    if (!dragged) return;
    let frame: number;
    function scroll() {
      const point = drag.current;
      if (!point) return;
      const label = dragLabel.current;
      if (label) {
        const x = Math.max(
          4,
          Math.min(point.x + 14, window.innerWidth - label.offsetWidth - 4)
        );
        const y = Math.max(
          4,
          Math.min(point.y + 14, window.innerHeight - label.offsetHeight - 4)
        );
        label.style.transform = `translate(${x}px, ${y}px)`;
      }
      const edge = 56;
      const speed =
        point.y < edge ? -10 : point.y > window.innerHeight - edge ? 10 : 0;
      if (speed) {
        window.scrollBy(0, speed);
        setDestination(
          sectionAt(point.x, point.y)?.dataset.fieldSection ?? null
        );
      }
      frame = requestAnimationFrame(scroll);
    }
    frame = requestAnimationFrame(scroll);
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") clearDrag();
    }
    window.addEventListener("keydown", onKey);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener("keydown", onKey);
    };
  }, [dragged]);

  function clearDrag() {
    drag.current = null;
    setDragged("");
    setDestination(null);
  }

  function track(event: PointerEvent<HTMLButtonElement>) {
    const point = drag.current;
    if (!point || !event.currentTarget.hasPointerCapture(event.pointerId))
      return;
    point.x = event.clientX;
    point.y = event.clientY;
    if (
      !point.moving &&
      Math.hypot(point.x - point.startX, point.y - point.startY) < 5
    )
      return;
    point.moving = true;
    setDragged(point.field.field_id);
    setDestination(sectionAt(point.x, point.y)?.dataset.fieldSection ?? null);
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
        .map(repeatSection)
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
    children: ReactNode[]
  ) {
    const target = destination === id && drag.current?.origin !== id;
    return (
      <section
        key={id}
        className="field-section"
        aria-label={name}
        data-field-section={id}
        data-name={name}
        data-drop={target || undefined}
      >
        <header>
          <h5>{name}</h5>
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
        {!fields.length && (dragged || !children.length) && (
          <p className="outline-empty">
            {dragged ? "Drop field here" : "No fields"}
          </p>
        )}
        <dl className="outline-fields">
          {fields.map((field) => (
            <div
              className="outline-field"
              key={field.field_id}
              data-moving={dragged === field.field_id || undefined}
            >
              <dt>
                {editable && (
                  <button
                    type="button"
                    className="outline-tool move-grip"
                    disabled={disabled}
                    aria-label={`Move ${field.label}`}
                    title={`Drag ${field.label} to a section, or select to move`}
                    onPointerDown={(event) => {
                      if (event.button !== 0 || !event.isPrimary) return;
                      event.currentTarget.setPointerCapture(event.pointerId);
                      drag.current = {
                        field,
                        origin: id,
                        startX: event.clientX,
                        startY: event.clientY,
                        x: event.clientX,
                        y: event.clientY,
                        moving: false,
                      };
                    }}
                    onPointerMove={track}
                    onPointerCancel={clearDrag}
                    onLostPointerCapture={clearDrag}
                    onPointerUp={(event) => {
                      const point = drag.current;
                      if (
                        !point ||
                        !event.currentTarget.hasPointerCapture(event.pointerId)
                      )
                        return;
                      const drop = sectionAt(event.clientX, event.clientY);
                      clearDrag();
                      if (!point.moving) open({ kind: "move", field });
                      else if (drop && drop.dataset.fieldSection !== id)
                        move(field, {
                          id: drop.dataset.fieldSection ?? "",
                          label: drop.dataset.name ?? "",
                        });
                    }}
                    onClick={(event) => {
                      if (event.detail === 0) open({ kind: "move", field });
                    }}
                  >
                    <Icon name="grip" />
                  </button>
                )}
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
                <dd className="word-context">{field.target_context}</dd>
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
    <div className="field-outline" ref={outline}>
      <span
        ref={dragLabel}
        className="dragged-field-label"
        aria-hidden="true"
        hidden={!dragged}
      >
        <Icon name="grip" /> {drag.current?.field.label}
      </span>
      {sections.map(({ content }) => content)}
    </div>
  );
}
