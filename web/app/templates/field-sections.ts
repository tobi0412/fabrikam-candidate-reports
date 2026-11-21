import type { FieldEditorOptions } from "../../lib/contract";

export type FieldDestination = { id: string; label: string };

type Location = FieldEditorOptions["sections"][number]["choices"][number];
type EditorSection = FieldDestination & {
  groupId: string | null;
  choices: Location[];
};

export const onceSection = { id: "", label: "Once in the report" };

export function compareOrder(left?: number[], right?: number[]) {
  if (!left || !right) return Number(!left) - Number(!right);
  for (let index = 0; index < Math.min(left.length, right.length); index++) {
    if (left[index] !== right[index]) return left[index] - right[index];
  }
  return left.length - right.length;
}

export function editorSections(
  options: FieldEditorOptions,
  destination?: FieldDestination
): EditorSection[] {
  const sections: EditorSection[] = [];
  for (const section of options.sections) {
    if (section.group_id !== null) {
      sections.push({
        id: section.group_id,
        label: section.path.join(" › "),
        groupId: section.group_id,
        choices: section.choices,
      });
      continue;
    }
    sections.push({
      ...onceSection,
      groupId: null,
      choices: section.choices.filter(({ headings }) => !headings?.length),
    });
    const headings = new Map<string, EditorSection & { order: number[] }>();
    for (const choice of section.choices) {
      const path = choice.headings ?? [];
      const heading = path.at(-1);
      if (!heading) continue;
      const existing = headings.get(heading.id);
      if (existing) existing.choices.push(choice);
      else {
        headings.set(heading.id, {
          id: heading.id,
          label: path.map((item) => item.label).join(" › "),
          order: heading.order,
          groupId: null,
          choices: [choice],
        });
      }
    }
    sections.push(
      ...Array.from(headings.values()).sort((a, b) =>
        compareOrder(a.order, b.order)
      )
    );
  }
  if (
    destination?.id.startsWith("heading-") &&
    !sections.some(({ id }) => id === destination.id)
  ) {
    sections.push({ ...destination, groupId: null, choices: [] });
  }
  return sections;
}
