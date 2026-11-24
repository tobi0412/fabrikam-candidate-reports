import { VersionReview } from "./version-review";

export default async function TemplateVersionPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  return <VersionReview key={id} id={id} />;
}
