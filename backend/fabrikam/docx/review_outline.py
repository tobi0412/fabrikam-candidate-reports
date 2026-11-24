"""Place review items in the outline of the saved Word source."""

from fabrikam.contracts.word import (
    DocumentOutline,
    ElementPath,
    Field,
    RepeatGroup,
    ReviewHeading,
    ReviewPosition,
    TemplateMapping,
    TextTarget,
)

from .package import Package, W, heading_level


class WordOutline:
    def __init__(self, package: Package) -> None:
        self.package = package
        self.paths: dict[tuple[str, tuple[int, ...]], tuple[ReviewHeading, ...]] = {}
        stack: list[tuple[int, ReviewHeading | None]] = []
        for key, paragraph in package.paragraphs.items():
            part, path = key
            if package.order[part] != 0 or paragraph.unsupported is not None:
                continue
            if (
                paragraph.element.getparent().tag == W + "body"
                and (level := heading_level(paragraph.element)) is not None
            ):
                while stack and stack[-1][0] >= level:
                    stack.pop()
                label = " ".join(paragraph.visible.split())
                heading = (
                    ReviewHeading(
                        id="heading-" + "-".join(map(str, path)),
                        label=label,
                        order=self.order(paragraph.path),
                    )
                    if label
                    else None
                )
                stack.append((level, heading))
                continue
            if stack and all(heading is not None for _, heading in stack):
                self.paths[key] = tuple(
                    heading for _, heading in stack if heading is not None
                )

    def order(self, path: ElementPath, *tail: int) -> tuple[int, ...]:
        return (self.package.order[path.part], *path.children, *tail)

    def headings(self, path: ElementPath) -> tuple[ReviewHeading, ...]:
        return self.paths.get((path.part, path.children), ())

    def describe(self, mapping: TemplateMapping) -> DocumentOutline:
        fields: dict[str, ReviewPosition] = {}
        groups: dict[str, tuple[int, ...]] = {}

        def collect(entries: tuple[RepeatGroup, ...]) -> None:
            for group in entries:
                container = group.block.container
                if container.part in self.package.order:
                    groups[group.id] = self.order(container, group.block.start)
                place_fields(group.fields, once=False)
                collect(group.groups)

        def place_fields(entries: tuple[Field, ...], *, once: bool) -> None:
            for field in entries:
                target = field.target
                if (
                    target is None
                    or (
                        target.paragraph.part,
                        target.paragraph.children,
                    )
                    not in self.package.paragraphs
                ):
                    continue
                fields[field.id] = ReviewPosition(
                    order=self.order(
                        target.paragraph,
                        target.start if isinstance(target, TextTarget) else 0,
                    ),
                    headings=self.headings(target.paragraph) if once else (),
                )

        place_fields(mapping.fields, once=True)
        collect(mapping.groups)
        return DocumentOutline(fields=fields, groups=groups)
